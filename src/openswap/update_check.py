"""Upgrade OpenSwap. It is not on PyPI.

The cask's app is upgraded by Homebrew, so the frozen app only says how. A uv
install upgrades its git checkout in place.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

INSTALL_COMMAND = (
    "curl -fsSL https://raw.githubusercontent.com/mar3co/openswap/main/install.sh | bash"
)
BREW_UPGRADE_COMMAND = "brew upgrade --cask openswap"
RELEASES_URL = "https://github.com/mar3co/openswap/releases/latest"
LATEST_RELEASE_API = "https://api.github.com/repos/mar3co/openswap/releases/latest"
CACHE_TTL = 24 * 3600
RETRY_TTL = 3600
NOTICE_WAIT_S = 3.0


def _looks_like_openswap_checkout(root: Path) -> bool:
    """True when ``root`` is this project's tree, not some other git repo."""
    return (root / "src" / "openswap" / "__init__.py").is_file()


def _checkout_root(package_file: Path | None = None) -> Path | None:
    """Directory of the git checkout this install points at, if any."""
    if package_file is None:
        import openswap

        raw = getattr(openswap, "__file__", None)
        if not raw:
            return _checkout_from_direct_url(None)
        package_file = Path(raw)
    path = Path(package_file)
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists() and _looks_like_openswap_checkout(candidate):
            return candidate
    return _accepted_checkout(_checkout_from_direct_url(path))


def _accepted_checkout(root: Path | None) -> Path | None:
    """Keep a missing path (moved clone) or an OpenSwap git checkout. Drop the rest."""
    if root is None:
        return None
    if not root.exists():
        return root
    if _looks_like_openswap_checkout(root) and (root / ".git").exists():
        return root
    return None


def _checkout_from_direct_url(package_file: Path | None) -> Path | None:
    if package_file is None:
        import openswap

        raw = getattr(openswap, "__file__", None)
        if not raw:
            return None
        package_file = Path(raw)
    candidates: list[Path] = []
    for ancestor in (package_file, *package_file.parents):
        if ancestor.name.endswith(".dist-info"):
            candidates.append(ancestor)
        if ancestor.name == "site-packages":
            candidates.extend(sorted(ancestor.glob("openswap-*.dist-info")))
    seen: set[Path] = set()
    for dist in candidates:
        if dist in seen:
            continue
        seen.add(dist)
        direct = dist / "direct_url.json"
        if not direct.is_file():
            continue
        try:
            data = json.loads(direct.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        url = data.get("url") or ""
        if not str(url).startswith("file:"):
            return None
        parsed = urlparse(str(url))
        local = url2pathname(unquote(parsed.path))
        return Path(local) if local else None
    return None


def _package_is_git_checkout(package_file: Path | None = None) -> bool:
    """True when openswap is loaded from a directory that has a .git ancestor."""
    root = _checkout_root(package_file)
    return root is not None and (root / ".git").exists()


def _detect_install_method() -> str | None:
    """Return 'uv', 'pipx', or None if we can't tell."""
    prefix = Path(sys.prefix)
    parts = tuple(p.lower() for p in prefix.parts)
    pairs = list(zip(parts, parts[1:]))

    if ("uv", "tools") in pairs:
        return "uv"
    if ("pipx", "venvs") in pairs:
        return "pipx"

    for env_var, name in (("UV_TOOL_DIR", "uv"), ("PIPX_HOME", "pipx")):
        root = os.environ.get(env_var)
        if root:
            try:
                if prefix.is_relative_to(Path(root)):
                    return name
            except (ValueError, OSError):
                pass
    return None


def _cache_path(name: str) -> Path:
    from openswap.paths import get_backup_root

    return get_backup_root() / "cache" / name


def _fetch_latest_tag() -> str:
    """Version named by the latest release's tag. Raises when there is none."""
    from openswap import __version__

    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"openswap/{__version__}"},
    )
    with urllib.request.urlopen(req, timeout=2) as resp:
        tag = json.loads(resp.read().decode()).get("tag_name")
    if not isinstance(tag, str) or not tag:
        raise ValueError("release has no tag")
    return tag.removeprefix("v")


def latest_release() -> str | None:
    """Version of the latest published GitHub release, cached for a day.

    A failed fetch keeps the last known answer and is retried after an hour,
    so a Mac that wakes offline neither forgets an update nor asks every run.
    The retry window opens before the fetch, so a lookup that stalls past the
    CLI's wait and dies with the process still counts as a try.
    """
    from openswap.cache import MISSING, read_cache, write_cache

    path = _cache_path("update_check.json")
    cached = read_cache(path, float("inf"), default=None)
    last = cached.get("latest") if isinstance(cached, dict) else None
    if isinstance(cached, dict):
        ttl = CACHE_TTL if cached.get("ok") else RETRY_TTL
        if read_cache(path, ttl) is not MISSING:
            return last
    write_cache(path, {"latest": last, "ok": False})
    try:
        latest = _fetch_latest_tag()
    except Exception:
        return last
    write_cache(path, {"latest": latest, "ok": True})
    return latest


def newer_release(current_version: str) -> str | None:
    """The latest release when it is newer than ``current_version``."""
    from openswap.bundle import version_key

    latest = latest_release()
    if latest and version_key(latest) > version_key(current_version):
        return latest
    return None


def upgrade_hint() -> str:
    """How this install upgrades: Homebrew, the release page, or git and uv."""
    from openswap import bundle

    if bundle.is_frozen():
        if bundle.installed_by_homebrew():
            return f"Upgrade with: {BREW_UPGRADE_COMMAND}"
        return f"Download it from {RELEASES_URL}"
    return "Run `openswap upgrade` to update."


def update_notice_body() -> str:
    """The notification's line: the app's own button when it can update, else :func:`upgrade_hint`."""
    return "Update it in OpenSwap's Settings › General." if can_update_from_app() else upgrade_hint()


def can_update_from_app() -> bool:
    """Whether the app can upgrade itself: Homebrew installed it and its ``brew`` is there."""
    from openswap.uninstall import homebrew_brew

    return homebrew_brew() is not None


def update_log_path(home: Path | None = None) -> Path:
    return (home if home is not None else Path.home()) / "Library" / "Logs" / "com.opensoft.openswap.update.log"


def start_update(*, popen=subprocess.Popen, home: Path | None = None):
    """Run Homebrew's upgrade detached from the menu bar app; returns its process.

    ``brew update`` first: brew refreshes its taps at most once a day by
    itself, so a new release could otherwise read as "already installed". The
    child is in its own session, because the cask restarts the login item
    (this app) at the end. Raises OSError when it can't start.
    """
    from openswap.bundle import detached_env
    from openswap.uninstall import homebrew_brew

    brew = homebrew_brew()
    if brew is None:
        raise FileNotFoundError("brew")
    log = update_log_path(home)
    log.parent.mkdir(parents=True, exist_ok=True)
    env = {**detached_env(), "PATH": f"{brew.parent}:/usr/bin:/bin:/usr/sbin:/sbin"}
    with open(log, "w", encoding="utf-8") as out:
        return popen(["/bin/sh", "-c", '"$0" update && exec "$0" upgrade --cask openswap', str(brew)],
                     stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                     cwd=str(home if home is not None else Path.home()), env=env, start_new_session=True)


def check_for_update(current_version: str) -> str | None:
    """A one-line notice when a newer release exists. Never raises.

    Waits at most ``NOTICE_WAIT_S``: urlopen's timeout does not cover DNS, and
    a stalled lookup must not hold a finished command open.
    """
    notice: list[str] = []

    def check() -> None:
        try:
            latest = newer_release(current_version)
            if latest is not None:
                notice.append(
                    f"OpenSwap {latest} is available (you have {current_version}). {upgrade_hint()}"
                )
        except Exception:
            pass

    worker = threading.Thread(target=check, name="openswap-update-check", daemon=True)
    worker.start()
    worker.join(NOTICE_WAIT_S)
    return notice[0] if notice else None


def claim_notification(version: str) -> bool:
    """True the first time ``version`` is announced, so each release notifies once.

    False when that cannot be recorded: better silent than a notice at every login.
    """
    from openswap.cache import read_cache, write_cache

    path = _cache_path("update_notified.json")
    if read_cache(path, float("inf"), default=None) == version:
        return False
    try:
        write_cache(path, version)
    except OSError:
        return False
    return True


def _refresh_launch_agents() -> None:
    """Re-point installed LaunchAgents at the upgraded tool. macOS only."""
    if sys.platform != "darwin":
        return
    from openswap import launch_agent

    menubar_present = launch_agent.plist_path().exists()
    if not menubar_present:
        menubar_present = any(
            launch_agent.plist_path(old).exists() or launch_agent.is_loaded(old)
            for old in launch_agent.LEGACY_LABELS
        )
    from openswap.exceptions import ClaudeSwitchError

    if menubar_present:
        try:
            launch_agent.install()
        except ClaudeSwitchError as exc:
            raise ClaudeSwitchError(
                f"Menu bar extra: {exc}\nRun: openswap menubar --install-service"
            ) from exc
    detail = restart_widget_agent()
    if detail:
        raise ClaudeSwitchError(
            f"Widget host did not restart: {detail}\nRun: openswap widget --install"
        )


def restart_widget_agent() -> str | None:
    """Kick an installed widget host so it stops running a replaced virtualenv.

    Returns launchctl's failure detail, or None when it restarted or there is
    no widget host to restart.

    The frozen app has no host of its own, and its bundle path must never be
    written into the host's LaunchAgent (that would start a second extra), so
    it only reports a uv install's host that is still there for the
    migration to retire.
    """
    from openswap import bundle
    from openswap import launch_agent
    from openswap import widget_install
    from openswap.exceptions import ClaudeSwitchError

    if bundle.is_frozen():
        old = widget_install.legacy_host()
        if old is None:
            return None
        return f"the old widget host is still installed at {old}"

    # Rewrite the old job instead of restarting it: its legacy label and plist
    # should disappear as part of the upgrade.
    legacy_loaded = launch_agent.is_loaded(widget_install.LEGACY_LABEL)
    legacy_plist = launch_agent.plist_path(widget_install.LEGACY_LABEL).exists()
    if legacy_loaded or legacy_plist:
        try:
            widget_install.install_launch_agent(widget_install.widget_app_path())
        except (ClaudeSwitchError, OSError) as exc:
            return f"legacy widget migration failed: {exc}"
        return None

    # Only a loaded current job can be kickstarted; a leftover plist alone is
    # not a running widget.
    if launch_agent.is_loaded(widget_install.LABEL):
        label = widget_install.LABEL
    else:
        return None
    kicked = launch_agent._launchctl("kickstart", "-k", launch_agent.service_target(label))
    if kicked.returncode == 0:
        return None
    output = (kicked.stderr or kicked.stdout or "").strip()
    return f"launchctl kickstart exit {kicked.returncode}" + (f": {output}" if output else "")


def run_self_upgrade() -> int:
    """git pull this checkout, reinstall the editable tool, refresh agents.

    The frozen app runs none of that: it names the Homebrew command (or the
    release page for a copy Homebrew did not install) and returns.
    """
    from openswap import bundle
    from openswap.exceptions import ClaudeSwitchError
    from openswap.printer import error

    if bundle.is_frozen():
        if bundle.installed_by_homebrew():
            print(f"OpenSwap was installed with Homebrew. Upgrade with: {BREW_UPGRADE_COMMAND}")
        else:
            print(f"Download the latest OpenSwap from {RELEASES_URL}")
        return 0
    try:
        bundle.refuse_uv_beside_cask("upgrade itself")
    except ClaudeSwitchError as exc:
        error(str(exc))
        return 1

    root = _checkout_root()
    if root is None:
        error(f"OpenSwap is not published to PyPI. Install it with:\n  {INSTALL_COMMAND}")
        return 1
    if not root.exists():
        error(
            f"The git checkout at {root} is gone (moved?).\n"
            "From the new location run "
            "`uv tool install --force --editable '.[menubar]'` then "
            "`openswap menubar --install-service` (and `openswap widget --install` "
            f"if you use the widget), or reinstall with:\n  {INSTALL_COMMAND}"
        )
        return 1

    try:
        pull = subprocess.run(["git", "-C", str(root), "pull"], check=False)
        if pull.returncode != 0:
            return pull.returncode
        inst = subprocess.run(
            ["uv", "tool", "install", "--force", "--editable", ".[menubar]"],
            cwd=str(root),
            check=False,
        )
    except FileNotFoundError as exc:
        missing = getattr(exc, "filename", None) or "git or uv"
        error(f"`{missing}` is not on PATH. Re-run the installer:\n  {INSTALL_COMMAND}")
        return 1
    if inst.returncode != 0:
        return inst.returncode
    try:
        _refresh_launch_agents()
    except ClaudeSwitchError as exc:
        error(f"Tool upgraded, but a login item did not reload: {exc}")
        return 1
    return 0
