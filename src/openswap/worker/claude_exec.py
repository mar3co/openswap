"""The live Claude Code research adapter: the owner's own ``claude -p`` under containment.

Owner decision (decision-claude-auth.md, 2026-10-07): remote tasks may run the
unmodified Claude Code CLI with the owner's native login, on the owner's own
paired Macs, for tasks the owner starts. Everything else follows the Codex
adapter (:mod:`openswap.worker.codex_exec`), whose launch, events, stop proof,
recovery and retention this class reuses:

- **Binary.** The owner's installed ``claude``, pinned by SHA-256 with
  ``openswap worker claude pin`` (:mod:`openswap.worker.claude_cli`) and
  re-hashed before every launch; the auto-updater is off for jobs.
- **Account.** ``CLAUDE_CONFIG_DIR`` is the pinned account's OpenSwap-managed
  session profile (``<backup>/sessions/<slot>-<email>``), the profile scheduled
  kickoff already uses, prepared once with ``openswap worker claude prepare``.
  The job runs only when the profile's recorded login is exactly the leased
  account, its sign-in is in the profile's own credentials file (Claude
  Code's file store: jobs cannot reach the Keychain, below) and no
  interactive Claude session is using it. The owner's default ``~/.claude``
  login is never used or changed; the CLI owns its refresh, and OpenSwap never
  reads, copies, logs or uploads the credentials.
- **Tools.** The account's own permission settings (owner decision
  2026-10-08, :mod:`openswap.worker.permissions`): Claude Code reads the mode
  and the allow, deny and ask rules from the profile's ``settings.json``
  (``--setting-sources user``; a repo's own settings never apply), and
  ``--permission-prompts none`` denies whatever would ask, since nobody is at
  the Mac (``auto`` mode decides by itself, as it does locally). The per-Mac
  limit (``openswap worker permissions``) can take the shell away
  (``no-shell``) or leave only read and web tools (``read-only``). No MCP
  (``--strict-mcp-config``), no skills, no session persistence. Approved
  read-only sources are added with ``--add-dir``.
- **Sandbox.** The CLI runs under ``sandbox-exec`` with a Seatbelt profile that
  holds whatever the mode, ``bypassPermissions`` included: writes only to the
  job folder (or the task's worktree), its own profile (never the files there
  that configure later sessions), its temporary directory and caches; in the
  home folder, reads only of those, of the approved sources and of installed
  developer tools (:data:`HOME_TOOLS`); and no Keychain at all (no
  ``security`` command, no Keychain service), so a shell command cannot read
  another account's sign-in, the default login or the worker's own keys. Claude
  Code finds a ``security`` that answers for an empty Keychain instead
  (:func:`ensure_no_keychain_tool`), so it keeps this account's sign-in in the
  profile's credentials file.
  Deny rules keep Claude's file tools off that file in every mode, but a
  shell command in the task can read it (macOS refuses to start Claude Code's
  own bash sandbox inside this one); ``no-shell`` prevents that.
- **Result.** The ``result`` message's text becomes ``result.md``, published
  only after the stop is proven, like Codex's final message.
- **Sessions.** A session job (``mode: "session"``) runs the same way, but
  Claude Code relays the prompts the account's settings would ask to the
  worker instead of denying them, and keeps reading follow-up messages from a
  stdin the worker holds open (:mod:`openswap.worker.claude_session`). It runs
  only once a live check on the pinned binary passed the session gate.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from openswap.worker import claude_cli
from openswap.worker.adapter import ProviderLaunchRefused
from openswap.worker.claude_session import STATE_EVENTS_ENV, SessionHub, answer_of
from openswap.worker.codex_exec import (
    LAST_MESSAGE_FILE,
    MAX_RESULT_BYTES,
    CodexExecAdapter,
    build_prompt,
    classify_failure,
    publish_result,
    runs_root,
)
from openswap.worker.containment import (
    SANDBOX_PROFILE_FILE, STDIN_FILE, ContainmentError, ensure_private_dir, write_private,
)
from openswap.worker.leases import LeaseStateError, stable_account_identity
from openswap.worker.live import execution_mode, sessions_available
from openswap.worker.models import SESSION_MODE, JobState, ResolvedWorkspace, SafeEventKind
from openswap.worker.permissions import (
    CLAUDE_PROFILE_CONFIG,
    CLAUDE_PROFILE_CONFIG_DIRS,
    CLAUDE_READ_ONLY_TOOLS,
    PermissionSettingsError,
    claude_permission_args,
    merge_flag_settings,
    profile_permission_flags,
    read_claude_permissions,
)

# The tools the ``read-only`` limit leaves (reading and web research).
RESEARCH_TOOLS = CLAUDE_READ_ONLY_TOOLS
# Claude Code's file store for the sign-in (used when the Keychain is unreachable).
CREDENTIALS_FILE = ".credentials.json"
# The Keychain's services: a job reaches none of them. ``trustd`` (certificate
# trust) is not among them, so TLS still works.
KEYCHAIN_SERVICES = (
    "com.apple.SecurityServer", "com.apple.securityd", "com.apple.securityd.xpc", "com.apple.secd",
    "com.apple.security.agent", "com.apple.security.agent.login", "com.apple.security.authhost",
    "com.apple.security.keychain-circle", "com.apple.securityd.systemkeychain",
)
SECURITY_TOOL = "/usr/bin/security"
# What Claude Code finds as ``security`` on its PATH (see ``ensure_no_keychain_tool``).
# 44 is the real tool's "no such item". ``-i`` takes its command, sign-in included, on stdin.
NO_KEYCHAIN_TOOL = """#!/bin/sh
# OpenSwap: remote tasks have no Keychain, so this one holds nothing and takes nothing.
# Claude Code then uses the account's own credentials file.
[ "$1" = "-i" ] && /bin/cat >/dev/null
case "$1" in
find-*|delete-*)
  echo "security: The specified item could not be found in the keychain." >&2
  exit 44 ;;
esac
echo "security: there is no Keychain here." >&2
exit 1
"""
LAUNCHCTL = "/bin/launchctl"
# What a task may read in the home folder besides its own folders: installed developer tools,
# their package caches, and git's settings. Never a place where tools keep a sign-in, such as
# ``~/.npmrc``, ``~/.cargo/credentials.toml`` or the shell's startup files.
HOME_TOOLS = (
    ".asdf", ".bun", ".deno", ".fnm", ".nvm", ".pyenv", ".rbenv", ".rustup", ".sdkman", ".volta",
    ".cargo/bin", ".cargo/git", ".cargo/registry", ".local/bin", ".local/lib", ".local/pipx",
    ".local/share/fnm", ".local/share/mise", ".local/share/uv", ".npm/_cacache", "go/bin", "go/pkg", "Library/Python",
    "Library/pnpm",
)
HOME_TOOL_FILES = (
    ".CFUserTextEncoding", ".cargo/config.toml", ".config/git/attributes", ".config/git/config",
    ".config/git/ignore", ".gitconfig", ".gitignore", ".gitignore_global", ".tool-versions",
)
# Where those tools are found. A task can't read the startup files that would add them.
SYSTEM_TOOL_PATHS = ("/opt/homebrew/bin", "/usr/local/bin")
HOME_TOOL_PATHS = (".local/bin", ".cargo/bin", ".bun/bin", ".deno/bin", ".volta/bin", ".asdf/shims",
                   ".pyenv/shims", ".rbenv/shims", ".local/share/mise/shims", "go/bin", "Library/pnpm")
MANAGED_CLAUDE_PATHS = (
    "/Library/Application Support/ClaudeCode/managed-settings.json",
    "/Library/Application Support/ClaudeCode/managed-mcp.json",
    "/Library/Application Support/ClaudeCode/CLAUDE.md",
    "/Library/Managed Preferences/com.anthropic.claudecode.plist",
)


MANAGED_SETTINGS_DIR = "/Library/Application Support/ClaudeCode/managed-settings.d"
REMOTE_SETTINGS_FILE = "remote-settings.json"  # server-managed policy, cached in the config dir


def managed_claude_config(profile: Path, *, run=None, user: str | None = None) -> list[str]:
    """Managed Claude Code policy that would apply to a job (empty when none).

    Managed settings apply over everything a job passes and the account's
    own settings: they can add hooks, environment values, permission rules or
    an API key helper the owner did not choose for the account and the live
    check never measured. So any source refuses a launch: the system files,
    any fragment in
    ``managed-settings.d``, the machine or per-user managed preferences, and
    the server-managed policy Claude Code caches in the profile
    (``remote-settings.json``) unless that cache is an empty object.
    """
    found = [path for path in MANAGED_CLAUDE_PATHS if os.path.lexists(path)]
    try:
        if any(True for _ in os.scandir(MANAGED_SETTINGS_DIR)):
            found.append(MANAGED_SETTINGS_DIR)
    except FileNotFoundError:
        pass
    except OSError:
        found.append(MANAGED_SETTINGS_DIR)  # unreadable: never treated as empty
    if user is None:
        try:
            import pwd

            user = pwd.getpwuid(os.getuid()).pw_name
        except (ImportError, KeyError, AttributeError):
            user = None
    if user:
        per_user = f"/Library/Managed Preferences/{user}/com.anthropic.claudecode.plist"
        if os.path.lexists(per_user):
            found.append(per_user)
    remote = Path(profile) / REMOTE_SETTINGS_FILE
    if os.path.lexists(remote):
        try:
            if remote.is_symlink() or remote.stat().st_size > 2 * 1024 * 1024:
                raise ValueError
            cached = json.loads(remote.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = None
        if cached != {}:
            found.append(str(remote))
    return found


def profile_for(backup_root: Path, identity: str) -> Path | None:
    """The OpenSwap session profile of the roster slot carrying ``identity``."""
    from openswap.session import session_dir_for
    from openswap.worker.accounts import claude_accounts

    for entry in claude_accounts(Path(backup_root)) or ():
        if entry.account_ref == identity:
            return session_dir_for(Path(backup_root), entry.number, entry.email)
    return None


def profile_symlinked(backup_root: Path, profile: Path) -> bool:
    """Whether the profile, or any ancestor inside the backup root, is a symlink.

    Jobs refuse such a layout: the Seatbelt allowance for the profile would
    then apply to wherever the link points.
    """
    profile = Path(profile)
    backup_root = Path(backup_root)
    return profile.is_symlink() or any(parent.is_symlink() for parent in profile.parents
                                       if parent.is_relative_to(backup_root))


def profile_shared(profile: Path, home: Path | None = None) -> bool:
    """Whether the profile mirrors anything from the owner's default ``~/.claude``.

    Scheduled kickoff prepares profiles with ``share=True``, which links
    settings, CLAUDE.md, skills, commands and agents from the default
    profile and records them in OpenSwap's share manifest. A remote research
    job must not inherit any of that.
    """
    from openswap.session import SHARE_MANIFEST

    profile = Path(profile)
    if os.path.lexists(profile / SHARE_MANIFEST):
        return True
    from openswap import pathid

    default = pathid.canonical((Path(home) if home is not None else Path.home()) / ".claude")
    try:
        entries = list(profile.iterdir())
    except OSError:
        return True  # unreadable: never treated as clean
    for entry in entries:
        if entry.is_symlink():
            try:
                target = Path(os.path.realpath(entry))
            except OSError:
                return True
            if pathid.inside(target, default):
                return True
    return False


def profile_identity(profile: Path) -> str | None:
    """The stable identity of the account the profile is logged in as (public metadata only)."""
    from openswap.session import read_session_identity

    found = read_session_identity(Path(profile))
    if found is None:
        return None
    email, organization = found
    try:
        return stable_account_identity("claude", email, organization)
    except LeaseStateError:
        return None


def _sb_string(path: Path | str) -> str:
    text = str(path)
    if any(ord(ch) < 0x20 or ch in '"\\' for ch in text):
        raise ValueError("unsupported character in a sandbox path")
    return f'"{text}"'


def darwin_user_dirs() -> list[Path]:
    """This user's own temporary and cache directories (``/var/folders/../T`` and ``../C``)."""
    found = []
    for name in (65537, 65538):  # _CS_DARWIN_USER_TEMP_DIR, _CS_DARWIN_USER_CACHE_DIR
        try:
            value = os.confstr(name)
        except (ValueError, OSError):
            value = None
        if value:
            found.append(Path(os.path.realpath(value)))
    return found


TASK_TMP_PREFIX = "openswap-task-"


def task_tmp(run_dir: Path) -> Path:
    """The run's own temporary folder, inside this user's temporary folder on macOS.

    Not the run's ``tmp``: it is inside OpenSwap's folder, which a task cannot
    read, so what a tool wrote there could not be read back.
    """
    found = darwin_user_dirs()
    if not found:
        return run_dir / "tmp"
    name = hashlib.sha256(os.path.realpath(run_dir).encode()).hexdigest()[:24]
    return found[0] / (TASK_TMP_PREFIX + name)


def make_task_tmp(run_dir: Path) -> Path:
    """Make :func:`task_tmp`: new, so nothing in it is another run's."""
    tmp = task_tmp(run_dir)
    if tmp != run_dir / "tmp":
        os.mkdir(tmp, 0o700)
    return tmp


def remove_task_tmp(run_dir: Path) -> None:
    """Remove :func:`task_tmp` once nothing of the run is left (macOS clears what stays)."""
    tmp = task_tmp(run_dir)
    if tmp != run_dir / "tmp":
        shutil.rmtree(tmp, ignore_errors=True)


def seatbelt_profile(*, output_root: Path, profile: Path, run_tmp: Path, home: Path, backup_root: Path,
                     readonly_sources: tuple[Path, ...] = (), user_dirs: list[Path] | None = None,
                     write_paths: tuple[Path, ...] = (), read_paths: tuple[Path, ...] = ()) -> str:
    """The Seatbelt profile ``claude`` and everything it starts run under (later rules win in SBPL).

    It holds whatever Claude Code's own permission mode allows:

    - Writes: only the output folder, this account's profile, the run's own
      temporary folder, and this user's cache/temporary folders (system
      frameworks need them), but for other runs' folders there. Never the profile files that configure later
      sessions (settings, memory, agents, commands, skills, hooks, plugins),
      so one task cannot widen the next.
    - Reads in the home folder: only the above, the approved sources and
      installed developer tools. Names and sizes stay visible, since tools
      look at the folders above the one they work in; contents and folder
      listings do not.
    - The other accounts, OpenSwap's own state and the owner's default
      Claude/Codex logins are neither readable nor writable.
    - No Keychain: the ``security`` tool cannot start and the Keychain's
      services cannot be reached, so neither Claude Code nor a shell command
      it runs can read any Keychain item (other accounts' sign-ins, the
      default login, the worker's device key). Claude Code finds a stand-in
      that holds nothing (:func:`ensure_no_keychain_tool`), so it uses the
      profile's own credentials file.
    - No way out: LaunchServices, Apple Events, launchd job creation, local
      Unix sockets (other than name resolution's), loopback connections and
      ssh (port 22, to any address) are denied, so nothing the session starts
      runs outside this sandbox or the coalition.
    - Signals reach only processes in this sandbox (what the session itself
      started), never the worker, another app or another Claude Code session.
      The worker's own stop signals come from outside and are unaffected.
    """
    def subpaths(paths):
        return " ".join(f"(subpath {_sb_string(p)})" for p in paths)

    # ``output_root`` is the session's working directory; ``write_paths`` add
    # what git needs for a work folder's worktree.
    own = [output_root, *write_paths, profile, run_tmp]
    support = [home / "Library" / "Caches", *(darwin_user_dirs() if user_dirs is None else user_dirs)]
    # ~/.ssh too: its keys would let a shell reach this Mac's sshd on any address and port.
    hidden = [home / ".claude", home / ".codex", home / ".ssh", backup_root]
    readable = [profile, output_root, run_tmp, *readonly_sources, *write_paths, *read_paths]
    other_runs = " ".join(f'(regex #"^{re.escape(str(p))}/{TASK_TMP_PREFIX}")' for p in support[1:])
    keychains = subpaths([home / "Library" / "Keychains"])
    tools = [*support, *(home / name for name in HOME_TOOLS), claude_cli.pinned_copies_dir()]
    tool_files = " ".join(f"(literal {_sb_string(home / name)})" for name in HOME_TOOL_FILES)
    configuration = [f"(literal {_sb_string(profile / name)})" for name in CLAUDE_PROFILE_CONFIG]
    # A subpath also covers the entry itself, so nothing can be renamed or
    # linked into place (``projects/`` holds each project's auto-memory).
    configuration += [f"(subpath {_sb_string(profile / name)})" for name in CLAUDE_PROFILE_CONFIG_DIRS]
    # The profile's own entry: it can be neither moved aside nor replaced by a
    # prepared copy (writes inside it are separate paths and stay allowed).
    configuration.append(f"(literal {_sb_string(profile)})")
    services = " ".join(f"(global-name {_sb_string(name)})" for name in KEYCHAIN_SERVICES)

    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        f'(allow file-write* {subpaths(support)} (subpath "/dev") (literal "/dev/null"))',
        f"(deny file-write* {subpaths(hidden)} {other_runs} (literal {_sb_string(home / '.claude.json')}))",
        f"(allow file-write* {subpaths(own)})",
        f"(deny file-write* {' '.join(configuration)})",
        # A rule for file-read-data wins over any for file-read*, whatever the
        # order, so the rules below are repeated for it.
        f"(deny file-read-data (subpath {_sb_string(home)}))",
        f"(allow file-read-data {subpaths(tools)} {tool_files})",
        f"(deny file-read-data {subpaths(hidden)} {other_runs} {keychains} (literal {_sb_string(home / '.claude.json')}))",
        f"(allow file-read-data {subpaths(readable)})",
        f"(deny file-read* {subpaths(hidden)} {other_runs} (literal {_sb_string(home / '.claude.json')}))",
        f"(allow file-read* {subpaths(readable)})",
        f"(deny process-exec (literal {_sb_string(SECURITY_TOOL)}))",
        f"(deny mach-lookup {services})",
        f"(deny file-read* file-write* {keychains})",
        # Nothing the session starts may leave this sandbox or the job's
        # coalition: no app or document opened through LaunchServices (an
        # opened app runs unsandboxed), no Apple Events to other apps, no
        # launchd job, and no local Unix socket (a daemon such as Docker's
        # would act outside the sandbox on the task's behalf).
        "(deny lsopen)",
        "(deny appleevent-send)",
        "(deny job-creation)",
        "(deny file-link)",
        f"(deny process-exec (literal {_sb_string(LAUNCHCTL)}))",
        "(deny network-outbound (remote unix-socket))",
        # Name resolution goes through mDNSResponder's socket.
        '(allow network-outbound (remote unix-socket (path-literal "/private/var/run/mDNSResponder")))',
        # No service on this Mac (sshd would run a command outside the
        # sandbox and the coalition), nor ssh to this Mac by another address.
        '(deny network-outbound (remote ip "localhost:*"))',
        '(deny network-outbound (remote tcp "*:22"))',
        # A stopped worker would never end the job: its runtime limit, the
        # session's end and the coalition stop all run in the worker.
        "(deny signal)",
        "(allow signal (target same-sandbox))",
        "",
    ]
    return "\n".join(lines)


def keychain_free_profile() -> str:
    """A Seatbelt profile that only takes the Keychain away (``openswap worker claude prepare``).

    With the stand-in for ``security`` (:func:`ensure_no_keychain_tool`),
    Claude Code's own sign-in then stores the account's credentials in the
    profile's credentials file, where jobs (which cannot reach the Keychain)
    find them. OpenSwap itself never touches them.
    """
    services = " ".join(f"(global-name {_sb_string(name)})" for name in KEYCHAIN_SERVICES)
    return "\n".join([
        "(version 1)",
        "(allow default)",
        f"(deny process-exec (literal {_sb_string(SECURITY_TOOL)}))",
        f"(deny mach-lookup {services})",
        "",
    ])


def no_keychain_dir() -> Path:
    """The folder that holds the stand-in: beside the pinned binary, so jobs can run it but not write it."""
    return claude_cli.pinned_copies_dir() / "no-keychain"


def ensure_no_keychain_tool() -> None:
    """Put the ``security`` that stands in for the Keychain in place, before a sign-in or a launch.

    The sandbox stops the real tool from starting and hides the Keychain's
    services, and that stays the boundary. But newer Claude Code (seen on
    2.1.286 and 2.1.352) takes a ``security`` it cannot start for a Keychain
    it could not read, not for an empty one: it then saves no sign-in
    anywhere, so as not to lose one, and never renews an expired one. Told
    that nothing is there and that nothing can be added, it uses the
    profile's credentials file, its own fallback.
    """
    folder = no_keychain_dir()
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    ensure_private_dir(folder.parent)
    ensure_private_dir(folder)
    tool, data = folder / "security", NO_KEYCHAIN_TOOL.encode("utf-8")
    try:
        info = tool.lstat()
        if (stat.S_ISREG(info.st_mode) and (os.name == "nt" or stat.S_IMODE(info.st_mode) == 0o500)
                and tool.read_bytes() == data):
            return
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=str(folder), prefix=".security.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, 0o500)
        os.replace(tmp, tool)  # atomic: another job may be starting
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def claude_path() -> str:
    """The PATH Claude Code runs with, for a sign-in and for jobs: the stand-in, then the system's."""
    return f"{no_keychain_dir()}:/usr/bin:/bin:/usr/sbin:/sbin"


def claude_env(home: Path, profile: Path, run_dir: Path) -> dict[str, str]:
    """The job's whole environment: an allowlist, never the worker's own."""
    try:
        import pwd

        user = pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError, AttributeError):
        user = "user"
    tmp = task_tmp(run_dir)
    return {
        "PATH": ":".join([claude_path(), *SYSTEM_TOOL_PATHS, *(str(home / name) for name in HOME_TOOL_PATHS)]),
        # The real home: Claude Code finds the profile's Keychain item through it.
        "HOME": str(home),
        "CLAUDE_CONFIG_DIR": str(profile),
        "TMPDIR": str(tmp),
        # Claude Code's shell and zsh's here-documents use /tmp unless told
        # otherwise, and a task cannot write there.
        "CLAUDE_CODE_TMPDIR": str(tmp),
        "TMPPREFIX": str(tmp / "zsh"),
        "LANG": "en_US.UTF-8",
        "USER": user,
        "LOGNAME": user,
        "SHELL": "/bin/zsh",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        # No auto-memory: one remote task never leaves notes a later one loads
        # (and its default folders in the profile are unwritable as well).
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    }


def claude_argv(binary: Path, sandbox_profile: Path, readonly_sources: tuple[Path, ...] = (),
                permission_args: tuple[str, ...] | list[str] = (), setting_sources: str = "user",
                *, session: bool = False) -> list[str]:
    """Launcher arguments; the task arrives on stdin. Nothing comes from the remote caller.

    No permission mode or tool list is passed: Claude Code takes them from the
    profile's ``settings.json`` (``--setting-sources user``), exactly as
    ``claude`` run there would. ``--permission-prompts none`` turns every
    prompt into a denial; a hosted ``session`` instead reads stream-json frames
    on stdin and relays each prompt there (``--permission-prompt-tool stdio``).
    ``permission_args`` is the per-Mac limit
    (:func:`openswap.worker.permissions.claude_permission_args`). Only the
    live check passes ``setting_sources=""`` (its own settings alone); a
    repo's project or local settings never apply.
    """
    if setting_sources not in ("user", ""):
        raise ValueError("only the account's own settings may apply")
    prompts = (["--input-format", "stream-json", "--permission-prompt-tool", "stdio"] if session
               else ["--permission-prompts", "none"])
    argv = [
        "/usr/bin/sandbox-exec", "-f", str(sandbox_profile), str(binary),
        "-p", "--output-format", "stream-json", "--verbose",
        "--setting-sources", setting_sources, *prompts,
        "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence",
        *permission_args,
    ]
    for source in readonly_sources:
        argv += ["--add-dir", str(source)]
    return argv


def credentials_in_file(profile: Path) -> bool:
    """Whether the profile's sign-in is in Claude Code's credentials file (existence only, never read).

    Jobs cannot reach the Keychain, so Claude Code reads the sign-in from
    there; `openswap worker claude prepare` puts it there with Claude Code's
    own login.
    """
    try:
        info = (Path(profile) / CREDENTIALS_FILE).lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


class ClaudeCodeAdapter(CodexExecAdapter):
    """Live Claude Code adapter; runs nothing unless the Claude opt-in is recorded."""

    provider = "claude"
    _cli_errors = (claude_cli.ClaudeCliError,)

    def __init__(self, backup_root: Path, *, home: Path | None = None, live_sessions=None,
                 settings_for_check: dict | None = None, profile_settings: bool = True,
                 sessions: SessionHub | None = None, **kwargs):
        root = Path(backup_root)
        kwargs.setdefault("verify", lambda **kw: claude_cli.verify(root, **kw))
        kwargs.setdefault("mode", lambda: execution_mode(root, "claude"))
        kwargs.setdefault("managed", managed_claude_config)
        super().__init__(root, **kwargs)
        self._home = Path(home) if home is not None else Path.home()
        self._live_sessions = live_sessions or _live_sessions
        # The live check runs some jobs with given settings (flag-level, over
        # the profile's) to measure a specific mode; jobs never do.
        self._settings_for_check = dict(settings_for_check) if settings_for_check else None
        # The live check's mode probes leave the profile's own settings out
        # (``--setting-sources ""``), so the owner's rules cannot decide them.
        self._profile_settings = profile_settings or self._settings_for_check is None
        self.sessions = sessions or SessionHub()

    def _grant_allowed(self, path: Path) -> bool:
        """Also never grant a path overlapping the folders the Seatbelt profile hides.

        A granted root becomes an ``--add-dir`` and a later ``allow file-read*``
        rule, which would override the hide rules for the default Claude and
        Codex logins and the backup root (other accounts' profiles). The only
        exceptions are OpenSwap's own job folders (below).
        """
        from openswap import pathid

        if not super()._grant_allowed(path):
            return False
        # On-disk spelling and identity: a case variant is the same folder.
        path = pathid.canonical(path)
        home = pathid.canonical(self._home)
        backup = pathid.canonical(self.backup_root)
        # OpenSwap's own job folders inside the backup root stay grantable:
        # the built-in research area and the live check's folders.
        for own in (backup / "worker" / "research", backup / "live-check"):
            if pathid.inside(path, own):
                return True
        for hidden in (home / ".claude", home / ".codex", home / ".ssh", backup):
            if pathid.overlap(path, hidden):
                return False
        return not pathid.inside(home / ".claude.json", path)

    def _prepare_account(self, identity: str, workspace: ResolvedWorkspace) -> Path:
        profile = profile_for(self.backup_root, identity)
        if profile is None or not profile.is_dir() or profile_symlinked(self.backup_root, profile):
            # A symlinked profile (or ancestor) would turn the Seatbelt
            # allowance for it into one for wherever the link points.
            raise ProviderLaunchRefused("provider_auth_unavailable")
        if profile_identity(profile) != identity or not credentials_in_file(profile):
            # Not prepared, logged in as another account, or signed in only in
            # the Keychain, which jobs cannot reach: never run on it.
            raise ProviderLaunchRefused("provider_auth_unavailable")
        if self._live_sessions(profile):
            # An interactive Claude session owns this profile's refresh now.
            raise ProviderLaunchRefused("provider_unavailable")
        if profile_shared(profile, self._home):
            # Customizations mirrored from the default profile (kickoff's
            # share=True): `openswap worker claude prepare` removes them.
            raise ProviderLaunchRefused("provider_unavailable")
        if self._managed(profile):
            raise ProviderLaunchRefused("provider_unavailable")
        try:
            # Claude Code would silently ignore a settings file it cannot
            # validate, dropping the owner's deny rules: refuse instead.
            permissions = read_claude_permissions(profile)
            # And pass the validated permission keys at flag level too, so a
            # schema problem elsewhere in the file cannot drop them.
            own = profile_permission_flags(profile) if self._profile_settings else {}
        except PermissionSettingsError:
            raise ProviderLaunchRefused("provider_unavailable") from None
        override = self.override()
        # The credentials file stays readable to Claude Code itself (the
        # Seatbelt profile cannot tell it from its tools): deny rules keep the
        # file tools off it, as spelled and as resolved.
        credentials = {str(profile / CREDENTIALS_FILE), str(profile.resolve() / CREDENTIALS_FILE)}
        overlay = merge_flag_settings({"permissions": own} if own else {}, self._settings_for_check)
        try:
            self._permission_args = claude_permission_args(override, overlay, tuple(sorted(credentials)))
        except ValueError:
            raise ProviderLaunchRefused("provider_unavailable") from None
        self._launch_summary = {"permissions": {**permissions.to_dict(), "override": override,
                                                "for_check": self._settings_for_check is not None,
                                                "profile_settings": self._profile_settings}}
        return profile

    def _session_refusal(self) -> str | None:
        if self._bind_to_opt_in and not sessions_available(self.backup_root):
            # The gate "hosted_sessions" is advertised on does not hold now (a claim may still come:
            # its poll response was lost, or the pin switched to Codex while it names a Claude account).
            return "live_adapter_disabled"
        return None

    def sandbox_text(self, profile: Path, output_root: Path, run_tmp: Path, workspace: ResolvedWorkspace) -> str:
        """The Seatbelt profile a job in ``workspace`` runs under."""
        return seatbelt_profile(
            output_root=output_root.resolve(), profile=profile.resolve(), run_tmp=run_tmp.resolve(),
            home=self._home.resolve(), backup_root=self.backup_root.resolve(),
            readonly_sources=tuple(Path(p).resolve() for p in workspace.readonly_sources),
            write_paths=tuple(Path(p).resolve() for p in workspace.write_paths),
            read_paths=tuple(Path(p).resolve() for p in workspace.read_paths),
        )

    def _command(self, pinned, profile: Path, output_root: Path, run_dir: Path,
                 workspace: ResolvedWorkspace, *, session: bool = False) -> tuple[list[str], dict[str, str]]:
        sources = tuple(Path(p).resolve() for p in workspace.readonly_sources)
        try:
            text = self.sandbox_text(profile, output_root, make_task_tmp(run_dir), workspace)
            sb = run_dir / SANDBOX_PROFILE_FILE
            write_private(sb, text.encode("utf-8"))
            ensure_no_keychain_tool()
        except (OSError, ValueError, ContainmentError):
            remove_task_tmp(run_dir)  # nothing was launched
            raise ProviderLaunchRefused("provider_unavailable") from None
        env = {**claude_env(self._home, profile, run_dir), **dict(workspace.env),
               **(STATE_EVENTS_ENV if session else {})}
        return claude_argv(pinned.binary, sb, sources, self._permission_args,
                           "user" if self._profile_settings else "", session=session), env

    def start(self, job, workspace: ResolvedWorkspace, *, worker_epoch: int):
        run_dir = runs_root(self.backup_root) / job.job_id
        try:
            run = super().start(job, workspace, worker_epoch=worker_epoch)
        except ProviderLaunchRefused:
            if not os.path.lexists(run_dir):  # nothing was launched
                remove_task_tmp(run_dir)
            raise
        if job.mode == SESSION_MODE:
            state = self._run_for(run)
            state.session = self.sessions.open(job.job_id, state.run_dir / STDIN_FILE, cwd=str(workspace.cwd),
                                               origin=job.origin.kind if job.origin is not None else None,
                                               monotonic=self._monotonic)
            # Claude Code starts once its stdin has a writer: this one, outside the live lock.
            state.session.begin(build_prompt(job.task, workspace))
        return run

    def _line(self, state, line: bytes):
        if not line.strip():
            return []
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            state.unparsed_lines += 1
            return []
        if not isinstance(record, dict):
            state.unparsed_lines += 1
            return []
        if state.session is not None:
            state.session.handle(record)
        kind = record.get("type")
        if kind == "system" and record.get("subtype") == "init":
            tools = record.get("tools")
            servers = record.get("mcp_servers")
            state.extra["tools"] = sorted(t for t in tools if isinstance(t, str))[:64] if isinstance(tools, list) else None
            state.extra["mcp_servers"] = len(servers) if isinstance(servers, list) else None
            source = record.get("apiKeySource")
            state.extra["api_key_source"] = source if isinstance(source, str) and len(source) <= 40 else None
            mode = record.get("permissionMode")
            state.extra["permission_mode"] = mode if isinstance(mode, str) and len(mode) <= 40 else None
            if not state.started:
                state.started = True
                return [self._event(state, SafeEventKind.PROVIDER_STARTED)]
            return []
        if kind == "assistant":
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else ():
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = block.get("name")
                    if isinstance(name, str) and len(name) <= 64:
                        state.item_counts[name] = state.item_counts.get(name, 0) + 1
            return []
        if kind == "result":
            text = record.get("result")
            usage = record.get("usage")
            if isinstance(usage, dict):
                state.usage = {k: v for k, v in usage.items() if isinstance(k, str) and type(v) is int}
            answer = answer_of(record)
            if answer == "" and state.session is not None:
                pass  # a session turn without an answer: the previous one stands
            elif answer is not None:
                data = answer.encode("utf-8")[:MAX_RESULT_BYTES]
                try:
                    write_private(state.run_dir / LAST_MESSAGE_FILE, data)
                    state.turn_completed = True
                except OSError:
                    state.failure = "provider_unavailable"
            else:
                state.failure = classify_failure(text if isinstance(text, str) else str(record.get("subtype", "")))
            return []
        return []

    def _due(self, state) -> bool:
        # A session's turn that ended in an error ends the session with that diagnostic.
        return state.session is not None and (state.failure is not None or state.session.due() is not None)

    def _finish(self, state, *, failure: str | None = None):
        if state.session is not None:
            state.session.end()
        return super()._finish(state, failure=failure)

    def _outcome(self, state, exit_status, proof):
        ending = state.session.ending if state.session is not None else None
        if state.failure is not None or ending is None:
            return super()._outcome(state, exit_status, proof)
        # A timed-out session nobody replied to succeeded with the last answer a turn finished with.
        if ending == "timed_out" and not state.turn_completed:
            return JobState.FAILED, "job_expired"
        if (ending == "timed_out" and self._result_ok(state) and proof.stopped is True
                and publish_result(state.run_dir, state.output_root)):
            return JobState.SUCCEEDED, None
        return JobState.FAILED, "provider_unavailable"

    def _stop_with_retries(self, state):
        proof = super()._stop_with_retries(state)
        if proof.stopped is True:
            remove_task_tmp(state.run_dir)
        return proof

    def recover(self, job_id):
        result = super().recover(job_id)
        if result is not None and result.execution_stopped:
            remove_task_tmp(runs_root(self.backup_root) / job_id)
        return result

    def interrupt(self, run):
        state = self._run_for(run)
        if state is not None and state.session is not None:
            state.session.end()
        return super().interrupt(run)


def _live_sessions(profile: Path) -> bool:
    """Whether an interactive Claude Code session is (or may be) using the profile."""
    from openswap.session import scan_live_sessions

    sessions, unreadable = scan_live_sessions(Path(profile))
    return bool(sessions) or bool(unreadable)
