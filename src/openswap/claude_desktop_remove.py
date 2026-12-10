"""Remove an archived Claude Desktop profile from this Mac.

Its folder goes to the Trash, its Claude Code login leaves the Keychain, and
its row, launcher and Dock tile go. The shared ``Claude Safe Storage`` item,
Default's folder and the saved Claude Code accounts are never touched.
"""

from __future__ import annotations

import os
import shutil
import uuid
from contextlib import suppress
from dataclasses import asdict

from openswap import fsutil
from openswap.claude_desktop import LAUNCH_LOCK_TIMEOUT, ClaudeDesktopError, DesktopProfiles, Profile, plain
from openswap.claude_desktop_dock import BUNDLE_PREFIX, NativeDock, owned_launchers, shortcut_folder, tile_bundle, unpin
from openswap.claude_desktop_shortcut import file_label
from openswap.claude_desktop_update import UpdateJournal
from openswap.exceptions import ClaudeSwitchError, TrashError
from openswap.logging_config import log_failure
from openswap.macos_keychain import KEYCHAIN_ERRORS
from openswap.session import delete_macos_keychain_entry

_LOG_AREA = "Claude profile removal"
SHORTCUT_WARNING = "Delete its shortcut in Applications → OpenSwap Profiles."
DOCK_WARNING = "Drag its icon off the Dock."


def check_removable(profile: Profile) -> None:
    """Refuse Default, whose folder is Claude's own, and a profile that is not archived."""
    if profile.kind == "default":
        raise ClaudeDesktopError(f"{profile.name} is Claude's own profile. It can only be archived.")
    if not profile.archived:
        raise ClaudeDesktopError(f"Archive {profile.name} first.")


def remove_profile(store: DesktopProfiles, identifier: str, *, app) -> dict:
    """Remove an archived profile, deciding on its row as it is under the registry lock.

    Nothing changes until its Claude is confirmed closed and its Code login is
    confirmed gone from the Keychain. Its launcher and Dock tile go after its
    files are in the Trash and before its row, so a Remove that is refused or
    interrupted keeps the row and can be chosen again. Launcher and Dock
    trouble only adds a warning. A failed save's error carries it too, since
    Remove again may not see that trouble.
    """
    with store.lock():
        if UpdateJournal().read() is not None:
            raise ClaudeDesktopError("Finish or cancel the Claude update first.")
        rows = store.list(include_archived=True)
        profile = store.get(identifier, include_archived=True)
        check_removable(profile)
        desktop, code = store.paths(profile)
        unconfirmed = ClaudeDesktopError(f"Could not confirm Claude {profile.name} is closed. Quit it, then try again.")
        # An open that started before the profile was archived holds this until its Claude is running.
        launch = store.lock(f"launch-{profile.id}.lock", timeout=LAUNCH_LOCK_TIMEOUT)
        if not launch.acquire():
            raise unconfirmed
        try:
            try:
                pid = app.running(app.launch_argv(desktop, code), desktop)
            except ClaudeDesktopError as exc:
                raise unconfirmed from exc
            if pid is not None:
                raise ClaudeDesktopError(f"Quit Claude {profile.name} first, then remove it.")
            try:
                delete_macos_keychain_entry(code, strict=True)
            except KEYCHAIN_ERRORS as exc:
                raise ClaudeDesktopError(f"Could not remove {profile.name}'s Claude Code sign-in from the Keychain, "
                                         "so nothing was removed. Unlock the Keychain and try again.") from exc
            try:
                trashed = _trash_folder(store, profile)
            except (ClaudeSwitchError, OSError) as exc:
                raise ClaudeDesktopError(f"Could not move {profile.name}'s files to the Trash ({_reason(exc)}). "
                                         "Its Claude Code sign-in was already removed. Choose Remove again to finish.") from exc
            warnings = _remove_shortcuts(store, profile)
            try:
                store.save([p for p in rows if p.id != profile.id])
            except (ClaudeSwitchError, OSError) as exc:
                done = ("Its files are in the Trash and its Claude Code sign-in was removed."
                        if trashed else "Its Claude Code sign-in was removed.")
                message = f"Could not finish removing {profile.name} ({_reason(exc)}). {done} Choose Remove again to finish."
                raise ClaudeDesktopError("\n\n".join([message, *warnings])) from exc
        finally:
            launch.release()
        # The profile is already removed; a lock file left behind is harmless.
        with suppress(OSError):
            (store.root / f"launch-{profile.id}.lock").unlink(missing_ok=True)
    return {"state": "removed", "profile": asdict(profile), "trashed": trashed, "warnings": warnings}


def _reason(exc: Exception) -> str:
    """Why ``exc`` happened, for a message that wraps it in parentheses and ends with its own period."""
    reason = exc.reason if isinstance(exc, TrashError) else getattr(exc, "strerror", None) or str(exc)
    return reason.rstrip(".")


def _trash_folder(store: DesktopProfiles, profile: Profile) -> bool:
    """Move ``<root>/<id>`` to the Trash as ``Claude profile <name>``, by way
    of ``<root>/.remove-<id>``. Whatever an interrupted Remove left in that
    folder is this profile's and goes to the Trash first. Returns whether
    anything went to the Trash.
    """
    folder = store.root / profile.id
    staging = store.root / f".remove-{profile.id}"
    trashed = False
    if not plain(staging, directory=True):
        if not os.path.lexists(folder):
            return False
        staging.mkdir(mode=0o700)
    try:
        for leftover in sorted(staging.iterdir()):
            fsutil.move_to_trash(leftover)
            trashed = True
        if os.path.lexists(folder):
            named = staging / f"Claude profile {file_label(profile.name)}"
            os.rename(folder, named)
            try:
                fsutil.move_to_trash(named)
            except TrashError:
                # If it can't go back, it stays in staging for the next Remove.
                with suppress(OSError):
                    os.rename(named, folder)
                raise
            trashed = True
    finally:
        with suppress(OSError):
            staging.rmdir()
    return trashed


def _remove_shortcuts(store: DesktopProfiles, profile: Profile) -> list[str]:
    """Delete the profile's launchers in the standard folder and every Dock tile with its bundle ID."""
    warnings = []
    try:
        folder = shortcut_folder()
        for shortcut in owned_launchers(folder) if folder else []:
            if (shortcut.profile_id, shortcut.root) == (profile.id, store.root):
                shutil.rmtree(shortcut.path)
    except OSError as exc:
        log_failure(_LOG_AREA, "launcher_not_deleted", exc)
        warnings.append(SHORTCUT_WARNING)
    bundle_id = BUNDLE_PREFIX + profile.id
    try:
        dock = NativeDock()
        state = unpin(dock, lambda row: tile_bundle(row) == bundle_id,
                      store.root / "dock-backups" / f"{uuid.uuid4().hex}.plist")
        if state == "unpinned":
            dock.refresh()
    except Exception as exc:
        # Native Dock access can fail in any way; the tile is dragged off by hand.
        log_failure(_LOG_AREA, "dock_tile_not_removed", exc)
        state = "failed"
    if state in ("managed", "failed"):
        warnings.append(DOCK_WARNING)
    return warnings
