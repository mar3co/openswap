"""Install a newer OpenSwap release from the menu bar's Update now button.

Two ways, chosen by how this copy was installed (:func:`plan`):

* ``homebrew``: the cask's app. ``brew update`` then ``brew upgrade --cask
  openswap`` run detached, with their output in ``self-update.log`` under
  OpenSwap's data folder. The cask's postflight restarts the login item on
  the new app, which can end this process before the result is read; the
  pending marker (:func:`mark_pending`, :func:`claim_installed`) lets the
  copy that starts next announce the finished update.
* ``download``: a Finder-installed app in a permanent location, signed by a
  team. The release's zip for this CPU is downloaded, checked against the
  published ``.sha256``, unpacked, and verified with ``codesign`` against
  the identifier and team of the running app before it replaces that app
  through :func:`openswap.bundle.copy_to_applications`. Nothing unverified
  is ever put in Applications.

A source (uv) install keeps ``openswap upgrade``; an unsigned or temporary
copy keeps the release page. :func:`plan` says which, and why.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from openswap.exceptions import ClaudeSwitchError

RELEASE_DOWNLOAD = "https://github.com/mar3co/openswap/releases/download/v{version}/{name}"
ARCHES = ("arm64", "x86_64")
DOWNLOAD_TIMEOUT = 60
BREW_TIMEOUT = 15 * 60
# A marker older than this names an update that did not finish; it is dropped
# rather than announced, so a failed brew run cannot be reported as success.
PENDING_MAX_AGE = 2 * 3600
LOG_NAME = "self-update.log"
MARKER_NAME = "self_update_pending.json"


@dataclass(frozen=True)
class UpdatePlan:
    """How this install updates. ``method`` is ``homebrew``, ``download``,
    ``source`` or ``manual``; ``automatic`` says whether Update now can do
    it; ``hint`` is the sentence to show when it cannot."""

    method: str
    hint: str

    @property
    def automatic(self) -> bool:
        return self.method in ("homebrew", "download")


def plan() -> UpdatePlan:
    from openswap import bundle
    from openswap.update_check import BREW_UPGRADE_COMMAND, RELEASES_URL

    if not bundle.is_frozen():
        return UpdatePlan("source", "Run `openswap upgrade` to update.")
    if bundle.installed_by_homebrew():
        return UpdatePlan("homebrew", f"Upgrade with: {BREW_UPGRADE_COMMAND}")
    app = bundle.app_path()
    if app is None or bundle.runs_from_temporary_location(app):
        return UpdatePlan("manual", f"Move OpenSwap to Applications first, or download it from {RELEASES_URL}")
    if signing_team(app) is None:
        return UpdatePlan("manual", f"Download it from {RELEASES_URL}")
    return UpdatePlan("download", f"Download it from {RELEASES_URL}")


def description(chosen: UpdatePlan) -> str:
    """What Update now will do, for the alert."""
    if chosen.method == "homebrew":
        return "Update now runs Homebrew's upgrade and restarts OpenSwap on the new version."
    return "Update now downloads the release, checks its signature and restarts OpenSwap on the new version."


# ---- signing ---------------------------------------------------------------

def _codesign_text(app: Path, *, run=subprocess.run) -> str:
    try:
        proc = run(["/usr/bin/codesign", "-dv", str(app)], capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (proc.stderr or "") + (proc.stdout or "")


def team_from_codesign_output(text: str) -> str | None:
    for line in text.splitlines():
        if line.startswith("TeamIdentifier="):
            team = line.split("=", 1)[1].strip()
            if team and team != "not set":
                return team
    return None


def signing_team(app: Path, *, run=subprocess.run) -> str | None:
    """The team that signed ``app``; None for an ad-hoc or unsigned copy."""
    return team_from_codesign_output(_codesign_text(app, run=run))


def requirement(team: str) -> str:
    from openswap.bundle import APP_ID

    return f'anchor apple generic and identifier "{APP_ID}" and certificate leaf[subject.OU] = "{team}"'


def verify_signature(app: Path, team: str, *, run=subprocess.run) -> None:
    """Raise unless ``app`` is a valid, Apple-anchored OpenSwap signed by ``team``."""
    try:
        proc = run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", f"-R={requirement(team)}", str(app)],
            capture_output=True, text=True, check=False, timeout=300,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise ClaudeSwitchError(f"Could not check the downloaded app's signature: {e}") from e
    if proc.returncode:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise ClaudeSwitchError(
            "The downloaded OpenSwap is not signed by the same publisher as this one"
            + (f": {detail[-1]}" if detail else ".")
        )


# ---- download --------------------------------------------------------------

def architecture(machine: str | None = None) -> str:
    """The release zip to fetch: the CPU this process runs as (a copy under
    Rosetta stays Intel, as the cask would keep it)."""
    machine = machine or platform.machine()
    if machine not in ARCHES:
        raise ClaudeSwitchError(f"No OpenSwap release is built for {machine or 'this CPU'}.")
    return machine


def asset_name(version: str, arch: str) -> str:
    return f"OpenSwap-{version}-{arch}.zip"


def asset_url(version: str, name: str) -> str:
    return RELEASE_DOWNLOAD.format(version=version, name=name)


def _request(url: str):
    from openswap import __version__

    return urllib.request.Request(url, headers={"User-Agent": f"openswap/{__version__}"})


def _fetch(url: str, target: Path, *, urlopen=urllib.request.urlopen, limit: int | None = None) -> str:
    """Download ``url`` to ``target``; returns its SHA-256 hex digest."""
    digest = hashlib.sha256()
    total = 0
    try:
        with urlopen(_request(url), timeout=DOWNLOAD_TIMEOUT) as response, open(target, "wb") as out:
            while True:
                chunk = response.read(1 << 16)
                if not chunk:
                    break
                total += len(chunk)
                if limit is not None and total > limit:
                    raise ClaudeSwitchError(f"{url.rsplit('/', 1)[-1]} is larger than expected.")
                digest.update(chunk)
                out.write(chunk)
    except ClaudeSwitchError:
        raise
    except OSError as e:
        raise ClaudeSwitchError(f"Could not download {url.rsplit('/', 1)[-1]}: {e}") from e
    return digest.hexdigest()


def expected_digest(text: str, name: str) -> str:
    """The hash a ``shasum -a 256`` line names for ``name``."""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and len(parts[0]) == 64:
            return parts[0].lower()
    raise ClaudeSwitchError(f"The release's checksum file does not name {name}.")


def download(version: str, work: Path, *, arch: str | None = None, urlopen=urllib.request.urlopen,
             run=subprocess.run) -> Path:
    """Fetch and unpack the release zip into ``work``; returns the app inside.

    The zip must match the published checksum; the app inside must carry the
    requested version. Its signature is the caller's check (it needs the
    running app's team).
    """
    from openswap import bundle

    arch = arch or architecture()
    name = asset_name(version, arch)
    sums = work / (name + ".sha256")
    _fetch(asset_url(version, name + ".sha256"), sums, urlopen=urlopen, limit=4096)
    try:
        want = expected_digest(sums.read_text(encoding="utf-8", errors="replace"), name)
    except OSError as e:
        raise ClaudeSwitchError(f"Could not read the release's checksum file: {e}") from e
    archive = work / name
    got = _fetch(asset_url(version, name), archive, urlopen=urlopen, limit=512 * 1024 * 1024)
    if got != want:
        raise ClaudeSwitchError(f"{name} did not match the release's checksum; nothing was installed.")
    unpacked = work / "unpacked"
    try:
        unpacked.mkdir()
        proc = run(["/usr/bin/ditto", "-x", "-k", str(archive), str(unpacked)],
                   capture_output=True, text=True, check=False, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        raise ClaudeSwitchError(f"Could not unpack {name}: {e}") from e
    if proc.returncode:
        raise ClaudeSwitchError(f"Could not unpack {name}: {(proc.stderr or '').strip() or 'ditto failed'}")
    app = unpacked / bundle.APP_NAME
    if not app.is_dir():
        raise ClaudeSwitchError(f"{name} does not hold {bundle.APP_NAME}.")
    inside = bundle.bundle_version(app)
    if inside != version:
        raise ClaudeSwitchError(f"{name} holds OpenSwap {inside or 'of unknown version'}, not {version}.")
    return app


def install_download(version: str, *, urlopen=urllib.request.urlopen, run=subprocess.run,
                     arch: str | None = None) -> Path:
    """Download, verify and put the release in place of the running app.

    Returns the installed app's path. Raises ClaudeSwitchError with a message
    for the person; the running app is untouched unless the replacement
    verified.
    """
    from openswap import bundle

    current = bundle.app_path()
    if current is None:
        raise ClaudeSwitchError("Only the OpenSwap app can update itself this way.")
    team = signing_team(current, run=run)
    if team is None:
        raise ClaudeSwitchError("This copy of OpenSwap is not signed, so a download cannot be checked against it.")
    try:
        work = Path(tempfile.mkdtemp(prefix="openswap-update-"))
    except OSError as e:
        raise ClaudeSwitchError(f"Could not make a folder for the download: {e}") from e
    try:
        app = download(version, work, arch=arch, urlopen=urlopen, run=run)
        verify_signature(app, team, run=run)
        return bundle.copy_to_applications(app, {"action": "replace", "target": str(current)})
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---- Homebrew ---------------------------------------------------------------

def brew_executable() -> Path:
    from openswap import bundle

    prefix = bundle.cask_prefix()
    brew = None if prefix is None else prefix / "bin" / "brew"
    if brew is None or not brew.is_file():
        raise ClaudeSwitchError("Homebrew was not found, so OpenSwap could not run its upgrade.")
    return brew


def brew_environment(brew: Path, source: dict | None = None) -> dict:
    env = dict(os.environ if source is None else source)
    path = [str(brew.parent), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    for entry in (env.get("PATH") or "").split(os.pathsep):
        if entry and entry not in path:
            path.append(entry)
    env["PATH"] = os.pathsep.join(path)
    env.update(HOMEBREW_NO_ENV_HINTS="1", HOMEBREW_NO_INSTALL_CLEANUP="1", HOMEBREW_NO_EMOJI="1",
               HOMEBREW_COLOR="0", NO_COLOR="1", HOMEBREW_NO_AUTO_UPDATE="1")
    return env


def log_path() -> Path:
    from openswap.paths import get_backup_root

    return get_backup_root() / LOG_NAME


def run_homebrew_upgrade(version: str, *, popen=subprocess.Popen, log: Path | None = None) -> str:
    """``brew update`` then ``brew upgrade --cask openswap``, output to the log.

    The children get their own session, so the login item's restart (the
    cask's postflight) does not take a half-done brew with it. Returns a
    sentence for the person when the app on disk now carries ``version``;
    raises ClaudeSwitchError otherwise.
    """
    from openswap import bundle

    brew = brew_executable()
    log = log or log_path()
    env = brew_environment(brew)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "ab") as out:
            out.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} update to {version}\n".encode())
            for argv in ([str(brew), "update", "--quiet"], [str(brew), "upgrade", "--cask", "openswap"]):
                out.write(f"$ {' '.join(argv)}\n".encode())
                out.flush()
                proc = popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             start_new_session=True)
                try:
                    code = proc.wait(timeout=BREW_TIMEOUT)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    raise ClaudeSwitchError(f"Homebrew took too long. See {log}.")
                if code and argv[1] == "upgrade":
                    raise ClaudeSwitchError(f"Homebrew's upgrade failed (exit {code}). See {log}.")
    except OSError as e:
        raise ClaudeSwitchError(f"Could not run Homebrew: {e}") from e
    app = bundle.app_path()
    installed = bundle.bundle_version(app) if app is not None else None
    if installed != version:
        raise ClaudeSwitchError(
            f"Homebrew finished, but OpenSwap {installed or 'of unknown version'} is installed, not {version}. "
            f"Its tap may not have the release yet; try again later. See {log}."
        )
    return f"OpenSwap {version} is installed."


# ---- the marker ------------------------------------------------------------

def _marker_path() -> Path:
    from openswap.paths import get_backup_root

    return get_backup_root() / "cache" / MARKER_NAME


def mark_pending(version: str) -> None:
    """Note that an update to ``version`` started; never raises."""
    from openswap.cache import write_cache

    try:
        write_cache(_marker_path(), version)
    except OSError:
        pass


def claim_installed(running: str) -> str | None:
    """``running`` when a pending update to it just finished, once; None
    otherwise. A marker for another version is left while fresh (brew may
    still be at work) and dropped once stale."""
    from openswap.cache import MISSING, read_cache

    path = _marker_path()
    pending = read_cache(path, float("inf"))
    if pending is MISSING:
        return None
    if pending == running:
        _drop(path)
        return running
    if read_cache(path, PENDING_MAX_AGE) is MISSING:
        _drop(path)
    return None


def _drop(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def tail(path: Path, lines: int = 12) -> str:
    """The last lines of the update log, for an alert; empty when unreadable."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.rstrip().splitlines()[-lines:])

