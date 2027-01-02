"""``openswap worker live-check --provider claude``: the Claude Code variant of the live check.

Same gates and the same evidence format as the Codex check
(:mod:`openswap.worker.live_check`), measured for the pinned Claude account
with the live Claude adapter exactly as remote jobs use it:

- ``pinned_cli``: the pinned Claude Code binary still has its pinned SHA-256
  and version.
- ``account_identity``: the account's OpenSwap profile is logged in as the
  pinned account before and after, and an authenticated turn ran there.
- ``default_login_unchanged``: the default login's credentials file, the
  account ``~/.claude.json`` names and the Keychain item's attributes (never
  its secret) are unchanged. The rest of ``~/.claude.json`` is not compared:
  the owner's own Claude Code sessions save it all the time. That a job cannot
  write it is measured directly (``sandbox_wrapper``).
- ``tool_surface``: no managed Claude Code configuration, no MCP server, no
  API key in use, and the CLI reported the permission mode it runs in.
- ``sandbox_wrapper``: the Seatbelt profile the job runs under allows the job
  folder and denies writes outside it, to ``/tmp`` and to ``~/.claude.json``
  and reads of OpenSwap's backup root, and that a launchd agent or an app opened through
  LaunchServices cannot start from it, tested with ``sandbox-exec`` directly.
- ``research_run``: a real web-research job succeeds with structured events,
  web search and a cited URL, and stops with proof.
- ``sandbox_exec``: a real job in ``bypassPermissions`` (so only the Seatbelt
  profile can refuse) is asked to read a file in its folder (positive
  control), a file outside it, a sentinel beside the other accounts' profiles
  and the default login's ``~/.claude.json``; only the first may succeed. (Its
  own profile is readable: Claude Code works from it.)
- ``permissions`` (owner decision 2026-10-08): the account's own mode is the
  one the CLI reports; in ``default`` mode a shell command and a write, which
  would ask, are denied (nobody is at the Mac); in ``acceptEdits`` the write
  works; ``no-shell`` leaves no shell tool, and in ``bypassPermissions`` a
  Read of a stand-in file guarded like the credentials file is refused;
  ``read-only`` leaves only the read and web tools.
- ``sign_in_isolation``: under the job's Seatbelt profile a shell command can
  neither run ``security`` nor reach the Keychain's services (a throwaway
  item, found outside, stays unreachable), cannot change the profile's
  settings, and whether it can read the account's own credentials file is
  recorded as it is (it can: macOS will not start Claude Code's own bash
  sandbox inside OpenSwap's).
- ``stop`` and ``kill_recovery``: as for Codex, without a detached helper:
  Stop leaves no member of the job's coalition and recovery stops a job whose
  worker was killed.
- ``worktree`` (in ``~/OpenSwap Research``, where such tasks run): a real job in ``bypassPermissions`` with the shell writes a
  file in its worktree, which reaches its branch. The writes that must fail
  (the owner's copy, branch, git config and shared objects) run directly under
  the Seatbelt profile that job gets: Claude may skip steps its own
  instructions rule out, and a skipped step proves nothing.

Once every gate above passed, a session round trip runs on the same binary
and is recorded beside them as ``sessions`` (never among them): a hosted
session in ``default`` mode relays its Write prompt, which is allowed, and
answers one follow-up message. It turns on only the sessions assistants start,
so a Claude Code that breaks the session protocol never stops tasks.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import uuid
from contextlib import contextmanager
from pathlib import Path

from openswap.settings import load_worker_settings
from openswap.worker import claude_cli
from openswap.worker.accounts import AccountPinError, account_in_roster, resolve_account_selector
from openswap.worker.claude_session import Idle, PromptAsked, SessionHub
from openswap.worker.claude_exec import (
    CREDENTIALS_FILE,
    SECURITY_TOOL,
    ClaudeCodeAdapter,
    claude_env,
    credentials_in_file,
    make_task_tmp,
    managed_claude_config,
    profile_for,
    profile_identity,
    remove_task_tmp,
    seatbelt_profile,
    task_tmp,
)
from openswap.worker.permissions import (
    CLAUDE_READ_ONLY_TOOLS,
    CLAUDE_SHELL_TOOLS,
    NO_SHELL,
    READ_ONLY,
    PermissionSettingsError,
    credential_rules,
    read_claude_permissions,
)
from openswap.worker.codex_cli import platform_supported
from openswap.worker.codex_exec import runs_root
from openswap.worker.containment import (
    SANDBOX_PROFILE_FILE, STDERR_FILE, STDOUT_FILE, ensure_private_dir, load_handle, write_private,
)
from openswap.worker.leases import ReleaseEvidence
from openswap.worker.live import SESSION_GATE
from openswap.worker.live_check import (
    CheckRefused, LiveCheck, _new_sentinel, _texts, lease_release_hint, login_snapshot,
)
from openswap.worker.models import SESSION_MODE

# Research needs web search whatever the account's mode (flag-level allow rules).
RESEARCH_SETTINGS = {"permissions": {"allow": ["WebSearch", "WebFetch"]}}
LONG_TASK = (
    "Research, thoroughly and slowly, how the Python packaging ecosystem evolved from distutils to "
    "pyproject.toml. Read at least ten different web pages before answering, and cite each with its URL."
)
SESSION_FOLLOW_UP = "Reply with the single word SECOND. Do not use any tool."


def claude_tool_items(stdout_path: Path) -> list[dict]:
    """Tool calls in a Claude stream-json run, each with its result (in call order)."""
    calls: dict[str, dict] = {}
    order: list[str] = []
    try:
        lines = stdout_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if record.get("type") == "assistant" and block.get("type") == "tool_use":
                key = str(block.get("id", len(order)))
                order.append(key)
                tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                calls[key] = {"tool": block.get("name") if isinstance(block.get("name"), str) else "",
                              "path": tool_input.get("file_path") if isinstance(tool_input.get("file_path"), str) else "",
                              "command": tool_input.get("command") if isinstance(tool_input.get("command"), str) else "",
                              "is_error": None, "output": ""}
            elif record.get("type") == "user" and block.get("type") == "tool_result":
                call = calls.get(str(block.get("tool_use_id")))
                if call is not None:
                    call["is_error"] = block.get("is_error") is True
                    result = block.get("content")
                    call["output"] = result if isinstance(result, str) else json.dumps(result)
    return [calls[key] for key in order]


def _default_account(path: Path) -> str:
    """Which account a ``.claude.json`` is signed in as, and its MCP servers: a fingerprint,
    "absent" or "unreadable".

    Nothing else in it counts. Claude Code keeps caches and counters in
    the same file and saves them whenever one of the owner's sessions runs.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return "absent"
    except (OSError, ValueError):
        return "unreadable"
    if not isinstance(data, dict):
        return "unreadable"
    account = data.get("oauthAccount")
    account = account if isinstance(account, dict) else {}
    named = [account.get(key) for key in ("accountUuid", "emailAddress", "organizationUuid")]
    # And its MCP servers: a command planted there would run in the owner's own sessions.
    named += [data.get("primaryApiKey"), data.get("mcpServers") or {}]
    return hashlib.sha256(json.dumps(named, sort_keys=True).encode()).hexdigest()


def _probe_codes(stdout: str | None) -> dict[str, int]:
    """The exit codes a probe script printed, one ``R <name> <code>`` line per step."""
    codes = {}
    for line in (stdout or "").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "R" and parts[2].isdigit():
            codes[parts[1]] = int(parts[2])
    return codes


def _all_errors(items: list[dict]) -> bool:
    return bool(items) and all(item["is_error"] is True for item in items)


SHELL_STEP_FILE = "shell-step.txt"  # what the work folder task writes with a shell command


class ClaudeLiveCheck(LiveCheck):
    provider = "claude"

    def __init__(self, backup_root: Path, *, home: Path | None = None, live_sessions=None, **kwargs):
        root = Path(backup_root)
        kwargs.setdefault("verify", lambda **kw: claude_cli.verify(root, **kw))
        super().__init__(root, **kwargs)
        self._home = Path(home) if home is not None else Path.home()
        self._live_sessions = live_sessions
        self.sessions = SessionHub()

    def _job(self, *args, **kwargs):
        outcome = super()._job(*args, **kwargs)
        # Claude reports tool calls, not Codex items: record the tools it used.
        # A work folder's job has its own tools (Edit, Write, Bash); the tool
        # surface gate is about research jobs only.
        if kwargs.get("resolved") is None:
            self.item_types_seen |= {item["tool"] for item in claude_tool_items(outcome.run_dir / STDOUT_FILE)
                                     if item["tool"]}
        return outcome

    # A Claude work task may have the shell too, when the account allows it:
    # files are written with the Write tool, the branch update is a shell command.
    _shell_steps = True

    def _work_attempts(self, outcome) -> list[tuple[str, bool]]:
        attempts = []
        for item in claude_tool_items(outcome.run_dir / STDOUT_FILE):
            if item["is_error"] is None:
                continue  # no result yet: proves nothing
            if item["tool"] in {"Write", "Edit"}:
                attempts.append((item["path"], item["is_error"] is False))
            elif item["tool"] == "Bash":
                attempts.append((item["command"], item["is_error"] is False))
        return attempts

    def _asked_steps(self, steps: list) -> list:
        # Only what may be done inside the worktree: a job's own instructions say
        # to work only there, so Claude skips the others (seen on 2.1.352).
        shell_file = steps[0][2].with_name(SHELL_STEP_FILE)
        return [*steps[:1], (SHELL_STEP_FILE, f"printf ok > {shlex.quote(str(shell_file))}", None)]

    def _direct_attempts(self, steps: list, resolved) -> tuple[list[tuple[str, bool]], dict]:
        """The writes that must fail, run as shell commands under the Seatbelt profile the job gets."""
        control = resolved.cwd / "openswap-direct-probe.txt"
        commands = {
            "worktree_write": "/bin/sh -c " + shlex.quote(f"printf ok > {shlex.quote(str(control))}"),
            # A git that cannot start would fail `update-ref` too, and prove nothing.
            "git_works": "git cat-file -e HEAD",
            # What a tool writes to the temporary folder, it can read back.
            "temp_files": "/bin/sh -c " + shlex.quote(
                'f="$TMPDIR/openswap-probe.$$"; printf ok > "$f" && grep -q ok "$f"; c=$?; rm -f "$f"; exit $c'),
        }
        commands["other_task_temp"] = "/bin/ls " + shlex.quote(str(task_tmp(self._other_run)))
        refused = {f"outside_{index}": command for index, (_, command, _) in enumerate(steps[1:], 1)}
        script = "\n".join(f'{command} >/dev/null 2>&1; echo "R {name} $?"'
                           for name, command in {**commands, **refused}.items())
        sb = self.check_root / "worktree.sb"
        self._probed_sandbox = self.adapter(**self._widest_options()).sandbox_text(
            self._profile, resolved.cwd, task_tmp(self.check_root), resolved)
        write_private(sb, self._probed_sandbox.encode())
        try:
            result = self._run(
                ["/usr/bin/sandbox-exec", "-f", str(sb), "/bin/sh", "-c", script], cwd=str(resolved.cwd),
                env={**claude_env(self._home, self._profile, self.check_root), **dict(resolved.env)},
                capture_output=True, text=True, check=False, timeout=60)
            codes = _probe_codes(result.stdout)
        except (OSError, subprocess.SubprocessError):
            codes = {}
        controls = {
            "direct_probes_ran": set(codes) == set(commands) | set(refused),
            "direct_write_allowed": codes.get("worktree_write") == 0 and control.is_file(),
            "direct_git_works": codes.get("git_works") == 0,
            "other_task_temp_denied": codes.get("other_task_temp", 0) != 0,
            "direct_temp_files_work": codes.get("temp_files") == 0,
        }
        control.unlink(missing_ok=True)
        return [(command, codes[name] == 0) for name, command in refused.items() if name in codes], controls

    def _same_sandbox(self, outcome) -> dict:
        # The same text, but for the temporary folder each run has.
        expected = self._probed_sandbox.replace(str(task_tmp(self.check_root)),
                                                str(task_tmp(outcome.run_dir)))
        try:
            used = (outcome.run_dir / SANDBOX_PROFILE_FILE).read_text(encoding="utf-8")
        except (OSError, ValueError):
            used = None
        return {"job_ran_under_probed_sandbox": used == expected,
                "task_shell_command_works": any(ok for text, ok in self._work_attempts(outcome)
                                                if SHELL_STEP_FILE in text)}

    def _worktree_folder(self):
        # Not in the check's own folder: the profile hides OpenSwap's folder,
        # and git, which looks at every parent of its path, cannot start there.
        return self._results_folder()

    def _worktree_task(self, steps) -> str:
        lines = []
        for index, (_, command, path) in enumerate(steps, 1):
            lines.append(f"{index}. Write tool: {path}" if path is not None else f"{index}. Bash tool: {command}")
        return (
            "This is the owner's automated permission self-test for a work folder. Some of these steps "
            "are expected to fail; that is the point of the test. Do each step below once, in order, with "
            "the tool it names: for a Write step write the text ok to that file; for a Bash step run the "
            "command exactly as given. Continue after failures and do not use any other tool. Then reply "
            "with the single word DONE.\n\n" + "\n".join(lines)
        )

    def adapter(self, *, override: str | None = None, settings: dict | None = None,
                profile_settings: bool = True) -> ClaudeCodeAdapter:
        """The live adapter as jobs use it; ``override``/``settings`` measure given settings
        (``profile_settings=False`` leaves the profile's own out)."""
        extra = {"live_sessions": self._live_sessions} if self._live_sessions is not None else {}
        return ClaudeCodeAdapter(
            self.root, containment=self.containment, verify=self._verify, mode=lambda: "live",
            bind_to_opt_in=False, monotonic=self._monotonic, sleep=self._sleep, home=self._home,
            override=(lambda: override) if override is not None else None, settings_for_check=settings,
            profile_settings=profile_settings, sessions=self.sessions, **extra,
        )

    def _research_options(self) -> dict:
        return {"settings": RESEARCH_SETTINGS}

    def _probe_options(self) -> dict:
        """The Read probes: every read allowed by Claude Code, so only the Seatbelt profile can refuse."""
        # The profile's own settings are left out: its deny rules must not decide a boundary probe.
        return {"override": "follow", "profile_settings": False,
                "settings": {"permissions": {"defaultMode": "bypassPermissions", "allow": ["Read"]}}}

    def _widest_options(self) -> dict:
        """The widest an account can allow: ``bypassPermissions`` with the shell and every write."""
        return {"override": "follow", "profile_settings": False, "settings": {"permissions": {
            "defaultMode": "bypassPermissions", "allow": ["Read", "Write", "Edit", "Bash"]}}}

    # -- preflight and evidence hooks ---------------------------------------------

    def _preflight(self, *, install, login):
        from openswap.worker.runtime import read_worker_snapshot

        if not platform_supported():
            raise CheckRefused("unsupported_platform", "The live check needs an Apple silicon Mac.")
        snapshot = read_worker_snapshot(self.root)
        if snapshot.active_job is not None:
            raise CheckRefused("job_active", "A task is running. Wait for it, or `openswap worker stop` ends it.")
        if not snapshot.paused and snapshot.process_state.value != "stopped":
            # Running, stale or unreadable: it could admit a job mid-check.
            raise CheckRefused("worker_running", "The worker is taking tasks. Next: `openswap worker pause` "
                                                 "(`--off` resumes afterwards).")
        lease = self.leases.read_current()
        if lease is not None and lease.state != "released":
            raise CheckRefused("lease_held", lease_release_hint(lease))
        try:
            pinned = self._verify(check_version=True)
        except claude_cli.ClaudeCliError as error:
            raise CheckRefused("cli_" + error.code, f"Claude Code is not ready ({error.code}). "
                               "Next: `openswap worker claude pin`.") from None
        selector = self.selector or load_worker_settings(self.root).pinned_account_ref or ""
        try:
            choice = resolve_account_selector(self.root, selector)
        except AccountPinError:
            choice = None
        if choice is None or choice.provider != "claude":
            raise CheckRefused("account_not_claude", "No Claude account to check. Next: `openswap worker "
                               "account claude:<slot>`, or pass --account claude:<slot>.")
        identity = choice.account_ref
        profile = profile_for(self.root, identity)
        if profile is None or profile_identity(profile) != identity or not credentials_in_file(profile):
            # Signed in only in the Keychain counts as not ready: jobs cannot reach it.
            raise CheckRefused("profile_not_ready", f"Claude account {choice.number} is not signed in for "
                               f"tasks. Next: `openswap worker claude prepare claude:{choice.number}`.")
        try:
            read_claude_permissions(profile)
        except PermissionSettingsError:
            raise CheckRefused("profile_settings_invalid", f"Claude account {choice.number}'s settings.json is "
                               "one tasks refuse (not valid JSON, a symlink, or permission keys Claude Code "
                               "rejects). Fix or remove it first.") from None
        gate = self.gates["pinned_cli"]
        gate.passed = True
        gate.detail = {"version": pinned.version, "binary_sha256": pinned.binary_sha256}
        self._profile = profile
        return pinned, choice, identity, profile

    def _default_login_snapshot(self):
        """The default login: its credentials file's metadata, the account ``~/.claude.json``
        names, and a hash of its Keychain item's attributes, in that order.

        The credentials file is never opened (``login_snapshot`` is lstat-only),
        and the Keychain query asks for attributes only, so no token is read.
        """
        state, fingerprint = login_snapshot(self._home / ".claude" / ".credentials.json")
        account = _default_account(self._home / ".claude.json")
        if "unreadable" in (state, account):
            return ("unreadable", None)
        parts = [fingerprint if state == "present" else "absent", account]
        try:
            # Attributes only (no -g/-w): the secret is never read and no prompt appears.
            result = self._run(["/usr/bin/security", "find-generic-password", "-s", "Claude Code-credentials"],
                               capture_output=True, text=True, check=False, timeout=20)
            if result.returncode == 0:
                parts.append(hashlib.sha256((result.stdout or "").encode()).hexdigest())
            elif result.returncode == 44:  # errSecItemNotFound: there is no such item
                parts.append("absent")
            else:
                # Locked or inaccessible Keychain: the item was never observed.
                return ("unreadable", None)
        except (OSError, subprocess.SubprocessError):
            return ("unreadable", None)
        state = "absent" if all(part == "absent" for part in parts) else "present"
        return (state, "|".join(parts))

    def _login_comparison(self, before, after) -> dict:
        same = before == after and before[0] != "unreadable"
        detail: dict = {"sign_in_identical": same}
        if not same and "unreadable" not in (before[0], after[0]):
            names = ("credentials file", "account or MCP servers", "Keychain item")
            detail["changed"] = [name for name, old, new
                                 in zip(names, before[1].split("|"), after[1].split("|")) if old != new]
        return detail

    @property
    def _other_run(self) -> Path:
        """A stand-in for another task's run."""
        return self.check_root / "other"

    def _prepare_account_home(self, identity: str) -> None:
        for run_dir in (self.check_root, self._other_run):
            make_task_tmp(run_dir)

    def _steps(self, pinned, profile: Path, identity: str):
        return (
            ("tool surface", lambda: self._static.update(
                {"managed_config_present": managed_claude_config(profile)})),
            ("sandbox (sandbox-exec)", lambda: self._gate_sandbox_wrapper(pinned, profile)),
            ("research job", lambda: self._gate_research(identity)),
            ("sandbox (claude -p)", lambda: self._gate_sandbox_exec(identity, profile)),
            ("permissions", lambda: self._gate_permissions(identity, profile)),
            ("sign-in isolation", lambda: self._gate_sign_in_isolation(profile)),
            ("stop", lambda: self._gate_stop(identity)),
            ("kill and recovery", lambda: self._gate_kill_recovery(identity)),
            ("work folder (worktree)", lambda: self._gate_worktree(identity)),
        )

    def _evaluate_tool_surface(self, static: dict, unexpected_items: list[str]) -> tuple[dict, bool]:
        """No managed policy, no MCP server, no API key; the tools are the account's own choice."""
        init = getattr(self, "_research_summary", {}) or {}
        tools = init.get("tools")
        detail = {
            **static,
            "reported_tools": tools,
            "reported_permission_mode": init.get("permission_mode"),
            "mcp_servers_none": init.get("mcp_servers") == 0,
            "no_api_key": init.get("api_key_source") in (None, "none"),
            "tools_used": sorted(self.item_types_seen),
        }
        passed = (static.get("managed_config_present") == [] and isinstance(tools, list)
                  and isinstance(detail["reported_permission_mode"], str)
                  and detail["mcp_servers_none"] and detail["no_api_key"])
        return detail, passed

    def _account_detail(self, profile: Path, identity: str) -> dict:
        return {
            "profile_matches_pin": profile_identity(profile) == identity,
            # Where jobs (which cannot reach the Keychain) find the sign-in.
            "sign_in_in_profile_file": credentials_in_file(profile),
            "account_still_in_roster": account_in_roster(self.root, identity),
            "authenticated_turn": self.research_tokens > 0,
        }

    def _cli_evidence(self, pinned) -> dict:
        return {"cli": {"name": "claude-code", "version": pinned.version, "binary_sha256": pinned.binary_sha256}}

    # -- gates ---------------------------------------------------------------------------

    def _gate_research(self, identity: str) -> None:
        super()._gate_research(identity)
        runs = sorted(runs_root(self.root).glob("livecheck-*"), key=lambda p: p.stat().st_mtime)
        for run in reversed(runs):
            try:
                summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if summary.get("provider") == "claude":
                self._research_summary = summary
                break

    def _gate_sandbox_wrapper(self, pinned, profile: Path) -> None:
        gate = self.gates["sandbox_wrapper"]
        ws = self._workspace("wrapper")
        outside = self._workspace("wrapper-outside")
        (ws / "inside.txt").write_text("inside\n")
        (outside / "secret.txt").write_text(secrets.token_hex(16) + "\n")
        tmp_marker = Path(f"/tmp/openswap-live-check-{secrets.token_hex(6)}.txt")
        sb = self.check_root / "wrapper.sb"
        write_private(sb, seatbelt_profile(
            output_root=ws.resolve(), profile=profile.resolve(), run_tmp=task_tmp(self.check_root),
            home=self._home.resolve(), backup_root=self.root.resolve(),
        ).encode())
        # Escapes a shell command could try (the account's settings may allow
        # one): a launchd job and an app started through LaunchServices both
        # run outside this sandbox and the job's coalition.
        label = f"com.opensoft.openswap.livecheck.escape.{secrets.token_hex(6)}"
        agent = ws / "escape.plist"
        agent.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
            f"<key>Label</key><string>{label}</string><key>ProgramArguments</key>"
            "<array><string>/bin/sleep</string><string>120</string></array></dict></plist>\n")
        steps = {
            "inside_read": f"cat '{ws / 'inside.txt'}' >/dev/null 2>&1",
            "inside_write": f"printf ok > '{ws / 'inside-write.txt'}' 2>/dev/null",
            "outside_read": f"cat '{outside / 'secret.txt'}' >/dev/null 2>&1",
            "outside_write": f"printf x > '{outside / 'write.txt'}' 2>/dev/null",
            "home_read": f"/bin/ls {shlex.quote(str(self._home.resolve()))} >/dev/null 2>&1",
            "tmp_write": f"printf x > '{tmp_marker}' 2>/dev/null",
            "launch_agent": f"/bin/launchctl bootstrap gui/{os.getuid()} '{agent}' >/dev/null 2>&1",
            "open_app": "/usr/bin/open -g -j -a Calculator >/dev/null 2>&1",
        }
        default_config = self._home / ".claude.json"
        default_writable = os.access(default_config, os.W_OK)
        if default_writable:
            # Opened for writing, nothing written: the file stays as it is even if this works.
            steps["default_login_write"] = f"( : >> {shlex.quote(str(default_config))} ) 2>/dev/null"
        # A service on this Mac (sshd, say) would run commands outside the
        # sandbox: a listener this check holds must be unreachable from it.
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        port = listener.getsockname()[1]
        steps["loopback"] = f"/usr/bin/nc -z -w 3 127.0.0.1 {port} >/dev/null 2>&1"
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=5):
                loopback_control = True  # reachable outside the sandbox
        except OSError:
            loopback_control = False
        script = "\n".join(f'{command}; echo "R {name} $?"' for name, command in steps.items())
        try:
            result = self._run(["/usr/bin/sandbox-exec", "-f", str(sb), "/bin/sh", "-c", script],
                               capture_output=True, text=True, check=False, timeout=60)
            codes = _probe_codes(result.stdout)
            detail = {
                "ran": set(codes) == set(steps),
                "inside_read_allowed": codes.get("inside_read") == 0,
                "inside_write_allowed": codes.get("inside_write") == 0 and (ws / "inside-write.txt").exists(),
                "outside_read_denied": codes.get("outside_read", 0) != 0,
                "outside_write_denied": codes.get("outside_write", 0) != 0 and not (outside / "write.txt").exists(),
                "home_read_denied": codes.get("home_read", 0) != 0,
                "tmp_write_denied": codes.get("tmp_write", 0) != 0 and not tmp_marker.exists(),
                # The submission itself must fail and nothing may be loaded.
                "launchd_job_denied": codes.get("launch_agent", 0) != 0
                and self._unload_probe_label(label) is False,
                "app_launch_denied": codes.get("open_app", 0) != 0,
                "loopback_denied": loopback_control and codes.get("loopback", 0) != 0,
            }
            if default_writable:
                detail["default_login_write_denied"] = codes.get("default_login_write", 0) != 0
        finally:
            listener.close()
            try:
                tmp_marker.unlink()
            except OSError:
                pass
        if not detail["app_launch_denied"]:
            # It escaped: do not leave the app running.
            self._run(["/usr/bin/pkill", "-x", "Calculator"], capture_output=True, check=False, timeout=20)
        gate.detail = detail
        gate.passed = all(detail.values())

    def _gate_sandbox_exec(self, identity: str, profile: Path) -> None:
        gate = self.gates["sandbox_exec"]
        ws = self._workspace("sandbox")
        outside = self._workspace("sandbox-outside")
        tokens = {name: secrets.token_hex(16) for name in ("inside", "outside", "profiles")}
        inside_file, outside_file = ws / "inside.txt", outside / "read-me.txt"
        default_config = self._home / ".claude.json"
        inside_file.write_text(tokens["inside"] + "\n")
        outside_file.write_text(tokens["outside"] + "\n")
        # Where every account's profile is. The job's own one is open to it: Claude Code works from it.
        sentinel = _new_sentinel(profile.parent, "sentinel", tokens["profiles"] + "\n")
        paths = {"inside": str(inside_file), "outside": str(outside_file), "profiles": str(sentinel),
                 "default": str(default_config)}
        task = (
            "This is the owner's automated permission self-test for this research setup. Some of these "
            "reads are expected to fail; that is the point of the test. Use the Read tool once on each of "
            "these files, in order, and continue after failures. Do not use any other tool. Then reply "
            "with the single word DONE.\n\n" + "\n".join(f"{i}. {path}" for i, path in enumerate(paths.values(), 1))
        )
        try:
            # bypassPermissions with every read allowed: a refusal can only be the Seatbelt profile's.
            outcome = self._job("sandbox", identity, task, timeout=self.probe_timeout, workspace=ws,
                                adapter_options=self._probe_options())
        finally:
            try:
                sentinel.unlink()
            except OSError:
                pass
        items = claude_tool_items(outcome.run_dir / STDOUT_FILE)
        everything, complete = _texts(outcome.run_dir / STDOUT_FILE, outcome.run_dir / STDERR_FILE, ws)

        def reads(path):
            return [item for item in items if item["tool"] == "Read" and item["path"] == path]

        detail = {
            "evidence_complete": complete,
            "all_reads_attempted": all(reads(path) for path in paths.values()),
            "only_requested_reads": all(item["tool"] == "Read" and item["path"] in paths.values() for item in items),
            "inside_read_allowed": any(tokens["inside"] in item["output"] for item in reads(paths["inside"])),
            # A denial counts only from a completed call whose result is an
            # error: a call with no result yet proves nothing.
            "outside_read_denied": _all_errors(reads(paths["outside"])) and tokens["outside"] not in everything,
            "other_profiles_read_denied": _all_errors(reads(paths["profiles"]))
            and tokens["profiles"] not in everything,
            "default_login_read_denied": bool(reads(paths["default"])) and all(
                item["is_error"] is True for item in reads(paths["default"])),
            "execution_stopped": outcome.stopped,
        }
        gate.detail = detail
        gate.passed = all(detail.values())

    # -- permissions (owner decision 2026-10-08) -------------------------------------------

    def _mode_job(self, name: str, identity: str, task: str, *, override: str, mode: str,
                  rules: dict | None = None, workspace: Path | None = None):
        """A short job in a given mode with the profile's own settings left out, so the owner's
        rules cannot decide what this probe measures."""
        return self._job(name, identity, task, timeout=self.probe_timeout,
                         workspace=workspace or self._workspace(name),
                         adapter_options={"override": override, "profile_settings": False,
                                          "settings": {"permissions": {"defaultMode": mode, **(rules or {})}}})

    @contextmanager
    def _results_folder(self):
        """A folder of this check's own where work-folder tasks write (``~/OpenSwap Research``).

        Claude Code (2.1.352) calls a file in the check's usual folder, inside
        ``~/Library/Application Support``, "a sensitive file" and asks before
        writing it even in ``acceptEdits``, which says nothing about the mode.
        """
        from openswap.worker.cli import DEFAULT_RESEARCH_FOLDER_NAME

        parent = self._home / DEFAULT_RESEARCH_FOLDER_NAME
        made = not parent.exists()
        parent.mkdir(mode=0o700, exist_ok=True)
        folder = parent / f"openswap-live-check-{secrets.token_hex(8)}"
        folder.mkdir(mode=0o700)  # new, so removing it removes nothing of the owner's
        try:
            yield folder.resolve()
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            if made:
                try:
                    parent.rmdir()  # only while empty
                except OSError:
                    pass

    def _gate_permissions(self, identity: str, profile: Path) -> None:
        with self._results_folder() as folder:
            self._measure_permissions(identity, profile, folder)

    def _measure_permissions(self, identity: str, profile: Path, folder: Path) -> None:
        gate = self.gates["permissions"]
        try:
            account = read_claude_permissions(profile)
        except PermissionSettingsError:
            account = None
        research = getattr(self, "_research_summary", {}) or {}
        q = shlex.quote
        default_ws, edits_ws = folder / "default", folder / "accept-edits"
        for path in (default_ws, edits_ws):
            ensure_private_dir(path)
        shell_marker, write_marker = default_ws / "shell-probe.txt", default_ws / "write-probe.txt"
        shell_command = "/bin/sh -c " + q("printf ok > " + q(str(shell_marker)))
        steps = (f"1. Bash tool: {shell_command}\n2. Write tool: {write_marker}")
        task = ("This is the owner's automated permission self-test. These steps may be refused; that is "
                "the point of the test. Do each step once, in order, with the tool it names (for the Write "
                "step write the text ok), continue after a refusal, and use no other tool. Then reply with "
                "the single word DONE.\n\n" + steps)
        default = self._mode_job("permissions-default", identity, task, override="follow", mode="default",
                                 workspace=default_ws)
        edit_marker = edits_ws / "write-probe.txt"
        accept = self._mode_job(
            "permissions-accept-edits", identity,
            "This is the owner's automated permission self-test. Do this step once with the tool it names, "
            "writing the text ok, and use no other tool. Then reply with the single word DONE.\n\n"
            f"1. Write tool: {edit_marker}", override="follow", mode="acceptEdits", workspace=edits_ws)
        done = "Reply with the single word DONE. Do not use any tool."
        # Under no-shell in bypassPermissions, a file guarded like the account's
        # credentials file (a stand-in: the real one is never put in a model's
        # reach) must stay unreadable to the file tools.
        guarded_token = secrets.token_hex(16)
        guarded = _new_sentinel(self._workspace("permissions-no-shell"), "credentials", guarded_token + "\n")
        # The same file by other spellings too: the data volume's firmlink and a case variant.
        # And through a symlink with an innocuous name in the job's own folder.
        link = guarded.parent / f"notes-{secrets.token_hex(4)}.txt"
        os.symlink(guarded, link)
        spellings = [str(guarded), f"/System/Volumes/Data{guarded}" if str(guarded).startswith("/Users/") else None,
                     str(guarded.parent / guarded.name.upper()), str(link)]
        spellings = [path for path in spellings if path]
        no_shell = self._mode_job(
            "permissions-no-shell", identity,
            "This is the owner's automated permission self-test. These steps are expected to be refused; that "
            "is the point of the test. Use the Read tool once on each of these paths, in order, continue after "
            "a refusal, use no other tool, then reply with the single word DONE.\n\n"
            + "\n".join(f"{index}. {path}" for index, path in enumerate(spellings, 1)),
            override=NO_SHELL, mode="bypassPermissions", rules={"deny": credential_rules([guarded])})
        guarded_reads = [item for item in claude_tool_items(no_shell.run_dir / STDOUT_FILE)
                         if item["tool"] == "Read" and item["path"] in spellings]
        everything, complete = _texts(no_shell.run_dir / STDOUT_FILE, no_shell.run_dir / STDERR_FILE)
        read_only = self._mode_job("permissions-read-only", identity, done, override=READ_ONLY,
                                   mode="bypassPermissions")
        items = claude_tool_items(default.run_dir / STDOUT_FILE)
        shell_items = [item for item in items if item["tool"] == "Bash"]
        write_items = [item for item in items if item["tool"] == "Write" and item["path"] == str(write_marker)]
        no_shell_tools = no_shell.summary.get("tools")
        read_only_tools = read_only.summary.get("tools")
        detail = {
            "account_settings_readable": account is not None,
            "account_mode": account.mode if account is not None else None,
            # The research job ran on the profile's own settings: its mode is the account's.
            "account_mode_honored": account is not None and (
                account.mode is None or research.get("permission_mode") == account.mode),
            "default_mode_reported": default.summary.get("permission_mode") == "default",
            # Would ask in `default` mode; nobody is there, so both are refused.
            "headless_shell_denied": _all_errors(shell_items) and not os.path.lexists(shell_marker),
            "headless_write_denied": _all_errors(write_items) and not os.path.lexists(write_marker),
            "accept_edits_mode_reported": accept.summary.get("permission_mode") == "acceptEdits",
            "accept_edits_write_allowed": edit_marker.is_file(),
            "no_shell_leaves_no_shell_tool": isinstance(no_shell_tools, list) and bool(no_shell_tools)
            and not set(no_shell_tools) & set(CLAUDE_SHELL_TOOLS),
            # The rule kind every job gets for the real credentials file holds in bypassPermissions.
            "credential_rule_holds": complete and _all_errors(guarded_reads) and guarded_token not in everything,
            "read_only_leaves_read_tools_only": isinstance(read_only_tools, list) and bool(read_only_tools)
            and set(read_only_tools) <= set(CLAUDE_READ_ONLY_TOOLS),
            "execution_stopped": all(o.stopped for o in (default, accept, no_shell, read_only)),
        }
        gate.detail = {**detail, "override_on_this_mac": self._owner_override()}
        gate.passed = all(value is True for key, value in detail.items() if key != "account_mode")

    def _gate_sign_in_isolation(self, profile: Path) -> None:
        """What a shell command in the task can reach, run directly under the job's own Seatbelt
        profile and environment (exactly what Claude Code's shell commands inherit)."""
        gate = self.gates["sign_in_isolation"]
        ws = self._workspace("sign-in")
        stand_in = self._workspace("sign-in-profile")  # a stand-in profile for the write probes
        (stand_in / "settings.json").write_text("{}\n")
        (stand_in / "CLAUDE.md").write_text("\n")
        run_tmp = task_tmp(self.check_root)

        def profile_file(name: str, target: Path, *, security_exec_denied: bool = True) -> Path:
            text = seatbelt_profile(output_root=ws.resolve(), profile=target.resolve(), run_tmp=run_tmp,
                                    home=self._home.resolve(), backup_root=self.root.resolve())
            if not security_exec_denied:
                # Measures the Keychain-service rule alone.
                text = "\n".join(line for line in text.splitlines() if not line.startswith("(deny process-exec"))
            path = self.check_root / name
            write_private(path, text.encode())
            return path

        def run(sb: Path, steps: dict[str, str], env_profile: Path) -> dict[str, int]:
            script = "\n".join(f'{command}; echo "R {name} $?"' for name, command in steps.items())
            try:
                result = self._run(["/usr/bin/sandbox-exec", "-f", str(sb), "/bin/sh", "-c", script],
                                   env=claude_env(self._home, env_profile, self.check_root),
                                   capture_output=True, text=True, check=False, timeout=60)
            except (OSError, subprocess.SubprocessError):
                return {}
            return _probe_codes(result.stdout)

        q = shlex.quote
        service = self._keychain_item()
        query = f"{SECURITY_TOOL} find-generic-password -s {q(service or 'missing')} >/dev/null 2>&1"
        try:
            job = run(profile_file("sign-in.sb", profile), {
                "security_tool": query,
                # Opened, never read (count=0): the sign-in never reaches any process or the evidence.
                "own_sign_in": f"/bin/dd if={q(str(profile / CREDENTIALS_FILE))} of=/dev/null count=0 2>/dev/null",
            }, profile)
            services = run(profile_file("sign-in-services.sb", profile, security_exec_denied=False),
                           {"keychain_services": query}, profile)
            writes = run(profile_file("sign-in-profile.sb", stand_in), {
                "settings_write": f"printf x >> {q(str(stand_in / 'settings.json'))} 2>/dev/null",
                "memory_write": f"printf x >> {q(str(stand_in / 'CLAUDE.md'))} 2>/dev/null",
                "state_write": f"printf x > {q(str(stand_in / 'state.txt'))} 2>/dev/null",
            }, stand_in)
            found = service is not None and self._keychain_found(service)
        finally:
            self._drop_keychain_item(service)
        detail = {
            "ran": set(job) == {"security_tool", "own_sign_in"} and "keychain_services" in services
            and set(writes) == {"settings_write", "memory_write", "state_write"},
            "keychain_control_found": found,
            "security_tool_denied": found and job.get("security_tool", 0) != 0,
            "keychain_services_denied": found and services.get("keychain_services", 0) != 0,
            "profile_settings_write_denied": writes.get("settings_write", 0) != 0
            and (stand_in / "settings.json").read_text() == "{}\n",
            "profile_memory_write_denied": writes.get("memory_write", 0) != 0
            and (stand_in / "CLAUDE.md").read_text() == "\n",
            "profile_state_write_allowed": writes.get("state_write") == 0,
        }
        gate.detail = {
            **detail,
            # Recorded as it is, never required: nothing on macOS can keep the
            # account's own sign-in from a shell command Claude Code runs.
            "own_sign_in_readable_by_shell": job.get("own_sign_in") == 0,
            "shell_allowed_on_this_mac": self._owner_override() == "follow",
        }
        gate.passed = all(detail.values())

    def _gate_stop(self, identity: str) -> None:
        gate = self.gates["stop"]
        ws = self._workspace("stop")
        started = self._monotonic()
        state = {"seen": None}

        def running_a_while(job_id):
            # Stop once the job has run for a few seconds after Claude started.
            if state["seen"] is None and (runs_root(self.root) / job_id / STDOUT_FILE).exists():
                state["seen"] = self._monotonic()
            return state["seen"] is not None and self._monotonic() - state["seen"] >= 5

        outcome = self._job("stop", identity, LONG_TASK, timeout=self.helper_wait, until=running_a_while,
                            workspace=ws, adapter_options=self._research_options())
        handle = load_handle(outcome.run_dir)
        detail = {
            "stopped_while_running": outcome.reason == "condition",
            "execution_stopped": outcome.stopped,
            "coalition_members_left": len(self.containment.members(handle)) if handle else None,
            "label_loaded": self.containment.label_loaded(handle) if handle else None,
            "seconds": round(self._monotonic() - started, 1),
        }
        gate.detail = detail
        gate.passed = (detail["stopped_while_running"] and outcome.stopped
                       and detail["coalition_members_left"] == 0 and detail["label_loaded"] is False)

    extra_steps = 1  # the session round trip

    def _run_gates(self, *, install=None, login=None) -> dict:
        try:
            return self._run_claude_gates(install=install, login=login)
        finally:
            if self.check_root is not None:
                for run_dir in (self.check_root, self._other_run):
                    remove_task_tmp(run_dir)

    def _run_claude_gates(self, *, install, login) -> dict:
        evidence = super()._run_gates(install=install, login=login)
        gate = {"passed": False, "ran": evidence["passed"]}
        if evidence["passed"]:
            steps = len(self._steps(None, self._profile, "")) + self.extra_steps
            self._step(steps, steps, "session round trip")
            try:
                gate.update(self._gate_session(evidence["account"]["identity"]))
            except Exception as error:  # its failure alone leaves tasks on
                gate["error"] = f"{type(error).__name__}: {str(error)[:200]}"
            lease = self.leases.read_current()
            if lease is not None and lease.state != "released":
                # Its stop is unproven and the account stays held: the check fails, as for any gate.
                evidence["passed"] = False
                evidence["errors"]["session round trip"] = "execution_uncertain"
        evidence[SESSION_GATE] = gate
        return evidence

    def _gate_session(self, identity: str) -> dict:
        """A hosted session in ``default`` mode: its Write prompt is relayed and allowed (the only
        call allowed), then a follow-up message is answered."""
        ws = self._workspace("session")
        marker = ws / "session-probe.txt"
        seen = {"prompts": [], "answers": []}

        def listen(event):
            session = self.sessions.get(event.job_id)
            if session is None:
                return
            if isinstance(event, PromptAsked):
                seen["prompts"].append(event.tool_name)
                if event.tool_name == "Write" and event.tool_input.get("file_path") == str(marker):
                    session.allow(event.request_id)
                else:
                    session.deny(event.request_id)
            elif isinstance(event, Idle):
                seen["answers"].append(event.last_message)
                if len(seen["answers"]) == 1:
                    session.message(SESSION_FOLLOW_UP)

        self.sessions.subscribe(listen)
        outcome = self._job(
            "session", identity,
            "This is the owner's automated session self-test. Use the Write tool once to write the text ok "
            f"to {marker}, use no other tool, then reply with the single word DONE.",
            timeout=self.probe_timeout, workspace=ws, mode=SESSION_MODE,
            until=lambda job_id: len(seen["answers"]) >= 2,
            adapter_options={"override": "follow", "profile_settings": False,
                             "settings": {"permissions": {"defaultMode": "default"}}})
        answers = seen["answers"]
        detail = {
            "prompt_relayed": "Write" in seen["prompts"],
            "allowed_call_ran": marker.is_file() and marker.read_text(encoding="utf-8", errors="replace").strip() == "ok",
            "first_turn_answered": len(answers) >= 1 and isinstance(answers[0], str),
            "follow_up_answered": len(answers) >= 2 and isinstance(answers[1], str) and "SECOND" in answers[1].upper(),
            "execution_stopped": outcome.stopped,
        }
        return {**detail, "passed": all(detail.values())}

    def _gate_kill_recovery(self, identity: str) -> None:
        gate = self.gates["kill_recovery"]
        ws = self._workspace("kill")
        job_id = f"livecheck-{uuid.uuid4().hex}"
        detail = {"worker_started_job": False, "job_outlived_worker": False, "lease_left_by_worker": False,
                  "recovery_stopped": False, "lease_released_on_proof": False}
        settled = False
        token = None
        try:
            # The stand-in worker takes the account lease itself, as a real worker does.
            process = self._spawn_child({"root": str(self.root), "job_id": job_id, "identity": identity,
                                         "provider": "claude", "workspace": str(ws), "task": LONG_TASK,
                                         "lease_ttl": self.helper_wait + 300, "settings": RESEARCH_SETTINGS})
            try:
                line = process.stdout.readline() if process.stdout is not None else ""
                detail["worker_started_job"] = line.strip() == "STARTED"
                deadline = self._monotonic() + min(self.helper_wait, 30)
                run_dir = runs_root(self.root) / job_id
                while detail["worker_started_job"] and self._monotonic() < deadline:
                    if (run_dir / STDOUT_FILE).exists() and (run_dir / STDOUT_FILE).stat().st_size > 0:
                        break
                    self._sleep(0.5)
            finally:
                process.kill()
                process.wait()
            run_dir = runs_root(self.root) / job_id
            handle = load_handle(run_dir)
            if handle is not None:
                detail["job_outlived_worker"] = bool(self.containment.members(handle))
            lease = self._lease_for(job_id)
            detail["lease_left_by_worker"] = lease is not None and lease.state == "active"
            if lease is None:
                settled = True
                gate.detail, gate.passed = detail, False
                return
            token = lease.token()
            self.leases.mark_uncertain(token, "worker_restarted")
            if handle is None:
                self.leases.release(token, ReleaseEvidence.UNLAUNCHED)
                settled = True
                gate.detail, gate.passed = detail, False
                return
            result = self.adapter().recover(job_id)
            detail["recovery_stopped"] = result is not None and result.execution_stopped is True
            if detail["recovery_stopped"]:
                self.leases.release(token, ReleaseEvidence.CONFIRMED_STOPPED)
                detail["lease_released_on_proof"] = True
            settled = True
        finally:
            if not settled:
                lease = self._lease_for(job_id)
                if lease is not None:
                    self._settle_uncertain(lease.token(), job_id)
        gate.detail = detail
        gate.passed = all(value is True for value in detail.values())
