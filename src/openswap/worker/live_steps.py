"""The setup window's "Live tasks" step: from a picked account to tasks that can run.

It works on the accounts already in OpenSwap and does only what is missing:
approve the installed Claude Code (or download the tested Codex), sign the
account in for tasks when it isn't yet, choose what tasks may do when nothing
was chosen, then run the live check after the owner says so. Everything here
runs on the setup thread; the pages are plain data for ``menubar_wizard``. No
AppKit, and no line names a terminal command.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

from openswap import printer
from openswap.settings import load_worker_settings
from openswap.worker import claude_cli, codex_cli, live_cli, live_setup
from openswap.worker.accounts import AccountPinError
from openswap.worker.guided_setup import SetupClosed
from openswap.worker.leases import AccountLeaseError
from openswap.worker.live_setup import FAILED, ON, STOPPED, CheckRun, LiveSetup
from openswap.worker.setup_window import ACTION_HIDE, ACTION_NO, ACTION_STOP, ACTION_YES

NAMES = {"claude": "Claude Code", "codex": "Codex"}
POLL_SECONDS = 0.5
SIGN_IN_TIMEOUT_SECONDS = 600.0

INTRO = ("Before tasks can run, OpenSwap checks on this Mac that they stay in your folders and stop when you "
         "stop them. It uses the accounts you already added.")
OWN_SIGN_IN = "Tasks keep a sign-in of their own, so your usual {name} login isn't touched."
CHECK_COST = ("The check runs a few short tasks. It takes about 5 to 15 minutes{each} and uses some of the "
              "account's quota. New tasks wait until it's done.")
RUNS_ON = "You can close this window. The check keeps running, and a notification tells you the result."
UNSUPPORTED = "Tasks need a Mac with Apple silicon."
MODE_QUESTION = ("A task can't stop to ask you, so it skips anything that would need your OK. "
                 "What may Claude Code do in tasks without asking?")
CODEX_QUESTION = ("A task can't stop to ask you, so it skips anything that would need your OK. "
                  "Which Codex settings should tasks use?")
MODE_WORDS = {
    "default": "asks before edits and most commands",
    "acceptEdits": "edits files without asking",
    "plan": "plans only, changes nothing",
    "auto": "decides what's safe on its own",
    "dontAsk": "does only what your rules allow",
    "bypassPermissions": "never asks before anything",
}
RULES_SHOWN = 3

# What the check calls its steps, in the window's words.
STEP_WORDS = {
    "tool surface": "looking at the tools tasks get",
    "sandbox (sandbox-exec)": "testing the folder limits",
    "sandbox (codex sandbox)": "testing the folder limits",
    "research job": "running a short task",
    "sandbox (claude -p)": "testing the limits from inside a task",
    "sandbox (codex exec)": "testing the limits from inside a task",
    "permissions": "testing what tasks may do",
    "sign-in isolation": "checking that sign-ins stay separate",
    "stop": "stopping a task",
    "kill and recovery": "recovering from a crash",
    "work folder (worktree)": "working in a copy of a folder",
    "session round trip": "starting and answering a session",
}

SHARED = ("Scheduled kickoff linked your own Claude Code settings into this account, which tasks refuse. OpenSwap "
          "removes the links first. Your settings stay as they are.")
FAILED_TITLE = "The check didn't pass"
STILL_PAUSED = "New tasks are still paused: turn off Pause new tasks in Settings → Remote."
_AGAIN = "Try again from Live tasks in Settings → Remote."
# Refusals in words; the terminal's messages name commands.
PROBLEMS = {
    "unsupported_platform": UNSUPPORTED,
    "not_installed": "Claude Code isn't installed on this Mac. Install it, then try again.",
    "version_unsupported": "This Claude Code is too old for tasks. Update it, then try again.",
    "version_unrecognized": "This Claude Code didn't report a version. Reinstall it, then try again.",
    "binary_permissions": "Other users of this Mac can change this Claude Code, so tasks can't use it.",
    "binary_in_claude_config": ("This Claude Code is inside ~/.claude, which tasks can't read. Install it with "
                                "Homebrew or Claude's own installer, then try again."),
    "download_failed": "Couldn't download Codex. Check the connection, then try again.",
    "archive_hash_mismatch": "The Codex download didn't match its published checksum, so nothing was installed.",
    "login_failed": "The sign-in didn't finish.",
    "login_not_completed": "The sign-in didn't finish.",
    "login_account_mismatch": "That was a different account, so it was signed out again. Sign in as the one named.",
    "login_account_mismatch_still_signed_in": ("That was a different account, and it couldn't be signed out. "
                                               "Try again and sign in as the one named."),
    "claude_sign_in_not_in_profile": "Claude Code signed in, but not where tasks can use it. Try again.",
    "claude_profile_unsafe": "That account's folder is a link, which tasks refuse. Remove the link, then try again.",
    "claude_profile_not_ready": ("A managed Claude Code policy on this Mac would apply to tasks, so they can't run "
                                 "on this account."),
    "claude_settings_invalid": ("That account's settings.json has permission settings Claude Code rejects. Fix or "
                                "remove it, then try again."),
    "profile_settings_invalid": ("That account's settings.json has permission settings Claude Code rejects. Fix or "
                                 "remove it, then try again."),
    "claude_default_settings_missing": "Your Claude Code settings have no permission rules to copy.",
    "managed_codex_config": "A managed Codex configuration on this Mac could move sign-ins. Remove it first.",
    "job_active": "A task is running. Try again when it's done.",
    "lease_held": ("A task or a sign-in is using this account. Try again when it's done. If nothing is running, "
                   "restart this Mac, then try again."),
    "worker_running": "The worker didn't pause. Try again.",
    "worker_busy": "Another worker change is in progress. Try again in a moment.",
    "pause_refused": "Couldn't pause new tasks, so the check didn't start. Try again.",
    "check_running": "A check is already running.",
    "account_not_signed_in": "The account isn't signed in for tasks. Try again to sign in.",
    "profile_not_ready": "The account isn't signed in for tasks. Try again to sign in.",
    "leftover_not_stopped": "A task from an earlier check may still be running. Restart this Mac, then try again.",
}


def problem_words(code: str) -> str:
    return PROBLEMS.get(code) or PROBLEMS.get(code.removeprefix("cli_")) or f"Something went wrong ({code})."


# -- pages ---------------------------------------------------------------------------------


def _names(state: LiveSetup) -> str:
    providers = state.providers
    return NAMES[providers[0]] if len(providers) == 1 else "Claude Code and Codex"


def _tool_row(state: LiveSetup, provider: str, *, update: bool) -> tuple:
    if provider == "codex":
        return ("Codex", "ready", True) if state.codex_problem is None else ("Codex", "OpenSwap downloads it", None)
    if state.claude_problem == "not_installed":
        return "Claude Code", "not installed", False
    if state.claude_problem is not None:
        return "Claude Code", "uses the one on this Mac", None
    if update:
        return "Claude Code", f"{state.claude_version} → {state.claude_update or 'new version'}", None
    return "Claude Code", state.claude_version or "ready", True


def _unchosen(todo) -> list:
    """Claude accounts signed in for tasks that never got a choice of what tasks may do."""
    return [account for account in todo if account.provider == "claude" and account.signed_in and not account.chosen]


def offer_page(state: LiveSetup, todo, *, again: bool, asked: bool = False) -> dict:
    """What is ready, what is left, and the button that goes on; the last one says what the check costs."""
    update = again and state.claude_update is not None
    providers = tuple(dict.fromkeys(account.provider for account in todo))
    installed = all(state.problem(provider) is None for provider in providers)
    choose = not (again or asked) and bool(_unchosen(todo))
    ready = installed and not choose and all(account.signed_in and not account.shared for account in todo)
    items = [_tool_row(state, provider, update=update) for provider in providers]
    items += [(account.name or f"{NAMES[account.provider]} account {account.number}",
               "signed in" if account.signed_in else "signs in once, in your browser",
               True if account.signed_in else None) for account in todo]
    if choose:
        items.append(("What tasks may do", "you choose next", None))
    items.append(("Safety check", "ready to run" if ready else "runs last", None))
    lines = []
    if update:
        lines.append(f"Tasks keep using {state.claude_version or 'the earlier version'} until the new version passes.")
    if not ready:
        lines += [OWN_SIGN_IN.format(name=NAMES[provider]) for provider in providers
                  if any(account.provider == provider and not account.signed_in for account in todo)]
        if any(account.shared for account in todo):
            lines.append(SHARED)
    lines.append(CHECK_COST.format(each=" for each account" if len(todo) > 1 else ""))
    return {
        "title": "Check Claude Code again" if update else f"Get {_names(state)} ready",
        "body": INTRO,
        "rows": [{"kind": "summary", "items": items}, *({"kind": "note", "text": line, "tone": "muted"}
                                                         for line in lines)],
        "primary": {"title": "Run Check" if ready else "Continue", "action": ACTION_YES, "enabled": True},
        "skip": {"title": "Not Now", "action": ACTION_NO},
    }


def progress_page(state: LiveSetup, check: dict) -> dict:
    step, steps = check.get("step"), check.get("steps")
    account, accounts = check.get("account"), check.get("accounts")
    if all(isinstance(value, int) and value > 0 for value in (step, steps, account, accounts)):
        label = f"Step {step} of {steps}: {STEP_WORDS.get(check.get('label'), 'checking')}"
        if accounts > 1:
            label = f"Account {account} of {accounts}. {label}"
        value, total = (account - 1) * steps + step - 1, accounts * steps
    else:
        label, value, total = "Starting…", 0, 1
    return {
        "title": f"Checking {_names(state)}",
        "body": RUNS_ON,
        "rows": [{"kind": "progress", "label": label, "value": value, "total": total}],
        "primary": {"title": "Close", "action": ACTION_HIDE, "enabled": True},
        "leading": {"title": "Stop Check", "action": ACTION_STOP},
    }


def _sign_in_page(account) -> dict:
    return {
        "title": "Finish in your browser",
        "body": f"Sign in as {account.name}. This window goes on by itself when you're done.",
        "rows": [{"kind": "note", "text": OWN_SIGN_IN.format(name=NAMES[account.provider]), "tone": "muted"}],
        "primary": None,
        "leading": {"title": "Cancel", "action": ACTION_STOP},
    }


DOWNLOAD_PAGE = {
    "title": "Downloading Codex",
    "body": "OpenSwap uses a Codex version it has tested, and checks the download before using it.",
    "rows": [], "primary": None, "leading": None,
}


def failed_page(outcome: dict, state: LiveSetup, *, was_ready: bool) -> dict:
    """What didn't pass, on which account, and a way to try again."""
    name = next((account.name for account in state.accounts if account.ref == outcome.get("account_ref")),
                "this account")
    tasks = "Tasks keep running as before." if was_ready else "Live tasks stay off."
    refusal = outcome.get("not_started")
    if refusal:
        body = (f"{name} isn't signed in for tasks. {tasks}" if refusal == "provider_auth_unavailable"
                else f"No test task could start on {name}. {tasks}")
        row = {"kind": "note", "text": f"Error: {refusal}", "tone": "muted"}
    else:
        body = f"{name} didn't pass every test. {tasks}"
        row = {"kind": "summary", "items": [(f"{text[:1].upper()}{text[1:]}", "didn't pass", False)
                                            for text in map(str, outcome.get("failed") or ("unknown",))]}
    rows = [row]
    if outcome.get("resumed") is False:
        rows.append({"kind": "note", "text": STILL_PAUSED, "tone": "warning"})
    return {
        "title": FAILED_TITLE,
        "body": body,
        "rows": rows,
        "primary": {"title": "Try Again", "action": ACTION_YES, "enabled": True},
        "skip": {"title": "Not Now", "action": ACTION_NO},
        "leading": None,
    }


def result_words(outcome: dict, *, was_ready: bool) -> tuple[bool, str]:
    """Whether live tasks are on now, and the result in words."""
    kind = outcome.get("outcome")
    if kind == ON:
        text = "Live tasks are on. This Mac can run tasks now."
        if outcome.get("sessions") is False:
            text += " Starting sessions from Slack didn't pass, so that stays off."
    elif kind == FAILED:
        text = f"{FAILED_TITLE}."
    elif kind == STOPPED:
        text = "The check was stopped."
    else:
        text = problem_words(str(outcome.get("code")))
    if kind != ON:
        text += " Tasks keep running as before." if was_ready else f" Live tasks stay off. {_AGAIN}"
    if outcome.get("resumed") is False:
        text += f" {STILL_PAUSED}"
    return kind == ON, text


# -- choosing what tasks may do ------------------------------------------------------------


def _rules_words(copied: dict) -> str:
    words = [MODE_WORDS[copied.get("defaultMode") or "default"]]
    for key, verb in (("allow", "allows"), ("deny", "blocks"), ("ask", "asks about")):
        rules = copied.get(key) or []
        if rules:
            more = f" and {len(rules) - RULES_SHOWN} more" if len(rules) > RULES_SHOWN else ""
            words.append(f"{verb} {', '.join(rules[:RULES_SHOWN])}{more}")
    text = "; ".join(words)
    return f"{text[0].upper()}{text[1:]}."


def _choose_claude(ui, home: Path | None) -> dict | None:
    """The owner's choice as ``claude_prepare`` arguments; None when skipped (Claude Code's default)."""
    from openswap.worker.permissions import default_claude_permissions

    options = [
        ("Only what never needs my OK", "Reads and answers. It can't edit files."),
        ("Edit files in the task's folder", "Most commands still need an OK, so it skips them."),
        ("Let Claude decide", "Claude Code's auto mode runs what it judges safe and skips the rest."),
    ]
    answers = [{"mode": "default"}, {"mode": "acceptEdits"}, {"mode": "auto"}]
    copied = default_claude_permissions(home)
    if copied is not None:
        options.append(("Same as my Claude Code", _rules_words(copied)))
        answers.append({"copy_settings": True})
    picked = ui.pick(MODE_QUESTION, options, default=0)
    return None if picked is None else answers[picked]


def _choose_codex(ui):
    """The owner's own Codex settings to record with the sign-in, or None for Codex's defaults."""
    from openswap.worker.permissions import CodexPermissions, default_codex_permissions

    default = default_codex_permissions()
    if default is None:
        return None
    words = CodexPermissions().describe().removesuffix(" (Codex defaults)")
    picked = ui.pick(CODEX_QUESTION, [("Codex's defaults", f"{words[0].upper()}{words[1:]}."),
                                      ("Same as my Codex", f"{default.describe()[0].upper()}{default.describe()[1:]}.")],
                     default=0)
    return default if picked == 1 else None


# -- signing in ----------------------------------------------------------------------------


class SignInRunner:
    """``subprocess.run`` for a provider's own sign-in, with no terminal and a way to cancel it."""

    def __init__(self, *, popen=subprocess.Popen, run=subprocess.run, timeout: float = SIGN_IN_TIMEOUT_SECONDS):
        self._popen, self._run, self._timeout = popen, run, timeout
        self._lock = threading.Lock()
        self._process = None
        self.canceled = False
        self.note = lambda _pid: None  # told the sign-in's process (``live_setup.sign_in_record``)

    def __call__(self, argv, **kwargs):
        if kwargs.get("capture_output"):  # signing the wrong account out again: short, and never canceled
            return self._run(argv, **kwargs)
        kwargs.pop("check", None)
        with self._lock:
            if self.canceled:
                return subprocess.CompletedProcess(argv, 1)
            # Its own session: canceling ends the browser helper with it.
            process = self._process = self._popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                  stderr=subprocess.DEVNULL, start_new_session=True, **kwargs)
        self.note(process.pid)
        try:
            returncode = process.wait(timeout=self._timeout)
        except subprocess.TimeoutExpired:
            self._end(process)
            returncode = 1
        return subprocess.CompletedProcess(argv, 1 if self.canceled else returncode)

    def cancel(self) -> None:
        with self._lock:
            self.canceled = True
            process = self._process
        if process is not None:
            self._end(process)

    @staticmethod
    def _end(process) -> None:
        from openswap.claude_login import _terminate

        _terminate(process)


def _sign_in(root: Path, ui, account, choice, runner: SignInRunner) -> None:
    def prepare():
        with live_setup.sign_in_record(root, account.provider) as runner.note:
            if account.provider == "claude":
                live_cli.claude_prepare(root, account.ref, run=runner, **(choice or {}))
            elif not account.signed_in:
                live_cli.login(root, account.ref, run=runner, settings=choice)

    if account.signed_in:
        prepare()  # its settings, or kickoff's links, only: no browser
        return
    with ui.working(_sign_in_page(account), on_stop=runner.cancel):
        prepare()


# -- the step ------------------------------------------------------------------------------


def run(root: Path, ui, *, again: bool = False, paused: bool = False, start=CheckRun, runner=SignInRunner,
        home: Path | None = None) -> None:
    """Turn live tasks on for every account tasks may use. Silent when they already are.

    ``again`` (Settings' Check Again…): run the check on accounts that passed
    too, on the Claude Code installed now when it changed. ``paused``: a check
    before this left new tasks paused (see ``_follow``).
    """
    root = Path(root)
    if live_setup.running(root):
        failed = _follow(root, ui, start(root), live_setup.read(root), paused=paused)
        if failed is None:
            return
        paused = failed.get("resumed") is False
        again = True  # asked for, also when every account passed an earlier check
    live_setup.recover(root)
    live_setup.free_checked_accounts(root)
    state = live_setup.read(root, verify=True)
    if not state.supported or not state.accounts:
        return  # the summary says which
    again = again and state.ready
    if state.ready and not again:
        return
    asked = False
    while True:
        todo = state.to_check(again=again)
        page = offer_page(state, todo, again=again, asked=asked)
        ready = page["primary"]["title"] == "Run Check"
        if not ui.offer(page):
            return
        if ready:
            break
        if asked:
            # Went through every step and something is still missing: don't go around forever.
            ui.say(f"{printer.MARK_BAD} Something is still missing. {_AGAIN}")
            return
        asked = True
        if not _prepare(root, ui, state, todo, runner, home):
            return
        state = live_setup.read(root, verify=True)
    while True:
        check = start(root, [account.ref for account in todo], repin=again and state.claude_update is not None)
        try:
            check.start()
        except OSError:
            ui.say(f"{printer.MARK_BAD} The check couldn't start. {_AGAIN}")
            return
        failed = _follow(root, ui, check, state, paused=paused)
        if failed is None:
            return
        paused = failed.get("resumed") is False
        # An account that passed before the one that didn't is done.
        state = live_setup.read(root, verify=True)
        todo = state.to_check(again=again)
        if not todo:
            return
        if not all(account.signed_in and not account.shared for account in todo):
            run(root, ui, again=again, paused=paused, start=start, runner=runner, home=home)
            return


def _prepare(root: Path, ui, state: LiveSetup, todo, runner, home) -> bool:
    """Approve or install each CLI, ask what tasks may do, sign in who isn't yet. False once a problem was said."""
    try:
        for provider in dict.fromkeys(account.provider for account in todo):
            if state.problem(provider) is None:
                continue
            if provider == "claude":
                claude_cli.pin(root)
            else:
                with ui.working(DOWNLOAD_PAGE, on_stop=None):
                    codex_cli.install(root)
    except (claude_cli.ClaudeCliError, codex_cli.CodexCliError) as error:
        ui.say(f"{printer.MARK_BAD} {problem_words(error.code)}")
        return False
    unchosen = _unchosen(todo)
    choices: dict = {}
    for account in todo:
        if account.signed_in and account not in unchosen and not account.shared:
            continue
        provider = account.provider
        if not account.chosen and provider not in choices:
            # One answer for every account of a provider that has none yet.
            choices[provider] = _choose_claude(ui, home) if provider == "claude" else _choose_codex(ui)
        sign_in = runner()
        try:
            _sign_in(root, ui, account, None if account.chosen else choices[provider], sign_in)
        except (AccountPinError, claude_cli.ClaudeCliError, codex_cli.CodexCliError) as error:
            if not sign_in.canceled:
                ui.say(f"{printer.MARK_BAD} {problem_words(error.code)}")
            return False
        except AccountLeaseError:
            ui.say(f"{printer.MARK_BAD} {problem_words('lease_held')}")
            return False
    return True


def _follow(root: Path, ui, check, state: LiveSetup, *, paused: bool = False) -> dict | None:
    """Show the check until it ends; its outcome to try again after one that didn't pass, else None.

    A closed window ends with a notification instead of a page. ``paused``: the
    check before this one left new tasks paused, which this one takes for the
    owner's own pause and so doesn't report.
    """
    with ui.working(progress_page(state, {}), on_stop=check.stop, background=True) as update:
        outcome = check.poll()
        while outcome.get("state") != "done":
            update(progress_page(state, outcome))
            time.sleep(POLL_SECONDS)
            outcome = check.poll()
    if paused and load_worker_settings(root).paused:
        outcome = {**outcome, "resumed": False}
    was_ready = live_setup.read(root).ready
    on, text = result_words(outcome, was_ready=was_ready)
    if ui.hidden:
        ui.notice = ("Live tasks are on" if on else "The check for live tasks ended", text)
        raise SetupClosed()
    if outcome.get("outcome") == FAILED:
        return outcome if ui.offer(failed_page(outcome, state, was_ready=was_ready)) else None
    if not on or outcome.get("sessions") is False or outcome.get("resumed") is False:
        ui.say(text if on else f"{printer.MARK_BAD} {text}")
    return None
