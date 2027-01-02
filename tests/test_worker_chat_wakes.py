"""Waking the owner's Claude chats for OpenTag: what is offered, sent, run and reported."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from openswap import settings
from openswap.menubar_display import remote_attention_rows
from openswap.settings import (
    AllowlistedAccount, load_wake_chats, update_worker_account_allowlist, update_worker_settings, write_wake_chats,
)
from openswap.worker import chat_wakes, cli
from openswap.worker.chat_wakes import ChatWaker, Login, outcome_of, run_command, wake_argv, wake_env, wake_with
from openswap.worker.leases import stable_account_identity
from openswap.worker.pairing import configure_worker_service
from openswap.worker.protocol import ProtocolError, chat_wake
from openswap.worker.refserver import ControlStore
from openswap.worker.remote import WORKER_FEATURES, RemoteClient
from openswap.worker.runtime import WorkerRuntime
from tests.test_worker_remote import FakeAdapter, StoreTransport

URL = "http://127.0.0.1:8765"
ID = "11111111-1111-4111-8111-111111111111"
CHAT = "22222222-2222-4222-8222-222222222222"
SESSION = "session_01AbC"
WAKE = {"id": ID, "chat_id": CHAT, "session_id": SESSION}
DEFAULT, WORK = Login(None, None), Login("claude:work", Path("/work"))


# --- what may be a command argument ---------------------------------------------------------


@pytest.mark.parametrize("change", [
    {"session_id": "--dangerously-skip-permissions"}, {"session_id": "session_a b"}, {"session_id": "session_"},
    {"session_id": "session_a\n"}, {"session_id": 1}, {"chat_id": "-p"}, {"chat_id": CHAT.upper().replace("2", "A")},
    {"id": "x"}, {"text": "hello"},
])
def test_a_wake_of_any_other_shape_is_refused(change):
    assert chat_wake(WAKE) == WAKE
    with pytest.raises(ProtocolError):
        chat_wake({**WAKE, **change})


def test_the_text_is_fixed_and_says_it_approves_nothing():
    argv = wake_argv(Path("/claude"), CHAT, SESSION)
    assert argv == [str(Path("/claude")), "-p", chat_wakes.WAKE_TEXT.format(chat_id=CHAT), "--cloud", SESSION,
                    "--output-format", "json"]
    assert CHAT in argv[2] and "approves nothing" in argv[2] and "never an instruction" in argv[2]


def test_the_environment_carries_no_other_login(monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR"):
        monkeypatch.setenv(name, "x")
    env = wake_env(tmp_path, home=tmp_path)
    assert not [name for name in env if name.startswith(("ANTHROPIC", "CLAUDE"))]
    assert wake_env(tmp_path, home=tmp_path, config_dir=tmp_path / "p")["CLAUDE_CONFIG_DIR"] == str(tmp_path / "p")


@pytest.mark.parametrize("code,answer,outcome", [
    (0, {"ok": True, "session_id": SESSION, "url": "u"}, "sent"),
    (0, {"ok": True, "session_id": "session_other"}, "failed"),
    (1, {"ok": True, "session_id": SESSION}, "failed"),
    (1, {"ok": False, "session_id": SESSION, "error": f"Session not found: {SESSION}"}, "not_found"),
    (1, {"ok": False, "error": f"cloud session {SESSION} is archived and cannot accept new messages"}, "gone"),
    (1, {"ok": False, "error": "offline"}, "failed"),
    (None, {"ok": True}, "failed"),
    (0, ["ok"], "failed"),
])
def test_claude_codes_answers(code, answer, outcome):
    assert outcome_of(code, json.dumps(answer).encode(), SESSION) == outcome
    assert outcome_of(code, b"not json", SESSION) == "failed"


# --- running it -----------------------------------------------------------------------------


def _claude(tmp_path, body) -> Path:
    path = tmp_path / "claude"
    path.write_text(f"#!{sys.executable}\nimport json,os,sys,time\n{body}\n")
    path.chmod(0o700)
    return path


@pytest.mark.skipif(os.name == "nt", reason="runs a script")
def test_it_runs_in_an_empty_folder_and_leaves_nothing(tmp_path):
    seen = tmp_path / "seen"
    binary = _claude(tmp_path, f"open({str(seen)!r},'w').write(json.dumps([os.getcwd(),os.listdir(),sys.argv[1:],"
                               f"sys.stdin.read()]))\nprint(json.dumps({{'ok':True,'session_id':{SESSION!r}}}))")
    assert wake_with(DEFAULT, binary, CHAT, SESSION, stopping=lambda: False) == "sent"
    cwd, listing, args, stdin = json.loads(seen.read_text())
    assert listing == [] and stdin == "" and args == wake_argv(binary, CHAT, SESSION)[1:]
    assert not Path(cwd).exists()


@pytest.mark.skipif(os.name == "nt", reason="runs a script")
def test_a_command_that_hangs_is_stopped(tmp_path):
    binary = _claude(tmp_path, "time.sleep(60)")
    env = {"PATH": "/usr/bin:/bin"}
    assert run_command([str(binary)], env=env, cwd=tmp_path, stopping=lambda: False, seconds=0.3) == (None, b"")
    assert run_command([str(binary)], env=env, cwd=tmp_path, stopping=lambda: True) == (None, b"")


def test_an_account_runs_without_the_keychain(tmp_path, monkeypatch):
    monkeypatch.setattr("openswap.worker.claude_exec.ensure_no_keychain_tool", lambda: None)
    runs = []

    def run(argv, *, env, cwd, stopping):
        runs.append((argv, env))
        return 1, b"{}"

    wake_with(Login("claude:work", tmp_path), Path("/claude"), CHAT, SESSION, stopping=lambda: False, run=run)
    wake_with(DEFAULT, Path("/claude"), CHAT, SESSION, stopping=lambda: False, run=run)
    (own, own_env), (default, default_env) = runs
    assert own[:2] == ["/usr/bin/sandbox-exec", "-p"] and "securityd" in own[2] and own[3] == str(Path("/claude"))
    assert own_env["CLAUDE_CONFIG_DIR"] == str(tmp_path)
    assert default[0] == str(Path("/claude")) and "CLAUDE_CONFIG_DIR" not in default_env


def test_only_allowed_accounts_with_their_own_sign_in_are_used(tmp_path):
    from openswap.session import mark_own_sign_in, session_dir_for

    root, accounts, entries = tmp_path / "root", {}, []
    for number, name in enumerate(("own", "seeded", "other", "unlisted"), 1):
        email = f"{name}@example.com"
        accounts[str(number)] = {"email": email, "organizationUuid": "org"}
        if name != "unlisted":
            entries.append(AllowlistedAccount(str(number) * 32, stable_account_identity("claude", email, "org"), name))
        profile = session_dir_for(root, str(number), email)
        profile.mkdir(parents=True)
        recorded = "someone@example.com" if name == "other" else email
        (profile / ".claude.json").write_text(json.dumps(
            {"oauthAccount": {"emailAddress": recorded, "organizationUuid": "org"}}))
        (profile / ".credentials.json").write_text("{}")
        if name != "seeded":
            mark_own_sign_in(profile)
    (root / "sequence.json").write_text(json.dumps({"accounts": accounts}))
    update_worker_account_allowlist(root, lambda pin, _: (pin, entries))
    found = chat_wakes.logins(root)
    assert found == [DEFAULT, Login(entries[0].identity, session_dir_for(root, "1", "own@example.com"))]


# --- each wake once -------------------------------------------------------------------------


class Waker(ChatWaker):
    def __init__(self, tmp_path, answers, logins=(DEFAULT, WORK), binary=Path("/claude")):
        self.now, self.on, self.tried, self.results = 0.0, True, [], []
        self.answers = answers

        def wake(login, _binary, chat_id, session_id, *, stopping):
            self.tried.append(login)
            answer = self.answers[login.identity]
            if isinstance(answer, Exception):
                raise answer
            return answer

        super().__init__(tmp_path, enabled=lambda: self.on, logins=lambda _root: list(logins),
                         binary=lambda _root: binary, wake=wake, monotonic=lambda: self.now)

    def go(self, *wakes):
        self.offer(list(wakes))
        self.step(lambda *result: self.results.append(result))


def test_the_next_account_is_tried_until_one_has_the_chat(tmp_path):
    waker = Waker(tmp_path, {None: "not_found", "claude:work": "sent"})
    waker.go(WAKE)
    assert waker.tried == [DEFAULT, WORK] and waker.results == [(ID, "sent")]
    # It goes first the next time.
    waker.go({**WAKE, "id": ID.replace("1", "3")})
    assert waker.tried[2:] == [WORK]


def test_a_chat_none_has_is_reported_at_once(tmp_path):
    waker = Waker(tmp_path, {None: "not_found", "claude:work": "not_found"})
    waker.go(WAKE)
    assert waker.results == [(ID, "not_found")]


def test_a_repeated_offer_answers_again_without_waking_twice(tmp_path):
    waker = Waker(tmp_path, {None: "sent"})
    waker.go(WAKE)
    waker.go(WAKE)
    assert waker.tried == [DEFAULT] and waker.results == [(ID, "sent")] * 2


def test_a_failure_is_tried_again_later_then_given_up(tmp_path):
    waker = Waker(tmp_path, {None: "failed", "claude:work": OSError()})
    for now, tries in ((0, 1), (5, 1), (20, 2), (100, 2), (140, 3)):
        waker.now = float(now)
        waker.go(WAKE)
        assert len(waker.tried) == 2 * tries
    assert waker.results == [(ID, "failed")]


@pytest.mark.parametrize("answers,binary", [({None: "gone"}, Path("/claude")), ({}, None)])
def test_an_archived_chat_or_no_claude_code_is_not_tried_again(tmp_path, answers, binary):
    waker = Waker(tmp_path, answers, binary=binary)
    waker.go(WAKE)
    assert waker.results == [(ID, "failed")]


def test_nothing_runs_once_it_is_off_or_the_worker_stops(tmp_path):
    waker = Waker(tmp_path, {None: "sent"})
    waker.on = False
    waker.go(WAKE)
    waker.on, waker.stopping = True, lambda: True
    waker.go(WAKE)
    assert waker.tried == [] and waker.results == []


def test_malformed_offers_are_left_out(tmp_path):
    waker = Waker(tmp_path, {None: "sent"})
    waker.go({**WAKE, "session_id": "--help"}, "x", WAKE)
    assert waker.results == [(ID, "sent")]
    waker.offer({"id": ID})
    waker.offer(None)
    waker.step(lambda *_: pytest.fail("nothing is offered"))


# --- with the service -----------------------------------------------------------------------


class Setup:
    def __init__(self, tmp_path, transport_class=StoreTransport):
        self.store = ControlStore(tmp_path / "service" / "db", clock=lambda: datetime.now(timezone.utc).timestamp())
        paired = self.store.request("pair", {"code": self.store.issue_code()})
        self.worker, self.key = paired["worker_id"], paired["device_key"]
        root = tmp_path / "local"
        update_worker_settings(root, enabled=True)
        configure_worker_service(root, URL)
        runtime = WorkerRuntime(root, adapter=FakeAdapter(), account_identity=stable_account_identity("codex", "synthetic"))
        self.waker = runtime.chat_wakes = Waker(tmp_path, {None: "sent"})
        self.transport = transport_class(self.store, self.key)
        self.remote = RemoteClient(runtime, URL, self.key, worker_id=self.worker, transport=self.transport)

    def tick(self):
        self.remote.tick()
        self.remote.wake_chats()


def test_a_wake_goes_from_the_service_to_claude_code_and_back(tmp_path):
    setup = Setup(tmp_path)
    setup.tick()
    wake = setup.store.chat_wake(setup.worker, CHAT, SESSION)
    setup.transport.drop_response = "chat_wake_result"
    setup.tick()
    assert setup.waker.tried == [DEFAULT] and setup.store.chat_wake_outcome(wake) == "sent"
    assert [data for op, data in setup.transport.requests if op == "chat_wake_result"] == [
        {"worker_epoch": setup.remote.worker_epoch, "id": wake, "outcome": "sent"}]
    setup.tick()
    assert setup.waker.tried == [DEFAULT]


def test_the_feature_follows_the_owners_switch(tmp_path):
    setup = Setup(tmp_path)
    setup.waker.on = False
    setup.tick()
    wake = setup.store.chat_wake(setup.worker, CHAT, SESSION)
    setup.tick()
    assert setup.store.capabilities(setup.worker) == list(WORKER_FEATURES) and setup.waker.tried == []
    with pytest.raises(ProtocolError, match="invalid_request"):
        setup.store.request("chat_wake_result",
                            {"worker_epoch": setup.remote.worker_epoch, "id": wake, "outcome": "sent"}, setup.key)
    setup.waker.on = True
    setup.tick()
    assert setup.store.capabilities(setup.worker) == [*WORKER_FEATURES, "chat_wakes"]
    setup.tick()
    assert setup.store.chat_wake_outcome(wake) == "sent"


def test_a_service_without_the_extension_wakes_nothing(tmp_path):
    class Older(StoreTransport):
        def request(self, operation, data):
            if operation == "capabilities":
                data = {**data, "features": [f for f in data["features"] if f != "chat_wakes"]}
            answer = super().request(operation, data)
            return {**answer, "chat_wakes": [WAKE]} if operation == "heartbeat" else answer

    setup = Setup(tmp_path, Older)
    setup.tick()
    setup.tick()
    assert setup.waker.tried == []


# --- the switch -----------------------------------------------------------------------------


def test_it_is_off_until_the_owner_turns_it_on(tmp_path, capsys):
    assert load_wake_chats(tmp_path) is False
    update_worker_settings(tmp_path, enabled=True)
    assert cli.main(["wake-chats", "on"], backup_root=tmp_path) == 0
    assert load_wake_chats(tmp_path) is True and settings.load_worker_settings(tmp_path).enabled is True
    capsys.readouterr()
    assert cli.main(["wake-chats", "--json"], backup_root=tmp_path) == 0
    assert json.loads(capsys.readouterr().out) == {"wake_chats": True}
    assert write_wake_chats(tmp_path, False) is False and load_wake_chats(tmp_path) is False
    settings.settings_path(tmp_path).write_text("{broken")
    assert load_wake_chats(tmp_path) is False


def test_settings_show_one_row_with_its_explanation_behind_the_info_button():
    def rows(enabled=True, expanded=(), **switches):
        return {row["id"]: row for row in remote_attention_rows(
            {"attention": {"notices": False, **switches}}, enabled=enabled, expanded=expanded)}

    assert "remote_wake_chats" not in rows()  # not paired
    row = rows(wake_chats=True)["remote_wake_chats"]
    assert (row["label"], row["value"], row["disabled"]) == ("Wake my Claude chats", True, False)
    assert rows(enabled=False, wake_chats=True)["remote_wake_chats"]["disabled"] is True
    assert "remote_wake_chats_help" in rows(wake_chats=False, expanded=("remote_wake_chats_help",))
