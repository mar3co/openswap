"""Live tasks from the app: the check's own process, the setup window's step, and Settings.

Claude Code is a shell script, its sign-in a stand-in and the live check a
fake that returns evidence: no network, no quota, no real account or worker.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from openswap import menubar, menubar_display, update_check
from openswap.settings import load_live_execution, load_worker_settings, update_worker_settings
from openswap.worker import claude_cli, claude_exec, cli, guided_setup, live, live_cli, live_setup, live_steps, setup_window
from openswap.worker.live_check import SESSION_GATE, CheckRefused
from tests.menubar_harness import SetupWindow, extract_class, settle_setup, setup_app
from tests.test_remote_setup_window import _choices, _drive, _notes, _settings, _settings_app
from tests.test_worker_claude import (  # noqa: F401 (fixtures)
    EMAIL, IDENTITY, _claude_evidence, _native_login, apple_silicon, fake_claude, private_copies, setup_root,
)

VERSION, NEWER = "2.1.285 (Claude Code)", "2.1.300 (Claude Code)"


@pytest.fixture(autouse=True)
def host(monkeypatch):
    monkeypatch.setattr(live, "host_binding", lambda root, **kw: "4e" * 32)
    monkeypatch.setattr(live, "_HOST_CACHE", {})
    monkeypatch.setattr(live_steps, "POLL_SECONDS", 0.001)


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "home"
    folder.mkdir(exist_ok=True)
    return folder


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """The Claude Code on this Mac: ``installed(version)`` updates it."""
    def install(version=VERSION):
        folder = tmp_path / version.split(" ")[0]
        folder.mkdir(exist_ok=True)
        binary = fake_claude(folder, version)
        monkeypatch.setattr(claude_cli, "find_installed", lambda *_a, **_k: binary)
        return binary

    install()
    return install


@pytest.fixture
def pauses(monkeypatch):
    """The worker's pause, through the real setting but no process."""
    calls = []

    def pause(root, paused):
        calls.append(paused)
        update_worker_settings(root, paused=paused)
        return {"accepted": True}

    monkeypatch.setattr(cli, "request_pause", pause)
    return calls


@pytest.fixture
def root(tmp_path, installed):
    path = setup_root(tmp_path)
    update_worker_settings(path, enabled=True)
    cli.set_worker_account(path, "claude:4")
    return path


class FakeCheck:
    """A live check that passes, or fails ``gates``, or raises ``error``; ``during`` runs inside it."""

    def __init__(self, *, fail=(), error=None, sessions=True, during=None):
        self.fail, self.error, self.sessions, self.during = fail, error, sessions, during
        self.ran = []

    def __call__(self, root, account, out):
        def run():
            self.ran.append(account.account_ref)
            check.progress(1, 10, "tool surface")
            if self.during is not None:
                self.during(root)
            if self.error is not None:
                raise self.error
            gates = {name: {"passed": name not in self.fail} for name in live.REQUIRED_GATES}
            return _claude_evidence(
                passed=not self.fail, gates=gates, account={"identity": account.account_ref, "slot": account.number},
                cli={"version": VERSION, "binary_sha256": claude_cli.pinned_sha256(root)},
                **{SESSION_GATE: {"passed": self.sessions}})

        check = SimpleNamespace(run=run, progress=None)
        return check


def _live(root):
    return live.execution_mode(root, "claude") == "live"


# --- the check's own process ----------------------------------------------------------------------


def test_a_passing_check_pauses_the_worker_turns_live_tasks_on_and_resumes_it(root, pauses):
    claude_cli.pin(root)
    seen = {}

    def during(_root):
        seen.update(live_setup.read_state(root), running=live_setup.running(root),
                    was_paused=load_worker_settings(root).paused)

    result = live_setup.check_accounts(root, [IDENTITY], make_check=FakeCheck(during=during))
    assert result == {"outcome": "on", "sessions": True}
    assert pauses == [True, False] and load_worker_settings(root).paused is False
    assert _live(root) and load_live_execution(root, "claude").accounts == (IDENTITY,)
    assert seen["running"] is True and seen["was_paused"] is True and seen["pid"] == os.getpid()
    assert (seen["account"], seen["accounts"], seen["step"], seen["steps"], seen["label"]) == (
        1, 1, 1, 10, "tool surface")
    assert live_setup.read_state(root) == {"state": "done", "outcome": "on", "sessions": True, "resumed": True}
    assert not live_setup.running(root) and live_setup.read(root).ready


def test_an_owners_own_pause_stays(root, pauses):
    claude_cli.pin(root)
    update_worker_settings(root, paused=True)
    assert live_setup.check_accounts(root, [IDENTITY], make_check=FakeCheck())["outcome"] == "on"
    assert pauses == [] and load_worker_settings(root).paused is True


@pytest.mark.parametrize("check, result", [
    (FakeCheck(fail=("stop",)), {"outcome": "failed", "failed": ["stop"], "account_number": 1}),
    (FakeCheck(error=CheckRefused("job_active", "a command")), {"outcome": "refused", "code": "job_active"}),
    (FakeCheck(error=live_setup._Stopped()), {"outcome": "stopped", "code": "stopped"}),
    (FakeCheck(error=RuntimeError("secret text")),
     {"outcome": "refused", "code": "check_failed_unexpectedly", "error": "RuntimeError"}),
])
def test_a_check_that_does_not_pass_leaves_live_tasks_off_and_resumes(root, pauses, check, result):
    claude_cli.pin(root)
    assert live_setup.check_accounts(root, [IDENTITY], make_check=check) == result
    assert not _live(root) and pauses == [True, False]
    assert "secret text" not in live_setup.state_path(root).read_text()


def test_a_new_version_replaces_the_old_one_only_once_it_passed(root, pauses, installed):
    claude_cli.pin(root)
    live_setup.check_accounts(root, [IDENTITY], make_check=FakeCheck())
    old = claude_cli.pin_text(root)
    installed(NEWER)
    assert live_setup.read(root).claude_update == "2.1.300"

    failed = live_setup.check_accounts(root, [IDENTITY], repin=True, make_check=FakeCheck(fail=("sandbox_exec",)))
    assert failed["outcome"] == "failed" and claude_cli.pin_text(root) == old
    # The earlier version still runs tasks.
    assert _live(root) and live_setup.read(root).ready and claude_cli.verify(root).version == VERSION

    passed = live_setup.check_accounts(root, [IDENTITY], repin=True, make_check=FakeCheck())
    state = live_setup.read(root)
    assert passed["outcome"] == "on" and state.ready and state.claude_version == "2.1.300"
    assert state.claude_update is None


def test_a_check_that_was_killed_is_cleaned_up_by_the_app(root, pauses, installed):
    claude_cli.pin(root)
    old = claude_cli.pin_text(root)
    installed(NEWER)
    claude_cli.pin(root)
    update_worker_settings(root, paused=True)
    live_setup._write_state(root, {"state": "running", "pid": 1, "paused": True, "previous_pin": old})
    assert live_setup.running(root) is False
    view = live_setup.settings_view(root)
    assert view["checking"] is False and claude_cli.pin_text(root) == old
    assert load_worker_settings(root).paused is False
    assert live_setup.read_state(root)["code"] == "interrupted"
    assert live_setup.recover(root) is False


def test_only_one_check_runs_at_a_time(root, pauses, monkeypatch):
    lock = live_setup._lock(root)
    assert lock.acquire()
    try:
        monkeypatch.setattr(live_setup, "_lock", lambda _root: SimpleNamespace(acquire=lambda timeout=0: False))
        assert live_setup.check_accounts(root, [IDENTITY], make_check=FakeCheck())["code"] == "check_running"
        assert pauses == []
    finally:
        lock.release()


def test_the_command_runs_the_check_with_the_accounts_it_was_given(root, monkeypatch):
    seen = {}
    monkeypatch.setattr(live_setup, "check_accounts",
                        lambda backup, refs, repin: seen.update(refs=refs, repin=repin) or {"outcome": "on"})
    monkeypatch.setattr(live_setup.signal, "signal", lambda *_a: None)
    assert cli.main(["live-setup", "--account", IDENTITY, "--repin"], backup_root=root) == 0
    assert seen == {"refs": [IDENTITY], "repin": True}


def test_the_app_starts_the_check_detached_and_stops_it_with_an_interrupt(root, tmp_path, monkeypatch):
    started = {}

    class Process:
        code, signals = None, []

        def poll(self):
            return self.code

        def send_signal(self, signum):
            self.signals.append(signum)

    def popen(command, **kwargs):
        started.update(command=command, **kwargs)
        return Process()

    monkeypatch.setenv("XPC_SERVICE_NAME", "com.opensoft.openswap.menubar")
    live_setup._write_state(root, {"state": "done", "outcome": "on"})
    check = live_setup.CheckRun(root, [IDENTITY], repin=True, popen=popen, log=tmp_path / "logs" / "check.log")
    check.start()
    assert started["command"][-5:] == ["worker", "live-setup", "--account", IDENTITY, "--repin"]
    assert started["start_new_session"] is True and "XPC_SERVICE_NAME" not in started["env"]
    assert check.poll() == {}  # not the last check's result
    check.stop()
    assert Process.signals == [signal.SIGINT]
    Process.code = 1
    assert check.poll() == {"state": "done", "outcome": "refused", "code": "check_failed_unexpectedly",
                            "resumed": True}


def test_an_update_is_noticed_without_running_claude_code(root, installed, monkeypatch):
    claude_cli.pin(root)
    assert live_setup.installed_update(root) is None
    installed(NEWER)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("ran a program"))
    assert live_setup.installed_update(root) == "2.1.300"
    assert live_setup.installed_update(root, find=lambda: None) is None


# --- the setup window's step ----------------------------------------------------------------------


class FakeRun:
    """``CheckRun`` for the window: plays ``states``, then ends with the last one."""

    def __init__(self, *states, turn_on=None):
        self.states, self.turn_on, self.made, self.stopped = list(states), turn_on, [], 0

    def __call__(self, root, refs=(), *, repin=False):
        self.root = root
        self.made.append((tuple(refs), repin))
        return self

    def start(self):
        self.started = True

    def poll(self):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if state.get("outcome") == "on" and self.turn_on is not None:
            self.turn_on(self.root)
        return state

    def stop(self):
        self.stopped += 1
        self.states = [{"state": "done", "outcome": "stopped", "resumed": True}]


STEP = {"state": "running", "account": 1, "accounts": 1, "step": 3, "steps": 10, "label": "research job"}
PASSED = {"state": "done", "outcome": "on", "sessions": True, "resumed": True}


def _turn_on(root):
    live_setup.check_accounts(root, [IDENTITY], make_check=FakeCheck())


class Clicks(SetupWindow):
    """A window that presses each page's main button, unless ``clicks`` names its title or that button.

    A page that only shows work going on is left alone (a fast fake may end before it is ever drawn).
    """

    def __init__(self, **clicks):
        super().__init__()
        self.clicks = {key.replace("_", " "): action for key, action in clicks.items()}
        self.answers = self

    def __bool__(self):
        return True

    def pop(self, _index=0):
        page = self.shown[-1]
        primary = page["primary"] or {}
        for key in (page["title"], primary.get("title")):
            if key in self.clicks:
                return self.clicks[key]
        return [] if primary.get("action") in (None, "hide") else primary["action"]


def _step(check, *, runner=None, home=None, alone=False):
    """The live step then the summary, as Settings' button (or the end of the setup) runs them."""
    def steps(root, ui):
        ui.alone = alone
        run = live_steps.run

        def live_tasks(root, ui):
            run(root, ui, again=ui.alone, start=check, runner=runner or live_steps.SignInRunner, home=home)

        original, guided_setup.live_tasks = guided_setup.live_tasks, live_tasks
        try:
            guided_setup.run(root, ui, guided_setup.LIVE_STEPS)
        finally:
            guided_setup.live_tasks = original
    return steps


def _signs_in(root, **kwargs):
    login = _native_login(root, **kwargs)

    class Runner:
        canceled = False

        def __call__(self, argv, **kw):
            return login(argv, **kw)

        def cancel(self):
            self.canceled = True

    Runner.calls = login.calls
    return Runner


def _items(page):
    return {label: (value, mark) for label, value, mark in page["rows"][0]["items"]}


def _titles(window):
    return [page["title"] for page in window.shown]


def test_an_account_already_signed_in_is_only_asked_what_tasks_may_do_then_checked(root, pauses, home):
    check = FakeRun(STEP, PASSED, turn_on=_turn_on)
    window = _drive(root, Clicks(**{setup_window.MODE_TITLE: ["select:1", "continue"]}),
                    steps=_step(check, home=home))
    first, modes, ready = window.shown[:3]
    assert first["title"] == "Get Claude Code ready" and first["primary"]["title"] == "Continue"
    assert _items(first) == {"Claude Code": ("uses the one on this Mac", None), EMAIL: ("signed in", True),
                             "What tasks may do": ("you choose next", None), "Safety check": ("runs last", None)}
    assert modes["title"] == setup_window.MODE_TITLE and _choices(modes)[0]["selected"] is True
    assert ready["primary"]["title"] == "Run Check"
    assert _items(ready)["Claude Code"] == ("2.1.285", True)
    assert "5 to 15 minutes" in _notes(ready)[-1] and "quota" in _notes(ready)[-1]
    assert check.made == [((IDENTITY,), False)]
    done = window.shown[-1]
    assert _items(done)["Live tasks"] == ("on", True)
    settings = json.loads((claude_exec.profile_for(root, IDENTITY) / "settings.json").read_text())
    assert settings["permissions"]["defaultMode"] == "acceptEdits"


def test_a_sign_in_opens_the_browser_only_for_the_account_that_needs_it(tmp_path, installed, pauses, home):
    root = setup_root(tmp_path, prepared=False)
    update_worker_settings(root, enabled=True)
    cli.set_worker_account(root, "claude:4")
    runner = _signs_in(root)
    check = FakeRun(PASSED, turn_on=_turn_on)
    window = _drive(root, Clicks(), steps=_step(check, runner=runner, home=home))
    assert _items(window.shown[0])[EMAIL] == ("signs in once, in your browser", None)
    assert live_steps.OWN_SIGN_IN.format(name="Claude Code") in _notes(window.shown[0])
    assert [argv[1:] for argv, _env, _lease in runner.calls] == [["auth", "login", "--claudeai", "--email", EMAIL]]
    ready = next(page for page in window.shown if (page["primary"] or {}).get("title") == "Run Check")
    assert _items(ready)[EMAIL] == ("signed in", True) and _live(root)


def test_a_failed_sign_in_says_so_and_never_starts_the_check(tmp_path, installed, pauses, home):
    root = setup_root(tmp_path, prepared=False)
    update_worker_settings(root, enabled=True)
    cli.set_worker_account(root, "claude:4")
    check = FakeRun(PASSED)
    window = _drive(root, Clicks(),
                    steps=_step(check, runner=_signs_in(root, email=None, code=1), home=home))
    held = next(page for page in window.pages if any("sign-in" in note and note.startswith("✗")
                                                     for note in _notes(page)))
    assert _notes(held) == ["✗ The sign-in didn't finish."] and check.made == []


def test_not_now_changes_nothing(root, pauses, home):
    check = FakeRun(PASSED)
    window = _drive(root, ["no", "done"], steps=_step(check, home=home))
    assert _titles(window) == ["Get Claude Code ready", setup_window.ALMOST]
    assert setup_window.LIVE_OFF in _notes(window.shown[-1])
    assert check.made == [] and claude_cli.pin_text(root) is None and pauses == []


def test_a_mac_that_is_ready_passes_the_step_in_silence_in_the_full_setup(root, pauses, home):
    claude_cli.pin(root)
    _turn_on(root)
    check = FakeRun(PASSED)
    window = _drive(root, ["done"], steps=_step(check, home=home))
    assert _titles(window) == [setup_window.SET_UP if load_worker_settings(root).control_service_url
                               else setup_window.ALMOST]
    assert check.made == []


def test_check_again_after_an_update_checks_the_new_version(root, pauses, installed, home):
    claude_cli.pin(root)
    _turn_on(root)
    installed(NEWER)
    check = FakeRun(PASSED)
    window = _drive(root, Clicks(), steps=_step(check, home=home, alone=True))
    first = window.shown[0]
    assert first["title"] == "Check Claude Code again" and first["primary"]["title"] == "Run Check"
    assert _items(first)["Claude Code"] == ("2.1.285 → 2.1.300", None)
    assert _notes(first)[0] == "Tasks keep using 2.1.285 until the new version passes."
    assert check.made == [((IDENTITY,), True)]
    assert all(page["progress"] is None for page in window.pages)


def test_a_mac_without_claude_code_says_what_to_do(root, pauses, home, monkeypatch):
    monkeypatch.setattr(claude_cli, "find_installed", lambda *_a, **_k: None)
    window = _drive(root, ["yes", "continue", "done"], steps=_step(FakeRun(PASSED), home=home))
    assert any(live_steps.PROBLEMS["not_installed"] in note for page in window.shown for note in _notes(page))


def test_the_check_can_be_stopped_from_its_page(root, pauses, home):
    claude_cli.pin(root)
    live_cli.claude_prepare(root, IDENTITY, mode="default")
    check = FakeRun(STEP)
    window = _drive(root, Clicks(**{"Checking Claude Code": "stop"}), steps=_step(check, home=home))
    page = window.shown[1]
    assert page["leading"] == {"title": "Stop Check", "action": "stop"} and page["primary"]["title"] == "Close"
    assert check.stopped == 1
    held = window.shown[2]
    assert _notes(held)[0].startswith("✗ The check was stopped. Live tasks stay off.")


def test_the_progress_page_says_where_the_check_is():
    state = live_setup.LiveSetup(supported=True, accounts=(
        live_setup.TaskAccount("claude:a", "claude", "1", "a@x.com", True, False),))
    page = live_steps.progress_page(state, STEP)
    assert page["rows"] == [{"kind": "progress", "label": "Step 3 of 10: running a short task", "value": 2,
                             "total": 10}]
    second = live_steps.progress_page(state, {**STEP, "account": 2, "accounts": 2})
    assert second["rows"][0]["label"].startswith("Account 2 of 2. Step 3 of 10") and second["rows"][0]["value"] == 12
    assert live_steps.progress_page(state, {})["rows"][0]["label"] == "Starting…"


def test_every_step_the_checks_run_has_words():
    from openswap.worker.live_check import LiveCheck
    from openswap.worker.live_check_claude import ClaudeLiveCheck

    labels = {label for kind in (LiveCheck, ClaudeLiveCheck)
              for label, _run in kind._steps(SimpleNamespace(_static={}), None, Path("/x"), "")}
    assert labels | {"session round trip"} == set(live_steps.STEP_WORDS)


def test_no_line_of_the_step_names_a_terminal_command():
    lines = [*live_steps.PROBLEMS.values(), live_steps.INTRO, live_steps.CHECK_COST, live_steps.RUNS_ON,
             live_steps.MODE_QUESTION, live_steps.CODEX_QUESTION, setup_window.LIVE_OFF, guided_setup.LIVE_NEXT]
    lines += [live_steps.result_words({"outcome": kind, "code": "x", "resumed": False}, was_ready=ready)[1]
              for kind in ("on", "failed", "stopped", "refused") for ready in (True, False)]
    assert all("`" not in line and "openswap worker" not in line for line in lines)


def test_copying_the_owners_settings_shows_the_actual_rules(home):
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps({"permissions": {
        "defaultMode": "acceptEdits", "allow": ["Bash(gh pr merge *)", "Bash(ls:*)", "WebSearch", "WebFetch"],
        "deny": ["Read(//secrets/**)"]}}))
    asked = {}

    def pick(question, options, default):
        asked.update(options=options, default=default)
        return 3

    assert live_steps._choose_claude(SimpleNamespace(pick=pick), home) == {"copy_settings": True}
    title, detail = asked["options"][3]
    assert title == "Same as my Claude Code" and asked["default"] == 0
    assert detail == ("Edits files without asking; allows Bash(gh pr merge *), Bash(ls:*), WebSearch and 1 more; "
                      "blocks Read(//secrets/**).")


def test_canceling_a_sign_in_ends_its_process():
    runner = live_steps.SignInRunner()
    import threading

    threading.Timer(0.2, runner.cancel).start()
    began = time.monotonic()
    result = runner(["/bin/sleep", "30"], env={}, check=False)
    assert result.returncode == 1 and runner.canceled and time.monotonic() - began < 10


# --- closing the window while the check runs ------------------------------------------------------


def test_a_closed_window_lets_the_check_go_on_and_a_notification_says_the_result(root, pauses, home, monkeypatch):
    claude_cli.pin(root)
    live_cli.claude_prepare(root, IDENTITY, mode="default")
    window = Clicks(**{"Checking Claude Code": "hide"})
    notes = []
    app = setup_app(root, window, _notify=notes.append, _alert=window.alert, _prompt=None, _wait_dialog=None)
    check = FakeRun(STEP, turn_on=_turn_on)
    monkeypatch.setattr(live_steps, "CheckRun", check)
    monkeypatch.setattr(live_steps.run, "__kwdefaults__", {**live_steps.run.__kwdefaults__, "start": check})
    app._on_setting("remote_tasks_live", None)
    deadline = time.monotonic() + 10
    while not app._guided_setup.hidden:
        assert time.monotonic() < deadline
        app._drain_guided_setup()
        if window.fresh:
            window.fresh = False
            app._on_remote_setup_action(window.pop())
        time.sleep(0.005)
    assert window.visible is False and notes == [] and check.stopped == 0
    # Choosing Live tasks again brings the running check back.
    app._on_setting("remote_tasks_live", None)
    assert window.visible is True and window.shown[-1]["title"] == "Checking Claude Code"
    app._on_remote_setup_action("close")
    assert window.visible is False
    check.states = [PASSED]
    settle_setup(app)
    assert [(note.title, note.body) for note in notes] == [
        ("Live tasks are on", "Live tasks are on. This Mac can run tasks now.")]


# --- Settings › Remote and General ----------------------------------------------------------------


def _row(rows, row_id):
    return next((row for row in rows if row["id"] == row_id), None)


VIEW = {"supported": True, "accounts": 1, "ready": True, "claude_version": "2.1.285", "claude_update": None,
        "checking": False}


@pytest.mark.parametrize("view, detail, title, disabled", [
    (VIEW, "on · Claude Code 2.1.285", "Check Again…", False),
    ({**VIEW, "ready": False}, "off", "Turn On…", False),
    ({**VIEW, "checking": True}, "checking…", "Show…", False),
    ({**VIEW, "accounts": 0, "ready": False}, "pick an account first", "Turn On…", True),
    ({**VIEW, "supported": False, "ready": False}, "needs Apple silicon", "Turn On…", True),
])
def test_the_live_tasks_row(view, detail, title, disabled):
    (row,) = menubar_display.live_tasks_rows({"live_setup": view})
    assert (row["detail"], row["title"], row["disabled"]) == (detail, title, disabled)


def test_an_update_shows_a_hint_only_while_tasks_still_work():
    rows = menubar_display.live_tasks_rows({"live_setup": {**VIEW, "claude_update": "2.1.300"}})
    assert rows[1]["label"] == ("Claude Code was updated to 2.1.300. Tasks keep using 2.1.285 until you check again.")
    assert "tone" not in rows[1]
    assert len(menubar_display.live_tasks_rows({"live_setup": {**VIEW, "ready": False, "claude_update": "2"}})) == 1
    assert menubar_display.live_tasks_rows({}) == []


def test_the_task_limit_popup_offers_every_limit_the_worker_knows():
    from openswap.worker.permissions import OVERRIDES

    assert tuple(menubar_display.TASK_LIMITS) == OVERRIDES
    (row,) = menubar_display._task_limit_row({"permission_override": "no-shell"})
    assert row["value"] == "no-shell" and row["kind"] == "popup"
    assert menubar_display._task_limit_row({}) == []


def test_the_status_line_says_the_check_runs_instead_of_paused():
    snapshot = {"process_state": "running", "remote_connectivity": "online", "live_setup": {**VIEW, "checking": True}}
    assert menubar_display.remote_status_line(snapshot, enabled=True, paused=True) == (
        "muted", "Running the live task check…")


def test_general_offers_the_update_only_when_there_is_one():
    assert _row(menubar_display.this_mac_rows({}), "openswap_update") is None
    row = _row(menubar_display.this_mac_rows({"update": "0.4.11"}), "openswap_update")
    assert row["label"] == "OpenSwap 0.4.11 is available" and row["disabled"] is False
    assert _row(menubar_display.this_mac_rows({"update": "0.4.11", "updating": True}), "openswap_update")["disabled"]


def test_the_update_refreshes_homebrew_first_and_outlives_the_app(tmp_path, monkeypatch):
    from openswap import uninstall

    brew = tmp_path / "bin" / "brew"
    brew.parent.mkdir()
    brew.write_text('#!/bin/sh\necho "$@"\n')
    brew.chmod(0o755)
    monkeypatch.setattr(uninstall, "homebrew_brew", lambda: brew)
    assert update_check.can_update_from_app()
    assert update_check.update_notice_body() == "Update it in OpenSwap's Settings › General."
    process = update_check.start_update(home=tmp_path)
    assert process.wait(timeout=20) == 0
    assert update_check.update_log_path(tmp_path).read_text().splitlines() == ["update", "upgrade --cask openswap"]
    monkeypatch.setattr(uninstall, "homebrew_brew", lambda: None)
    assert not update_check.can_update_from_app()
    assert update_check.update_notice_body() == update_check.upgrade_hint()
    with pytest.raises(OSError):
        update_check.start_update(home=tmp_path)


@pytest.mark.parametrize("saves, value, diagnostic", [(True, "read-only", None), (False, "follow", "limit_not_saved")])
def test_the_task_limit_is_saved_from_settings(root, monkeypatch, saves, value, diagnostic):
    monkeypatch.setattr(cli, "read_status", lambda _root: {"process_state": "stopped"})
    if not saves:
        monkeypatch.setattr(cli, "set_permission_override", lambda *_a: (_ for _ in ()).throw(OSError("disk")))
    app = _settings_app(root)
    status = _settings(app, "remote_tasks_limit", "read-only")
    assert cli.permission_override(root) == value
    assert status["diagnostic_notice"] == diagnostic


class _Update:
    """The update's process: ``returncode`` is None while it runs."""

    returncode = None

    def poll(self):
        return self.returncode


@pytest.fixture
def updating(monkeypatch, tmp_path):
    """A menu bar app that found 0.4.11; ``app.answers`` are its alerts' buttons, ``app.runs`` its updates."""
    app = extract_class(menubar.__file__, "MenuBarApp", {"on_update", "_offer_update", "_poll_update",
                                                         "_reload_settings"},
                        {"NotificationCopy": menubar.NotificationCopy, "SETTINGS_PAGE": menubar.SETTINGS_PAGE,
                         "subprocess": SimpleNamespace(run=lambda argv, **_kw: app.opened.append(argv))})()
    app.switcher = SimpleNamespace(backup_dir=tmp_path)
    app.answers, app.alerts, app.opened, app.notes, app.reloads, app.runs = [], [], [], [], [], []
    app._alert = lambda **kw: app.alerts.append(kw["title"]) or (app.answers.pop(0) if app.answers else 0)
    app._notify, app._show_error = app.notes.append, app.alerts.append
    app._panel = SimpleNamespace(is_shown=lambda: True, _page=menubar.SETTINGS_PAGE,
                                 reload=lambda: app.reloads.append(1))
    app._update_shown, app._update_process, app._guided_setup = "0.4.11", None, None
    monkeypatch.setattr(update_check, "can_update_from_app", lambda: True)
    monkeypatch.setattr(update_check, "start_update", lambda: app.runs.append(_Update()) or app.runs[-1])
    return app


def test_update_now_runs_one_update_and_says_how_it_ended(updating):
    updating.answers = [0]
    updating.on_update(None)
    assert updating.runs == [] and updating.alerts == ["Update to OpenSwap 0.4.11?"]
    updating.answers = [1]
    updating.on_update(None)
    updating.on_update(None)  # already running
    updating._poll_update()
    assert len(updating.runs) == 1 and len(updating.reloads) == 1 and updating.notes == []
    updating.runs[0].returncode = 0
    updating._poll_update()
    assert updating._update_process is None and len(updating.reloads) == 2
    assert [note.title for note in updating.notes] == ["OpenSwap was updated"]


def test_a_failed_update_offers_its_log(updating):
    updating.answers = [1, 1]
    updating.on_update(None)
    updating.runs[0].returncode = 1
    updating._poll_update()
    assert updating.alerts[-1] == "The update didn't finish"
    assert updating.opened == [["open", str(update_check.update_log_path())]] and updating.notes == []


def test_an_update_waits_for_a_running_setup(updating):
    updating._guided_setup = object()
    updating.answers = [1]
    updating.on_update(None)
    assert updating.runs == [] and updating.alerts == ["OpenSwap 0.4.11 is available"]


def test_without_homebrew_the_release_notes_are_offered_as_before(updating, monkeypatch):
    monkeypatch.setattr(update_check, "can_update_from_app", lambda: False)
    updating.on_update(None)
    assert updating.alerts == ["OpenSwap 0.4.11 is available"] and updating.runs == []
