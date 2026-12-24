"""A Claude Code session an assistant steers: its stream-json control protocol, in one place.

A session job (``mode: "session"``, plan 030) runs like a task (claim, lease,
account, sandbox, folder, runtime limit and launchd containment), but Claude
Code runs with ``--input-format stream-json --permission-prompt-tool stdio``
and ``CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS=1``, and its stdin is a FIFO the
worker keeps open for the session's whole life
(:meth:`~openswap.worker.containment.LaunchdContainment.launch`). The worker
sends ``initialize``, then the task as the first message, and reads Claude
Code's control requests and state frames from the stdout it already tails.

**What the worker writes** is only frames this module builds itself with a JSON
encoder: ``initialize``, a user message, a ``control_response`` to a request it
holds, and an interrupt. Reply text is only ever a string value inside a user
message, so it can never become a frame (no forged allow, no
``set_permission_mode``). An allow answers with the tool's original input (or
the ``AskUserQuestion`` answers) and never with ``updatedPermissions``: an
answer never adds a lasting rule to the account's settings. Any other control
request is answered with an error.

**Waiting** is any time Claude Code reports ``idle``, or ``requires_action``
with no turn making progress (no message from it since); a reply starts the
clock again. After :data:`WAIT_LIMIT_SECONDS` of it the session ends: every
waiting prompt is denied, the turn is interrupted, and the adapter stops the
process, so nothing runs after the deadline; the job succeeds with the last
answer a turn finished with (and fails ``job_expired`` when none did: an
empty answer is none).

Interface (session items, plan 030 Task 5)
------------------------------------------
``ClaudeCodeAdapter.sessions`` is a :class:`SessionHub`. ``subscribe(listener)``
registers a callable that gets each session's events in the order they
happened, one call at a time, ``Ended`` last and nothing after it. It runs on
the worker thread that produced the event (the one reading the session's
output, or the one ending it), or on one still delivering that session's
earlier events. Each call gets its own copy of the event.

- :class:`Idle` ``(job_id, last_message)``: Claude Code reports ``idle`` after a
  turn. ``last_message`` is the answer that turn finished with (None when it
  finished with none: an empty answer is none; a turn that ended in an error
  gets no ``Idle``). Only now is a ``message`` taken.
- :class:`TurnStarted` ``(job_id)``: a turn started without a message
  (background work finished). No ``message`` is taken until the next ``Idle``.
- :class:`PromptAsked` ``(job_id, request_id, tool_name, tool_input,
  question)``: a ``can_use_tool`` request waits for an answer; ``question`` is
  true for ``AskUserQuestion``. Several can wait at once.
- :class:`PromptWithdrawn` ``(job_id, request_id)``: Claude Code canceled that
  request, waiting or answered but not yet acted on.
- :class:`PromptApplied` ``(job_id, request_id)``: Claude Code acted on the
  answer written to that request: it reported the result of the call the
  request asked for, or it went on (``running`` or ``idle``).
- :class:`Ended` ``(job_id)``: the session ended, however it ended. An answer
  not yet acted on then gets neither event.

``get(job_id)`` is the running :class:`HostedSession` (None once it ended),
whose ``cwd`` is the folder it runs in. Its inputs return whether they were
written to Claude Code (a message is then applied; an answer to a request
only once ``PromptApplied`` says so); False when there is nothing to apply
them to (no such waiting request, not idle), the session ends or is about to
(past its wait, a turn ended in an error), or Claude Code could not be reached:

- ``message(text)``: the next turn's user message.
- ``allow(request_id)``: the tool runs with its original input (never a question).
- ``deny(request_id)``: the tool is refused; Claude carries on.
- ``answer(request_id, positions)``: ``AskUserQuestion`` answered with one
  ``[question, option]`` pair per question, positions in the questions as
  :func:`~openswap.worker.attention.question_entries` lists them.

A cancel reaches the session through the adapter's ``interrupt()``, which
ends it (``end()``); the job ends ``cancelled``.

A listener may call these inputs, and must not block. An exception it raises
ends the session ``failed`` (``provider_unavailable``).
"""

from __future__ import annotations

import copy
import errno
import json
import os
import secrets
import select
import stat
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from openswap.worker.attention import QUESTION_TOOL, answers_at

WAIT_LIMIT_SECONDS = 30 * 60
STATE_EVENTS_ENV = {"CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1"}
DENY_MESSAGE = "Not allowed by whoever steers this remote session."
# Bounds on reaching Claude Code's stdin: the FIFO's reader appears as soon as
# the wrapper starts it, and Claude Code reads its stdin as frames arrive.
OPEN_TIMEOUT_SECONDS = 10.0
WRITE_TIMEOUT_SECONDS = 30.0
MAX_ID_LENGTH = 200
STATES = frozenset({"idle", "running", "requires_action"})


@dataclass(frozen=True)
class Idle:
    job_id: str
    last_message: str | None


@dataclass(frozen=True)
class TurnStarted:
    job_id: str


@dataclass(frozen=True)
class PromptAsked:
    job_id: str
    request_id: str
    tool_name: str
    tool_input: dict
    question: bool


@dataclass(frozen=True)
class PromptWithdrawn:
    job_id: str
    request_id: str


@dataclass(frozen=True)
class PromptApplied:
    job_id: str
    request_id: str


@dataclass(frozen=True)
class Ended:
    job_id: str


def answer_of(record: dict) -> str | None:
    """A ``result`` frame's answer when its turn finished without an error, else None."""
    text = record.get("result")
    if (record.get("type") == "result" and record.get("subtype") == "success"
            and record.get("is_error") is not True and isinstance(text, str)):
        return text
    return None


def _encode(frame: dict) -> bytes:
    # ASCII only: every line break or separator inside a value is escaped, so a frame is one line.
    return (json.dumps(frame, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def _request_id(value: object) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= MAX_ID_LENGTH else None


def _tool_results(record: dict) -> set:
    """The tool use IDs a ``user`` frame reports results for."""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return set()
    return {block.get("tool_use_id") for block in content
            if isinstance(block, dict) and block.get("type") == "tool_result"}


class SessionHub:
    """The running hosted sessions of one adapter, by job ID, and who hears their events."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions: dict[str, HostedSession] = {}
        self._listeners: list = []

    def subscribe(self, listener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def get(self, job_id: str) -> HostedSession | None:
        with self._lock:
            return self._sessions.get(job_id)

    def open(self, job_id: str, stdin_path: Path, *, cwd: str = "", origin: str | None = None,
             monotonic=time.monotonic) -> HostedSession:
        session = HostedSession(self, job_id, Path(stdin_path), cwd=cwd, origin=origin, monotonic=monotonic)
        with self._lock:
            self._sessions[job_id] = session
        return session

    def _remove(self, job_id: str) -> None:
        with self._lock:
            self._sessions.pop(job_id, None)

    def _publish(self, event) -> bool:
        """The event to every listener, each its own copy; False when a listener raised."""
        with self._lock:
            listeners = list(self._listeners)
        delivered = True
        for listener in listeners:
            try:
                listener(copy.deepcopy(event))
            except Exception:
                delivered = False
        return delivered


class HostedSession:
    """One session's control channel: the writer of its stdin and the state its frames report."""

    def __init__(self, hub: SessionHub, job_id: str, stdin_path: Path, *, cwd: str = "", origin: str | None = None,
                 monotonic=time.monotonic):
        self.job_id = job_id
        self.cwd = cwd
        self.origin = origin  # the submission origin's kind: who started it, "slack" or "assistant"
        self._hub = hub
        self._path = stdin_path
        self._monotonic = monotonic
        self._lock = threading.RLock()
        self._fd: int | None = None
        self._init_id = f"openswap-init-{secrets.token_hex(8)}"
        self._first: str | None = None  # the task, sent once initialize is answered
        self._state: str | None = None  # what Claude Code last reported
        self._message_sent = False  # since the last idle
        self._waiting_since: float | None = None
        # Request ID: (tool name, original input, tool use ID or None).
        self._prompts: dict[str, tuple[str, dict, str | None]] = {}
        self._held: dict[str, str | None] = {}  # answered, not yet acted on: request ID -> tool use ID
        self._last_message: str | None = None
        self._broken = False
        self._errored = False  # a turn ended in an error: the job fails with it
        self._ended = False
        self._outbox: deque = deque()  # events not yet published, in order
        self._publishing = False  # a thread is publishing the outbox
        # Why the worker ended the session: "timed_out" or "broken" (None: it did not).
        self.ending: str | None = None

    # -- the worker's side ------------------------------------------------------------

    def begin(self, task: str) -> bool:
        """Open the stdin FIFO (its reader is the starting provider) and send ``initialize``."""
        flags = os.O_WRONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        deadline = time.monotonic() + OPEN_TIMEOUT_SECONDS
        with self._lock:
            while True:
                try:
                    fd = os.open(self._path, flags)
                    break
                except OSError as error:
                    # ENXIO: no reader yet, the wrapper is still about to open it.
                    if error.errno != errno.ENXIO or time.monotonic() >= deadline:
                        self._broken = True
                        return False
                time.sleep(0.01)
            if not stat.S_ISFIFO(os.fstat(fd).st_mode):
                os.close(fd)
                self._broken = True
                return False
            self._fd = fd
            self._first = task
            self._waiting_since = self._monotonic()  # until Claude Code takes the task
            return self._write({"type": "control_request", "request_id": self._init_id,
                                "request": {"subtype": "initialize", "hooks": None}})

    def handle(self, record: dict) -> None:
        """Take one stdout frame; publishes what it means for the session."""
        with self._lock:
            if self._ended or self._errored:
                return
            kind = record.get("type")
            if kind == "control_request":
                self._request(record)
            elif kind == "control_cancel_request":
                request_id = _request_id(record.get("request_id"))
                if request_id is not None and (self._prompts.pop(request_id, None) is not None
                                               or request_id in self._held):
                    self._held.pop(request_id, None)
                    self._outbox.append(PromptWithdrawn(self.job_id, request_id))
            elif kind == "control_response":
                response = record.get("response")
                if isinstance(response, dict) and response.get("request_id") == self._init_id and self._first:
                    if response.get("subtype") == "success" and self._message(self._first):
                        self._first = None
                    else:
                        self._broken = True
            elif kind == "system" and record.get("subtype") == "session_state_changed":
                if record.get("state") in STATES:
                    self._state_changed(record["state"])
            elif kind == "result":
                answer = answer_of(record)
                if answer is None:
                    self._errored = True
                else:
                    self._last_message = answer or None
            elif kind in ("assistant", "user"):
                if kind == "user" and self._held:
                    done = _tool_results(record)
                    self._acted([r for r, tool_use in self._held.items() if tool_use is not None and tool_use in done])
                if self._state == "requires_action":
                    # A turn still makes progress beside the waiting prompt.
                    self._waiting_since = self._monotonic()
        self._flush()

    def _acted(self, request_ids) -> None:
        for request_id in list(request_ids):
            del self._held[request_id]
            self._outbox.append(PromptApplied(self.job_id, request_id))

    def _flush(self) -> None:
        """Publish the outbox in order, one event at a time, without the lock held. A thread
        that finds another publishing leaves its events to it."""
        with self._lock:
            if self._publishing:
                return
            self._publishing = True
        while True:
            with self._lock:
                if not self._outbox:
                    self._publishing = False
                    return
                event = self._outbox.popleft()
            try:
                delivered = self._hub._publish(event)
            except BaseException:
                # An interrupt in a listener: the session ends, and a later flush publishes the rest.
                with self._lock:
                    self._broken, self._publishing = True, False
                raise
            if not delivered:
                with self._lock:
                    self._broken = True

    def _request(self, record: dict) -> None:
        request_id = _request_id(record.get("request_id"))
        request = record.get("request")
        if request_id is None:
            return
        if isinstance(request, dict) and request.get("subtype") == "can_use_tool":
            tool, tool_input = request.get("tool_name"), request.get("input")
            if isinstance(tool, str) and 0 < len(tool) <= MAX_ID_LENGTH and isinstance(tool_input, dict):
                self._prompts[request_id] = (tool, tool_input, _request_id(request.get("tool_use_id")))
                self._outbox.append(PromptAsked(self.job_id, request_id, tool, tool_input, tool == QUESTION_TOOL))
                return
        # No hooks, MCP servers or other host services are offered.
        self._write({"type": "control_response", "response": {
            "subtype": "error", "request_id": request_id, "error": "not supported by this host"}})

    def _state_changed(self, state: str) -> None:
        previous, self._state = self._state, state
        if state != "requires_action":
            # No request waits any more: Claude Code took every answer written to one.
            self._acted(self._held)
        if state == "running":
            self._waiting_since = None
        elif self._waiting_since is None:
            self._waiting_since = self._monotonic()
        if state == "idle":
            if previous not in (None, "idle") and self._first is None:
                self._message_sent = False
                self._outbox.append(Idle(self.job_id, self._last_message))
                self._last_message = None
        elif previous == "idle" and not self._message_sent:
            self._outbox.append(TurnStarted(self.job_id))

    def _timed_out(self) -> bool:
        return self._waiting_since is not None and self._monotonic() - self._waiting_since >= WAIT_LIMIT_SECONDS

    def _closed(self) -> bool:
        """Whether the session takes no more input: it ended, or is about to. An input
        refused for the deadline ends it, whatever frame resets the clock next."""
        if self.ending is None and not self._broken and self._timed_out():
            self.ending = "timed_out"
        return self._ended or self._broken or self._errored or self.ending is not None

    def due(self) -> str | None:
        """Why the worker ends the session now (``ending``), or None while it goes on."""
        with self._lock:
            if self.ending is None:
                if self._broken:
                    self.ending = "broken"
                elif self._timed_out():
                    self.ending = "timed_out"
            return self.ending

    def end(self) -> None:
        """Deny every waiting prompt, interrupt the turn and close stdin; the caller then
        stops the process. Idempotent."""
        with self._lock:
            if self._ended:
                return
            self._ended = True
            for request_id in list(self._prompts):
                self._verdict(request_id, {"behavior": "deny", "message": DENY_MESSAGE})
            self._write({"type": "control_request", "request_id": f"openswap-interrupt-{secrets.token_hex(8)}",
                         "request": {"subtype": "interrupt"}})
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            self._outbox.append(Ended(self.job_id))
        self._hub._remove(self.job_id)
        self._flush()

    # -- inputs ----------------------------------------------------------------------

    def message(self, text: str) -> bool:
        if not isinstance(text, str) or not text:
            return False
        with self._lock:
            if self._closed() or self._first is not None or self._state != "idle" or self._message_sent:
                return False
            return self._message(text)

    def allow(self, request_id: str) -> bool:
        with self._lock:
            prompt = self._prompts.get(request_id)
            if self._closed() or prompt is None or prompt[0] == QUESTION_TOOL:
                return False
            return self._verdict(request_id, {"behavior": "allow", "updatedInput": prompt[1]})

    def deny(self, request_id: str) -> bool:
        with self._lock:
            if self._closed() or request_id not in self._prompts:
                return False
            return self._verdict(request_id, {"behavior": "deny", "message": DENY_MESSAGE})

    def answer(self, request_id: str, positions: list) -> bool:
        with self._lock:
            prompt = self._prompts.get(request_id)
            if self._closed() or prompt is None or prompt[0] != QUESTION_TOOL:
                return False
            answers = answers_at(prompt[1].get("questions"), positions)
            if not answers:
                return False
            return self._verdict(request_id, {"behavior": "allow",
                                              "updatedInput": {**prompt[1], "answers": answers}})

    # -- frames ------------------------------------------------------------------------

    def _message(self, text: str) -> bool:
        sent = self._write({"type": "user", "message": {"role": "user", "content": text},
                            "parent_tool_use_id": None, "session_id": ""})
        if sent:
            self._message_sent = True
            self._waiting_since = self._monotonic()
        return sent

    def _verdict(self, request_id: str, decision: dict) -> bool:
        prompt = self._prompts.pop(request_id, None)
        sent = self._write({"type": "control_response", "response": {
            "subtype": "success", "request_id": request_id, "response": decision}})
        if sent:
            self._waiting_since = self._monotonic()
            self._held[request_id] = prompt[2] if prompt is not None else None
        return sent

    def _write(self, frame: dict) -> bool:
        # Once broken, the stream may end in half a frame; after a turn's error, the job
        # fails with it: either way nothing more is written.
        if self._fd is None or self._broken or self._errored:
            return False
        data = memoryview(_encode(frame))
        deadline = time.monotonic() + WRITE_TIMEOUT_SECONDS
        try:
            while data:
                try:
                    data = data[os.write(self._fd, data):]
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError from None
                    select.select([], [self._fd], [], remaining)
        except OSError:  # gone (a broken pipe), or not reading
            self._broken = True
            return False
        return True
