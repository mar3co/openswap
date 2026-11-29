"""A client of the running local Codex app server. Only join threads already seen by
OpenSwap's hooks. A server request can be answered only on the connection that saw it."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from openswap.attention import codex_command_key, tool_key
from openswap.redact import holds_credential
from openswap.worker.attention import _whole, clean_questions, questions_whole
from openswap.worker.protocol import DETAIL_CAPS


@dataclass
class Prompt:
    thread: str
    turn: str
    key: str
    kind: str
    detail: dict
    actions: tuple
    request: int | str
    questions: list
    denial: str = "decline"
    hook_key: str = ""

    def result(self, reply):
        action = reply["action"]
        if action not in self.actions:
            raise ValueError("action unavailable")
        if self.kind == "permission":
            return {"decision": {"allow": "accept", "deny": self.denial}[action]}
        if action == "message":
            return {"answers": {self.questions[0]["id"]: {"answers": [reply["text"]]}}}
        answers = {}
        for position in reply["answers"]:
            q = self.questions[position["question"]]
            answers[q["id"]] = {"answers": [q["options"][position["option"]]["label"]]}
        return {"answers": answers}


def parse_prompt(method, request, params, cwd):
    thread, turn, item = (params.get(k) for k in ("threadId", "turnId", "itemId"))
    if not all(isinstance(k, str) and k for k in (thread, turn, item)):
        return None
    questions = []
    denial = "decline"
    hook_key = ""
    if method == "item/commandExecution/requestApproval":
        kind = "permission"
        decisions = params.get("availableDecisions")
        if decisions is None:
            decisions = ["accept", "decline"]
        actions = []
        command = params.get("command")
        detail = {"tool_name": "Command"}
        if params.get("kind", "command") == "command" and not params.get("approvalId") and isinstance(command, str):
            # The hook has the user's raw command. The app server includes its outer shell.
            shell, _, rest = command.partition(" ")
            flags, _, source = rest.partition(" ")
            if Path(shell).name in ("sh", "bash", "zsh", "fish") and flags in ("-lc", "-c"):
                hook_key = codex_command_key(turn, source)
            else:
                hook_key = codex_command_key(turn, command)
        # An approval must describe its entire command. More complex permission
        # grants and environments remain reviewable in Codex itself.
        if (params.get("kind", "command") == "command" and params.get("cwd") == cwd
                and params.get("environmentId") in (None, "local")
                and not any(params.get(k) for k in ("additionalPermissions", "networkApprovalContext"))
                and _whole(command, min(155, DETAIL_CAPS["description"]))
                and not holds_credential(command)):
            detail["description"] = command
            if "accept" in decisions:
                actions.append("allow")
        if "decline" in decisions or "cancel" in decisions:
            denial = "decline" if "decline" in decisions else "cancel"
            actions.append("deny")
    elif method == "item/tool/requestUserInput":
        kind = "question"
        questions = params.get("questions")
        if not isinstance(questions, list) or not questions or any(
                not isinstance(q, dict) or q.get("isSecret") or not isinstance(q.get("id"), str) or not q["id"]
                for q in questions) or len({q["id"] for q in questions}) != len(questions):
            return None
        shaped = [{**q, "options": q.get("options") or []} for q in questions]
        if not questions_whole(shaped) or holds_credential(clean_questions(shaped)):
            return None
        detail = {"questions": clean_questions(shaped)}
        actions = ["answer"] if all(q["options"] for q in shaped) else []
        if len(shaped) == 1 and (not shaped[0]["options"] or shaped[0].get("isOther")):
            actions.append("message")
    else:
        return None
    if not actions:
        return None
    # Stable across a replay; a changed request or answer set gets a new occurrence.
    key = hashlib.sha256(json.dumps([method, params], sort_keys=True).encode()).hexdigest()
    return Prompt(thread, turn, key, kind, detail, tuple(actions), request, questions, denial, hook_key)


class CodexReplies:
    """Polled on the attention thread; never starts a daemon or resumes an unloaded thread."""
    def __init__(self, home: Path):
        self.path = home / "app-server-control" / "app-server-control.sock"
        self.connection = None
        self.next_scan = 0
        self.serial = 0
        self._reset()

    def _reset(self):
        self.calls = {}
        self.threads = {}  # thread -> (cwd, latest turn, idle)
        self.prompts = {}
        self.joining = set()
        self.unsupported = set()
        self.ready = False
        self.wanted = set()
        self.backlogged = False

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        calls = self.calls
        self._reset()
        for _, _, disconnected in calls.values():
            if disconnected:
                disconnected()

    def _write(self, message):
        from websockets.exceptions import ConnectionClosed

        try:
            self.connection.send(json.dumps(message, ensure_ascii=False, separators=(",", ":")))
        except ConnectionClosed as exc:
            raise OSError("Codex disconnected") from exc

    def _call(self, method, params, callback, disconnected=None):
        self.serial += 1
        self._write({"id": self.serial, "method": method, "params": params})
        self.calls[self.serial] = (time.monotonic(), callback, disconnected)

    def poll(self, wanted):
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import unix_connect

        now = time.monotonic()
        try:
            if not wanted:
                if self.connection:
                    self.close()
                return
            self.wanted = set(wanted)
            self.unsupported.intersection_update(self.wanted)
            # Subscribing keeps a loaded thread in use. Release it when its hooks end.
            for thread in self.threads.keys() - self.wanted:
                self._detach(thread)
            if self.connection is None:
                if now < self.next_scan:
                    return
                self.next_scan = now + 8
                info = self.path.stat()
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                    return
                self.connection = unix_connect(path=str(self.path), uri="ws://localhost",
                    open_timeout=1, close_timeout=0.3, max_size=4 * 1024 * 1024)
                self._call("initialize", {"clientInfo": {"name": "openswap", "version": "1"},
                    "capabilities": {"experimentalApi": True}}, self._initialized)
            self.backlogged = False
            for _ in range(128):
                try:
                    message = self.connection.recv(timeout=0)
                except TimeoutError:
                    break
                self._receive(json.loads(message))
            else:
                self.backlogged = True
            if any(now-at > 20 for at, _, _ in self.calls.values()):
                raise OSError("Codex timed out")
            if self.ready and now >= self.next_scan:
                self.next_scan = now + 8
                self._scan()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, WebSocketException):
            self.close()
            self.next_scan = now + 8

    def _initialized(self, res):
        if not res:
            raise ValueError("initialize failed")
        self._write({"method": "initialized"})
        self.ready = True
        self.next_scan = 0

    def _detach(self, thread):
        self.threads.pop(thread, None)
        self.prompts = {k: v for k, v in self.prompts.items() if v.thread != thread}
        self._call("thread/unsubscribe", {"threadId": thread}, lambda _: None)

    def _scan(self, cursor=None):
        def loaded(res):
            missing = (set(res.get("data", [])) & self.wanted) - self.threads.keys() - self.joining - self.unsupported
            for thread in missing:
                self.joining.add(thread)
                self._call("thread/resume", {"threadId": thread, "initialTurnsPage": {"limit": 1, "sortDirection": "desc"}},
                           lambda r, t=thread: self._joined(t, r) if t in self.wanted else self._release_join(t))
            if res.get("nextCursor"):
                self._scan(res["nextCursor"])
        self._call("thread/loaded/list", {"limit": 100, "cursor": cursor}, loaded)

    def _release_join(self, thread):
        self.joining.discard(thread)
        self._detach(thread)

    def _joined(self, thread, res):
        self.joining.discard(thread)
        info = res.get("thread", {})
        if info.get("id") != thread:
            return
        if info.get("parentThreadId") or info.get("canAcceptDirectInput") is False:
            self.unsupported.add(thread)
            self._detach(thread)
            return
        page = (res.get("initialTurnsPage") or {}).get("data") or []
        last = page[0] if page else (info.get("turns") or [{}])[-1]
        self.threads[thread] = (info.get("cwd"), last.get("id"), info.get("status", {}).get("type") == "idle")

    def _receive(self, msg):
        method, rid, p = msg.get("method"), msg.get("id"), msg.get("params", {})
        if method is None:
            pending = self.calls.pop(rid, None)
            if pending:
                pending[1](msg.get("result") or {})
            return
        thread = p.get("threadId")
        if thread not in self.threads:
            return
        cwd, last, idle = self.threads[thread]
        if rid is not None:
            prompt = parse_prompt(method, rid, p, cwd)
            if prompt:
                self.prompts[prompt.key] = prompt
        elif method == "serverRequest/resolved":
            self.prompts = {k: v for k, v in self.prompts.items() if not (v.thread == thread and v.request == p.get("requestId"))}
        elif method in ("turn/started", "turn/completed"):
            self.threads[thread] = (cwd, p["turn"]["id"], method == "turn/completed")
            self.prompts = {k: v for k, v in self.prompts.items() if v.thread != thread or
                            (method == "turn/started" and v.turn == p["turn"]["id"])}
        elif method == "thread/status/changed":
            self.threads[thread] = (cwd, last, p.get("status", {}).get("type") == "idle")
        elif method == "thread/closed":
            self.threads.pop(thread, None)
            self.prompts = {k: v for k, v in self.prompts.items() if v.thread != thread}

    def actions(self, item):
        if self.backlogged:
            return []
        if item.entrypoint == "codex-rpc":
            prompt = self.prompts.get(item.tool_key)
            return list(prompt.actions) if prompt and prompt.thread == item.session else []
        live = self.threads.get(item.session)
        if item.kind == "finished" and live and live[2] and item.tool_key and tool_key(live[1]) == item.tool_key:
            return ["message"]
        return []

    def send(self, item, reply, completed, can_send=lambda: True):
        if reply["action"] not in self.actions(item):
            return False
        if item.entrypoint == "codex-rpc":
            prompt = self.prompts[item.tool_key]
            self._write({"id": prompt.request, "result": prompt.result(reply)})
            # A serverRequest/resolved may also come from the desktop. It only
            # proves the prompt is closed; the durable outcome here stays sent.
        else:
            # Recheck the last turn on the server; its change notifications may still be in flight.
            def checked(result):
                turns = result.get("data") or []
                if (not turns or turns[0].get("status") not in ("completed", "interrupted", "failed")
                        or tool_key(turns[0].get("id")) != item.tool_key or not self.actions(item) or not can_send()):
                    completed(False)
                    return
                try:
                    self._call("turn/start", {"threadId": item.session, "clientUserMessageId": reply["id"],
                        "input": [{"type": "text", "text": reply["text"]}]},
                        lambda r: completed(bool(r.get("turn", {}).get("id"))), disconnected=lambda: completed(None))
                except OSError:
                    completed(None)  # a write may have reached Codex
            try:
                self._call("thread/turns/list", {"threadId": item.session, "limit": 1, "sortDirection": "desc",
                    "itemsView": "notLoaded"}, checked, disconnected=lambda: completed(False))
            except OSError:
                return False  # this operation only read metadata
        return True
