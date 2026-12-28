"""Live tasks from the app: the check's own process, the setup window's step, and Settings.

Claude Code is a shell script, its sign-in a stand-in and the live check a
fake that returns evidence: no network, no quota, no real account or worker.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from openswap import menubar_display
from openswap.settings import (
    WorkerWorkspace, configure_worker_local_policy, load_live_execution, load_worker_settings, update_worker_settings,
)
from openswap.worker import claude_cli, claude_exec, cli, guided_setup, live, live_cli, live_setup, live_steps, setup_window
from openswap.worker.live_check import SESSION_GATE, CheckRefused
from tests.menubar_harness import SetupWindow, settle_setup, setup_app
from tests.test_remote_setup_window import _choices, _drive, _notes, _settings, _settings_app
from tests.test_worker_claude import (  # noqa: F401 (fixtures)
    EMAIL, IDENTITY, Child, SimulatedClaudeMac, _claude_evidence, _native_login, apple_silicon, fake_claude,
    private_copies, setup_root,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Claude tasks run only on macOS")

VERSION, NEWER = "2.1.285 (Claude Code)", "2.1.300 (Claude Code)"


@pytest.fixture(autouse=True)
def host(monkeypatch):
    monkeypatch.setattr(live, "host_binding", lambda root, **kw: "4e" * 32)
    monkeypatch.setattr(live, "_HOST_CACHE", {})
    monkeypatch.setattr(live_steps, "POLL_SECONDS", 0.001)


@pytest.fixture(autouse=True)
def stop_signals():
    """A finished check ignores stop signals. In the app its process then ends; here the next tests' children would too."""
    restore = signal.signal
    saved = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    yield
    for signum, handler in saved.items():
        restore(signum, handler)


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
    (FakeCheck(fail=("stop",)), {"outcome": "failed", "failed": ["stop"], "account_number": 1,
                                  "account_ref": IDENTITY}),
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


@pytest.mark.parametrize("ref, kind", [(IDENTITY, "ClaudeLiveCheck"), ("codex:" + "a" * 64, "LiveCheck")])
def test_the_real_check_is_made_for_the_account_it_was_given(root, ref, kind):
    account = SimpleNamespace(provider=ref.split(":")[0], account_ref=ref)
    check = live_setup._make_check(root, account, print)
    assert type(check).__name__ == kind and check.selector == ref and check.progress is None


def test_the_real_claude_check_runs_through_the_app_from_start_to_live(tmp_path, installed, pauses, home, monkeypatch):
    """The whole of ``ClaudeLiveCheck`` with a simulated launchd and Claude Code, not a stand-in for the check."""
    root = setup_root(tmp_path)
    configure_worker_local_policy(root, pinned_account_ref=IDENTITY,
                                  workspaces=(WorkerWorkspace("research", (root / "research").resolve()),))
    update_worker_settings(root, enabled=True)
    claude_cli.pin(root)
    mac, steps = SimulatedClaudeMac(home), []

    def make(backup, account, out):
        check = live_setup._make_check(backup, account, out)
        check.containment, check._run, check._home = mac, mac.run, home
        check._verify = lambda **_kw: claude_cli.verify(backup, check_version=False)
        check._live_sessions, check._sleep = (lambda _pid: False), (lambda _s: None)
        check._list_processes = lambda: []
        check._spawn_child = lambda payload: Child(check, payload)
        return check

    write = live_setup._write_state
    monkeypatch.setattr(live_setup, "_write_state", lambda backup, state: steps.append(state.get("step"))
                        or write(backup, state))
    result = live_setup.check_accounts(root, [IDENTITY], make_check=make)
    assert result["outcome"] == "on", result
    assert _live(root) and live_setup.read(root).ready and pauses == [True, False]
    seen = [step for step in steps if step]
    assert seen == list(range(1, max(seen) + 1))


def _kill_during(root, monkeypatch, during):
    """The state a check leaves when its process dies inside ``during`` (a function of ``live_setup``)."""
    saved = {}
    original = getattr(live_setup, during)

    def dying(*args):
        saved.setdefault("state", live_setup.read_state(root))
        return original(*args)

    monkeypatch.setattr(live_setup, during, dying)
    return saved


def test_a_kill_after_every_account_passed_keeps_the_new_version(root, pauses, installed, monkeypatch):
    claude_cli.pin(root)
    _turn_on(root)
    installed(NEWER)
    saved = _kill_during(root, monkeypatch, "_clean_up")
    live_setup.check_accounts(root, [IDENTITY], repin=True, make_check=FakeCheck())
    assert "previous_pin" not in saved["state"]
    live_setup._write_state(root, saved["state"])
    live_setup.recover(root)
    assert live_setup.read(root).ready and live_setup.read(root).claude_version == "2.1.300"


def test_a_failure_while_moving_to_the_new_version_keeps_all_of_the_earlier_one(root, pauses, installed, monkeypatch):
    claude_cli.pin(root)
    _turn_on(root)
    installed(NEWER)
    turn_on = live_setup._turn_on

    def fails(*args):
        turn_on(*args)
        raise live.LiveModeError("host_unverifiable")

    monkeypatch.setattr(live_setup, "_turn_on", fails)
    result = live_setup.check_accounts(root, [IDENTITY], repin=True, make_check=FakeCheck())
    assert result == {"outcome": "refused", "code": "host_unverifiable"}
    assert live_setup.read(root).ready and live_setup.read(root).claude_version == "2.1.285"


def test_a_late_clean_up_leaves_what_the_owner_finished_in_the_terminal(root, pauses, installed):
    claude_cli.pin(root)
    _turn_on(root)
    old = claude_cli.pin_text(root)
    installed(NEWER)
    claude_cli.pin(root)
    _turn_on(root)
    update_worker_settings(root, paused=True)
    live_setup._write_state(root, {"state": "running", "pid": 1, "paused": True, "previous_pin": old})
    assert cli.main(["pause"], backup_root=root) == 0
    live_setup.recover(root)
    assert live_setup.read(root).ready and live_setup.read(root).claude_version == "2.1.300"
    assert load_worker_settings(root).paused is True  # paused by the owner since


GONE = 2 ** 22 + 7  # above macOS's and Linux's default highest pid


def test_a_killed_check_frees_its_account_once_its_task_is_proven_stopped(root, pauses, monkeypatch):
    from openswap.worker.leases import AccountLeaseStore

    claude_cli.pin(root)
    store = AccountLeaseStore(root, "claude")
    store.acquire(job_id="livecheck-" + "a" * 32, account_identity=IDENTITY, worker_pid=GONE, worker_epoch=1, ttl_s=99)
    live_setup._write_state(root, {"state": "running", "pid": GONE, "paused": False})
    assert live_setup.recover(root) is True
    assert store.read_current().state == "released"
    # One that can't be proven stays taken, and so does a running check's.
    monkeypatch.setattr("openswap.worker.live_check.LiveCheck._settle_uncertain", lambda *_a: False)
    store.acquire(job_id="livecheck-" + "b" * 32, account_identity=IDENTITY, worker_pid=GONE, worker_epoch=2, ttl_s=99)
    live_setup.free_checked_accounts(root)
    assert store.read_current().state != "released"


@pytest.mark.parametrize("child", ["running", "ended", "reused"])
def test_an_app_killed_during_a_sign_in_frees_its_account(root, child):
    from openswap.worker.leases import AccountLeaseStore

    store = AccountLeaseStore(root, "claude")
    store.acquire(job_id="prepare-" + "a" * 32, account_identity=IDENTITY, worker_pid=GONE, worker_epoch=1, ttl_s=99)
    process = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
    try:
        with live_setup.sign_in_record(root, "claude") as note:
            note(process.pid)
            record = json.loads(live_setup._sign_in_path(root).read_text())
        assert not live_setup._sign_in_path(root).exists() and record["started"]
        record["app"] = GONE
        if child == "reused":
            record["started"] = "Thu Jan  1 00:00:00 1970"
        if child == "ended":
            process.kill()
            process.wait()
        else:
            threading.Thread(target=process.wait, daemon=True).start()
        live_setup._sign_in_path(root).write_text(json.dumps(record))
        live_setup.recover(root)
        assert store.read_current().state == "released" and not live_setup._sign_in_path(root).exists()
        assert (process.poll() is None) is (child == "reused")
    finally:
        process.kill()


def test_a_sign_in_that_still_runs_in_this_app_is_left_alone(root):
    with live_setup.sign_in_record(root, "claude"):
        live_setup.recover(root)
        assert live_setup._sign_in_path(root).exists()


@pytest.mark.parametrize("error, code", [
    (cli.ClaudeSwitchError("worker_lifecycle_busy"), "worker_busy"), (cli.IpcError("timeout"), "pause_refused"),
])
def test_a_pause_that_fails_says_so(root, monkeypatch, error, code):
    claude_cli.pin(root)
    calls = []

    def pause(_root, paused):
        calls.append(paused)
        if paused:
            raise error
        return {"accepted": True}

    monkeypatch.setattr(cli, "request_pause", pause)
    result = live_setup.check_accounts(root, [IDENTITY], make_check=FakeCheck())
    assert result == {"outcome": "refused", "code": code} and not _live(root)


def test_a_new_version_is_not_pinned_while_a_terminal_check_runs(root, installed, monkeypatch):
    claude_cli.pin(root)
    _turn_on(root)
    update_worker_settings(root, paused=True)
    installed(NEWER)
    monkeypatch.setattr(cli, "_LIFECYCLE_LOCK_TIMEOUT_SECONDS", 0.05)
    with cli.lifecycle_lock(root):
        result = live_setup.check_accounts(root, [IDENTITY], repin=True, make_check=FakeCheck())
    assert result["code"] == "worker_busy" and live_setup.read(root).claude_version == "2.1.285"


@pytest.mark.parametrize("path, update", [
    ("/opt/homebrew/Caskroom/claude-code/2.1.300/claude", "2.1.300"),
    ("/opt/homebrew/Caskroom/claude-code/2.1.99/claude", None),  # an older second install
    ("/usr/local/bin/claude", None),  # another install that names no version
])
def test_only_a_newer_claude_code_is_an_update(root, path, update):
    claude_cli.pin(root)
    assert live_setup.installed_update(root, find=lambda: _Path(path)) == update


class _Path(str):
    def stat(self):
        return SimpleNamespace(st_size=1)


def test_a_second_check_is_followed_not_started(root, monkeypatch):
    monkeypatch.setattr(live_setup, "running", lambda _root: True)
    live_setup._write_state(root, {"state": "running", "pid": 1})
    check = live_setup.CheckRun(root, [IDENTITY], popen=lambda *_a, **_k: pytest.fail("started a second check"))
    check.start()
    assert check.poll()["state"] == "running"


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
    threading.Timer(0.2, runner.cancel).start()
    began = time.monotonic()
    result = runner(["/bin/sleep", "30"], env={}, check=False)
    assert result.returncode == 1 and runner.canceled and time.monotonic() - began < 10


def test_kickoffs_links_are_taken_out_without_a_sign_in(root, pauses, home):
    from openswap.session import SHARE_MANIFEST

    claude_cli.pin(root)
    live_cli.claude_prepare(root, IDENTITY, mode="default")
    profile = claude_exec.profile_for(root, IDENTITY)
    (profile / SHARE_MANIFEST).write_text('["CLAUDE.md"]')
    check = FakeRun(PASSED, turn_on=_turn_on)
    window = _drive(root, Clicks(), steps=_step(check, home=home, runner=_signs_in(root)))
    first = window.shown[0]
    assert first["primary"]["title"] == "Continue" and live_steps.SHARED in _notes(first)
    assert not claude_exec.profile_shared(profile) and check.made == [((IDENTITY,), False)]


def test_quitting_ends_a_sign_in_and_waits_for_its_account():
    ui = setup_window.WindowPrompts(SimpleNamespace(), SimpleNamespace(), None)
    stop, order = threading.Event(), []

    def sign_in():
        with ui.working({"title": "Finish in your browser"}, on_stop=stop.set):
            stop.wait(10)
            order.append("let go")

    thread = threading.Thread(target=sign_in)
    thread.start()
    while ui._work is None:
        time.sleep(0.001)
    ui.quit()
    order.append("quit")
    thread.join()
    assert order == ["let go", "quit"]
    with ui.working({"title": "Checking"}, on_stop=lambda: order.append("stopped"), background=True):
        ui.quit()  # a check goes on without the app
    assert "stopped" not in order


def test_a_working_page_is_drawn_again_only_when_it_changed():
    window = SetupWindow()
    ui = setup_window.WindowPrompts(SimpleNamespace(), window, None)
    ui._step = 3
    state = live_setup.LiveSetup(supported=True)
    with ui.working(live_steps.progress_page(state, {}), on_stop=None, background=True) as update:
        ui.serve()
        update(live_steps.progress_page(state, {}))
        ui.serve()
        assert len(window.pages) == 1
        update(live_steps.progress_page(state, STEP))
        ui.serve()
        assert len(window.pages) == 2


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


@pytest.mark.parametrize("saves, value, diagnostic", [(True, "read-only", None), (False, "follow", "limit_not_saved")])
def test_the_task_limit_is_saved_from_settings(root, monkeypatch, saves, value, diagnostic):
    monkeypatch.setattr(cli, "read_status", lambda _root: {"process_state": "stopped"})
    if not saves:
        monkeypatch.setattr(cli, "set_permission_override", lambda *_a: (_ for _ in ()).throw(OSError("disk")))
    app = _settings_app(root)
    status = _settings(app, "remote_tasks_limit", "read-only")
    assert cli.permission_override(root) == value
    assert status["diagnostic_notice"] == diagnostic


FAILED = {"state": "done", "outcome": "failed", "failed": ["the account", "stop"], "account_number": 1,
          "account_ref": IDENTITY, "resumed": True}


def test_a_check_whose_tasks_never_started_says_why(root, pauses):
    claude_cli.pin(root)

    def check(errors):
        made = FakeCheck(fail=("research_run", "stop"))

        def make(*args):
            inner = made(*args)
            run = inner.run
            inner.run = lambda: {**run(), "errors": errors}
            return inner
        return live_setup.check_accounts(root, [IDENTITY], make_check=make)

    refused = "ProviderLaunchRefused: provider_unavailable"
    assert check({"research job": f"{refused} (run_dir_not_fresh)"})["not_started"] == "run_dir_not_fresh"
    assert check({"research job": refused})["not_started"] == "provider_unavailable"
    # It started, so the failed tests are the news.
    assert "not_started" not in check({"stop": refused})


def test_the_failed_page_names_the_account_and_what_failed():
    state = live_setup.LiveSetup(supported=True, accounts=(
        live_setup.TaskAccount(IDENTITY, "claude", "1", "a@x.com", True, False),))
    page = live_steps.failed_page(FAILED, state, was_ready=False)
    assert page["title"] == "The check didn't pass"
    assert page["body"] == "a@x.com didn't pass every test. Live tasks stay off."
    assert page["rows"] == [{"kind": "summary", "items": [("The account", "didn't pass", False),
                                                          ("Stop", "didn't pass", False)]}]
    page = live_steps.failed_page({**FAILED, "not_started": "run_dir_not_fresh", "resumed": False}, state,
                                  was_ready=True)
    assert page["body"] == "No test task could start on a@x.com. Tasks keep running as before."
    assert _notes(page) == ["Error: run_dir_not_fresh", live_steps.STILL_PAUSED]
    page = live_steps.failed_page({**FAILED, "not_started": "provider_auth_unavailable"}, state, was_ready=False)
    assert page["body"].startswith("a@x.com isn't signed in for tasks.")


def test_try_again_runs_the_check_again_and_not_now_leaves_it_off(root, pauses, home):
    claude_cli.pin(root)
    live_cli.claude_prepare(root, IDENTITY, mode="default")
    check = FakeRun(FAILED)
    clicks = iter(["yes", "no"])

    class Once(Clicks):
        def pop(self, _index=0):
            return next(clicks) if self.shown[-1]["title"] == live_steps.FAILED_TITLE else super().pop()

    window = _drive(root, Once(), steps=_step(check, home=home, alone=True, runner=_signs_in(root)))
    assert [page["title"] for page in window.shown].count(live_steps.FAILED_TITLE) == 2
    assert check.made == [((IDENTITY,), False)] * 2 and not _live(root)


def test_try_again_keeps_saying_that_new_tasks_are_paused(root, pauses, home):
    claude_cli.pin(root)
    live_cli.claude_prepare(root, IDENTITY, mode="default")
    update_worker_settings(root, paused=True)
    check = FakeRun({**FAILED, "resumed": False}, FAILED)
    clicks = iter(["yes", "no"])

    class Once(Clicks):
        def pop(self, _index=0):
            return next(clicks) if self.shown[-1]["title"] == live_steps.FAILED_TITLE else super().pop()

    window = _drive(root, Once(), steps=_step(check, home=home, alone=True, runner=_signs_in(root)))
    failed = [page for page in window.shown if page["title"] == live_steps.FAILED_TITLE]
    assert [live_steps.STILL_PAUSED in _notes(page) for page in failed] == [True, True]


def test_try_again_after_a_followed_check_keeps_saying_that_new_tasks_are_paused(root, pauses, home, monkeypatch):
    claude_cli.pin(root)
    live_cli.claude_prepare(root, IDENTITY, mode="default")
    update_worker_settings(root, paused=True)
    running = iter([True])
    monkeypatch.setattr(live_setup, "running", lambda _root: next(running, False))
    check = FakeRun({**FAILED, "resumed": False}, FAILED)
    clicks = iter(["yes", "no"])

    class Once(Clicks):
        def pop(self, _index=0):
            return next(clicks) if self.shown[-1]["title"] == live_steps.FAILED_TITLE else super().pop()

    window = _drive(root, Once(), steps=_step(check, home=home, alone=True, runner=_signs_in(root)))
    failed = [page for page in window.shown if page["title"] == live_steps.FAILED_TITLE]
    assert [live_steps.STILL_PAUSED in _notes(page) for page in failed] == [True, True]


def test_only_the_last_page_of_a_run_from_settings_says_done(root, pauses, home):
    claude_cli.pin(root)
    live_cli.claude_prepare(root, IDENTITY, mode="default")
    stopped = {"state": "done", "outcome": "stopped", "resumed": True}

    def drive(steps):
        def run(root, ui):
            ui.alone = True
            steps(root, ui)
        return _drive(root, Clicks(), steps=run).shown

    # A summary page follows...
    pages = drive(_step(FakeRun(stopped), home=home, alone=True, runner=_signs_in(root)))
    held = next(page for page in pages if any("was stopped" in note for note in _notes(page)))
    assert held["primary"]["title"] == "Continue" and held["leading"]["title"] == "Close Setup"
    # ...or nothing does.

    def step_only(root, ui):
        ui.section(guided_setup.WINDOW_STEPS[3][1])
        live_steps.run(root, ui, again=True, start=FakeRun(stopped), runner=_signs_in(root), home=home)
    last = drive(step_only)[-1]
    assert last["primary"]["title"] == "Done" and last["leading"] is None and last["skip"] is None
