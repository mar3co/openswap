"""Turning on live tasks from the menu bar app: what is ready, and the check that turns them on.

The terminal does this with ``worker claude pin``, ``worker claude prepare``
(or ``codex install`` and ``codex login``), ``worker pause``, ``worker
live-check`` and ``worker pause --off``. The app uses the same functions for
the accounts already in OpenSwap: every account a task may run on (the pinned
one and the allowed ones), because the worker takes no task while any of them
is unchecked.

The check runs in a process of its own (:func:`main`, started by
:class:`CheckRun`), so quitting or updating the app never leaves a check half
done. That process pauses the worker, checks each account, turns live tasks on
and always puts the pause back. With ``--repin`` it first pins the Claude Code
installed now, and puts the earlier pin back unless every account passes, so
tasks never stop working because a new version failed its check. What it does
and how it ended is in ``worker/live-setup.json`` (no paths, output or
sign-ins); :func:`recover` finishes the clean-up after a process that was
killed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from openswap.exceptions import ClaudeSwitchError
from openswap.settings import load_worker_settings
from openswap.worker import claude_cli, codex_cli

COMMAND = "live-setup"
# How the check ended (``outcome`` in the state file).
ON, FAILED, REFUSED, STOPPED = "on", "failed", "refused", "stopped"
_VERSION_IN_PATH = re.compile(r"(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])")


@dataclass(frozen=True)
class TaskAccount:
    """An account tasks may run on, as the app shows it."""

    ref: str
    provider: str
    number: str
    name: str  # its email (or nickname when it has none)
    signed_in: bool
    checked: bool
    # Whether the account has its own permission settings for tasks (False: the provider's defaults).
    chosen: bool = True


@dataclass(frozen=True)
class LiveSetup:
    supported: bool
    accounts: tuple[TaskAccount, ...] = ()
    # The Claude Code tasks use ("2.1.352"), or None with why it can't be used.
    claude_version: str | None = None
    claude_problem: str | None = None
    # The Claude Code installed now, when it isn't the one tasks use ("" without a version).
    claude_update: str | None = None
    codex_problem: str | None = None

    @property
    def ready(self) -> bool:
        """Whether tasks can run: every account they may use passed the check."""
        return self.supported and bool(self.accounts) and all(account.checked for account in self.accounts)

    @property
    def unchecked(self) -> bool:
        """Whether an account tasks may use has no passing check, which stops every task."""
        return any(not account.checked for account in self.accounts)

    @property
    def providers(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(account.provider for account in self.accounts))

    def problem(self, provider: str) -> str | None:
        return self.claude_problem if provider == "claude" else self.codex_problem

    def to_check(self, *, again: bool = False) -> tuple[TaskAccount, ...]:
        """The accounts a check is due on. ``again``: every one, except that a Codex
        account that passed has nothing new to check while Claude Code changed."""
        if not again:
            return tuple(account for account in self.accounts if not account.checked)
        if self.claude_update is not None:
            return tuple(account for account in self.accounts
                         if account.provider == "claude" or not account.checked)
        return self.accounts


def installed_update(backup_root: Path, *, find=None) -> str | None:
    """The version of an installed Claude Code that isn't the pinned one ("" when its path names none), or None.

    Cheap, for a notice: it compares where Claude Code is and its size, and
    never runs or hashes it. Pinning hashes it.
    """
    record = claude_cli.pin_record(backup_root)
    source, binary = record.get("source"), record.get("binary")
    if not isinstance(source, str) or not isinstance(binary, str):
        return None
    installed = (find or claude_cli.find_installed)()
    if installed is None:
        return None
    try:
        if str(installed) == source and installed.stat().st_size == Path(binary).stat().st_size:
            return None
    except OSError:
        return None
    versions = _VERSION_IN_PATH.findall(str(installed))
    return versions[-1] if versions else ""


def _signed_in(root: Path, ref: str, provider: str) -> bool:
    if provider == "claude":
        from openswap.worker.claude_exec import credentials_in_file, profile_for, profile_identity

        profile = profile_for(root, ref)
        return profile is not None and profile_identity(profile) == ref and credentials_in_file(profile)
    from openswap.worker.codex_exec import home_identity, isolated_home

    return home_identity(isolated_home(root, ref)) == ref


def _chosen(root: Path, ref: str, provider: str) -> bool:
    """Whether the account has permission settings of its own (unreadable counts: they are never replaced)."""
    from openswap.worker import permissions

    try:
        if provider == "claude":
            from openswap.worker.claude_exec import profile_for

            profile = profile_for(root, ref)
            return profile is not None and permissions.read_claude_permissions(profile).configured
        from openswap.worker.codex_exec import isolated_home

        return permissions.read_codex_permissions(isolated_home(root, ref)).recorded
    except permissions.PermissionSettingsError:
        return True


def _cli_problem(root: Path, provider: str, *, verify: bool) -> str | None:
    """Why the provider's CLI can't run tasks. Without ``verify`` it only looks for the pin."""
    module = claude_cli if provider == "claude" else codex_cli
    if verify:
        try:
            module.verify(root)
        except (claude_cli.ClaudeCliError, codex_cli.CodexCliError) as error:
            return error.code
        return None
    if provider == "claude":
        binary = claude_cli.pin_record(root).get("binary")
        return None if isinstance(binary, str) and os.path.isfile(binary) else "not_pinned"
    return None if codex_cli.binary_path(root).is_file() else "not_installed"


def read(backup_root: Path, *, verify: bool = False) -> LiveSetup:
    """What tasks need here. ``verify`` also hashes and runs each CLI (the setup step; Settings only looks)."""
    from openswap.worker.cli import worker_account_choices
    from openswap.worker.live import LIVE, execution_mode, live_status

    root = Path(backup_root)
    if not codex_cli.platform_supported():
        return LiveSetup(supported=False)
    choices = worker_account_choices(root)
    refs = [ref for ref in (choices.pinned_ref, *(entry.identity for entry in choices.allowlist)) if ref]
    slots = [slot for slot in map(choices.slot_for, dict.fromkeys(refs)) if slot is not None]
    providers = dict.fromkeys(slot.provider for slot in slots)
    problems = {provider: _cli_problem(root, provider, verify=verify) for provider in providers}
    checked: dict[str, set] = {}
    for provider in providers:
        status = live_status(root, provider)
        pinned = claude_cli.pinned_sha256(root) if provider == "claude" else status["binary_sha256"]
        live = (execution_mode(root, provider) == LIVE and problems[provider] is None
                and status["binary_sha256"] == pinned)
        checked[provider] = set(status["checked_accounts"]) if live else set()
    accounts = tuple(TaskAccount(
        ref=slot.account_ref, provider=slot.provider, number=slot.number, name=slot.email or slot.alias or "",
        signed_in=_signed_in(root, slot.account_ref, slot.provider), checked=slot.account_ref in checked[slot.provider],
        chosen=_chosen(root, slot.account_ref, slot.provider),
    ) for slot in slots)
    version = claude_cli.pinned_version(root) if "claude" in providers else None
    return LiveSetup(
        supported=True, accounts=accounts,
        claude_version=version.split(" ", 1)[0] if version and problems["claude"] is None else None,
        claude_problem=problems.get("claude"),
        claude_update=installed_update(root) if "claude" in providers and problems["claude"] is None else None,
        codex_problem=problems.get("codex"),
    )


def settings_view(backup_root: Path) -> dict:
    """What Settings › Remote shows, as plain data; first finishes a check that was cut off."""
    root = Path(backup_root)
    recover(root)
    state = read(root)
    return {"supported": state.supported, "accounts": len(state.accounts), "ready": state.ready,
            "claude_version": state.claude_version, "claude_update": state.claude_update,
            "checking": running(root)}


# -- the state file ----------------------------------------------------------------------


def state_path(backup_root: Path) -> Path:
    return Path(backup_root) / "worker" / "live-setup.json"


def read_state(backup_root: Path) -> dict:
    try:
        raw = json.loads(state_path(backup_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_state(backup_root: Path, state: dict) -> None:
    from openswap.worker.containment import ensure_private_dir, write_private

    path = state_path(backup_root)
    ensure_private_dir(path.parent)
    write_private(path, (json.dumps(state, sort_keys=True) + "\n").encode("utf-8"))


def _lock(backup_root: Path):
    """Held for a whole check: one runs at a time, and a free lock means none does."""
    from openswap.locking import FileLock

    return FileLock(Path(backup_root) / "worker" / "live-setup.lock", timeout=0)


def running(backup_root: Path) -> bool:
    """Whether a check started by the app is running now (this app's, or one it left behind)."""
    if read_state(backup_root).get("state") != "running":
        return False
    lock = _lock(backup_root)
    try:
        free = lock.acquire()
    except OSError:
        return False
    if free:
        lock.release()
    return not free


def _clean_up(root: Path, state: dict) -> bool:
    """Put back the pin and the pause a check changed; whether the worker takes tasks again."""
    from openswap.worker.cli import request_pause

    if isinstance(state.get("previous_pin"), str):
        claude_cli.restore_pin(root, state["previous_pin"])
    if state.get("paused") is not True:
        return True
    for _attempt in range(3):
        try:
            if request_pause(root, False).get("accepted") is True:
                return True
        except (ClaudeSwitchError, OSError, RuntimeError, ValueError):
            pass
        time.sleep(1)
    return not load_worker_settings(root).paused


def recover(backup_root: Path) -> bool:
    """Finish a check whose process was killed: put its pin and pause back. True when there was one."""
    root = Path(backup_root)
    if read_state(root).get("state") != "running":
        return False
    lock = _lock(root)
    if not lock.acquire():
        return False
    try:
        state = read_state(root)
        if state.get("state") != "running":
            return False
        resumed = _clean_up(root, state)
        _write_state(root, {"state": "done", "outcome": STOPPED, "code": "interrupted", "resumed": resumed})
        return True
    finally:
        lock.release()


# -- the check's own process ---------------------------------------------------------------


class _Stopped(KeyboardInterrupt):
    """The owner stopped the check (SIGINT or SIGTERM): the check stops its job, then this ends the run."""


def _stop(_signum, _frame):
    raise _Stopped()


def _make_check(root: Path, account, out):
    from openswap.worker.live_check import LiveCheck
    from openswap.worker.live_check_claude import ClaudeLiveCheck

    kind = ClaudeLiveCheck if account.provider == "claude" else LiveCheck
    return kind(root, selector=account.ref, out=out)


def check_accounts(backup_root: Path, refs, *, repin: bool = False, make_check=_make_check) -> dict:
    """Pause the worker, check each account, turn live tasks on, resume; returns the final state.

    An account that passes is turned on at once, so a later failure keeps it.
    With ``repin`` nothing changes for tasks until every account passed on the
    new Claude Code: only then are they all turned on, and otherwise the
    earlier pin returns.
    """
    from openswap.worker.accounts import AccountPinError, resolve_account_selector
    from openswap.worker.cli import request_pause
    from openswap.worker.containment import ensure_private_dir
    from openswap.worker.leases import AccountLeaseError
    from openswap.worker.live import LiveModeError, enable_live
    from openswap.worker.live_check import GATE_NAMES, SESSION_GATE, CheckRefused, write_evidence

    root = Path(backup_root)
    ensure_private_dir(root / "worker")  # before the lock, which would create it readable by others
    lock = _lock(root)
    # The app looks at the lock for a moment to see whether a check runs, so wait that out.
    if not lock.acquire(timeout=5):
        return {"state": "done", "outcome": REFUSED, "code": "check_running", "resumed": True}
    state = {"state": "running", "pid": os.getpid(), "paused": False}
    result = {"outcome": REFUSED, "code": "check_failed_unexpectedly"}
    try:
        _write_state(root, state)
        try:
            accounts = [resolve_account_selector(root, ref) for ref in refs]
            policy = load_worker_settings(root)
            if policy.enabled is True and not policy.paused:
                # Recorded first: a process killed in between still gets its pause undone.
                state["paused"] = True
                _write_state(root, state)
                paused = request_pause(root, True)
                if paused.get("accepted") is not True:
                    raise CheckRefused("pause_refused", "")
            if repin:
                state["previous_pin"] = claude_cli.pin_text(root)
                _write_state(root, state)
                claude_cli.pin(root)
            passed, sessions = [], None
            for index, account in enumerate(accounts):
                check = make_check(root, account, lambda _line: None)

                def progress(step, total, label, index=index):
                    state.update(account=index + 1, accounts=len(accounts), step=step, steps=total, label=label)
                    _write_state(root, state)

                check.progress = progress
                evidence = check.run()
                path = write_evidence(root, evidence)
                if evidence.get("passed") is not True:
                    failed = [GATE_NAMES.get(name, name) for name, gate in evidence["gates"].items()
                              if gate.get("passed") is not True]
                    result = {"outcome": FAILED, "failed": failed, "account_number": index + 1}
                    break
                if account.provider == "claude":
                    sessions = (evidence.get(SESSION_GATE) or {}).get("passed") is True and sessions is not False
                passed.append((path, account.provider))
                if not repin:
                    _turn_on(root, passed.pop(), enable_live)
            else:
                for item in passed:
                    _turn_on(root, item, enable_live)
                state.pop("previous_pin", None)
                result = {"outcome": ON, "sessions": sessions}
        except _Stopped:
            result = {"outcome": STOPPED, "code": "stopped"}
        except (CheckRefused, claude_cli.ClaudeCliError, codex_cli.CodexCliError, AccountPinError,
                LiveModeError) as error:
            result = {"outcome": REFUSED, "code": error.code}
        except AccountLeaseError:
            result = {"outcome": REFUSED, "code": "lease_held"}
        except Exception as error:
            result = {"outcome": REFUSED, "code": "check_failed_unexpectedly", "error": type(error).__name__}
        return result
    finally:
        # A second stop must not cut the clean-up short.
        _ignore_stops()
        final = {"state": "done", **result, "resumed": _clean_up(root, state)}
        try:
            _write_state(root, final)
        finally:
            lock.release()


def _turn_on(root: Path, item, enable_live) -> None:
    path, provider = item
    module = claude_cli if provider == "claude" else codex_cli
    enable_live(root, path, module.verify(root), provider)


def _ignore_stops() -> None:
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, signal.SIG_IGN)
    except ValueError:
        pass  # not the main thread (tests): nothing was installed either


def main(arguments: list[str], backup_root: Path) -> int:
    """``openswap worker live-setup --account <ref>…``: the app's own command, not listed in the help."""
    parser = argparse.ArgumentParser(prog=f"openswap worker {COMMAND}")
    parser.add_argument("--account", action="append", required=True)
    parser.add_argument("--repin", action="store_true")
    args = parser.parse_args(arguments)
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, _stop)
    return 0 if check_accounts(backup_root, args.account, repin=args.repin)["outcome"] == ON else 1


# -- the app's side ------------------------------------------------------------------------


def log_path(home: Path | None = None) -> Path:
    return (home if home is not None else Path.home()) / "Library" / "Logs" / "com.opensoft.openswap.live-setup.log"


class CheckRun:
    """The check in its own process, followed from the app through the state file.

    Without :meth:`start` it follows the check that already runs (one the app
    left running when it quit).
    """

    def __init__(self, backup_root: Path, refs=(), *, repin: bool = False, popen=subprocess.Popen,
                 log: Path | None = None):
        self.root = Path(backup_root)
        self._refs, self._repin, self._popen = tuple(refs), repin, popen
        self._log = log if log is not None else log_path()
        self._process = None

    def command(self) -> list[str]:
        from openswap.launch_agent import resolve_program

        accounts = [part for ref in self._refs for part in ("--account", ref)]
        return [*resolve_program(), "worker", COMMAND, *accounts, *(["--repin"] if self._repin else [])]

    def start(self) -> None:
        """Start it detached (its own session), so it outlives the app. Raises OSError when it can't start."""
        from openswap.bundle import detached_env

        self._log.parent.mkdir(parents=True, exist_ok=True)
        # The last check's end must not read as this one's.
        state_path(self.root).unlink(missing_ok=True)
        with open(self._log, "w", encoding="utf-8") as out:
            self._process = self._popen(self.command(), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                        cwd=str(Path.home()), env=detached_env(), start_new_session=True)

    def poll(self) -> dict:
        """The state now; a process that ended without one reads as refused."""
        ended = self._process.poll() is not None if self._process is not None else not running(self.root)
        state = read_state(self.root)
        if ended and state.get("state") != "done":
            recover(self.root)
            state = read_state(self.root)
            if state.get("state") != "done":
                return {"state": "done", "outcome": REFUSED, "code": "check_failed_unexpectedly", "resumed": True}
        return state

    def stop(self) -> None:
        """Ask it to stop; it ends its task, puts the pause and the pin back, and says so."""
        if self._process is not None:
            if self._process.poll() is None:
                self._process.send_signal(signal.SIGINT)
        elif running(self.root):
            # Running means its process holds the lock, so the pid is still its own.
            pid = read_state(self.root).get("pid")
            if isinstance(pid, int) and pid > 1:
                try:
                    os.kill(pid, signal.SIGINT)
                except OSError:
                    pass
