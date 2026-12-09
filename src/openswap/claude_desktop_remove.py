"""Remove an archived Claude Desktop profile from this Mac.

Its folder goes to the Trash, its Claude Code login leaves the Keychain, and
its row, launcher and Dock tile go. The shared ``Claude Safe Storage`` item,
Default's folder and the saved Claude Code accounts are never touched.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

from openswap import fsutil
from openswap.claude_desktop import LAUNCH_LOCK_TIMEOUT, ClaudeDesktopError, DesktopProfiles, Profile
from openswap.claude_desktop_dock import BUNDLE_PREFIX, NativeDock, owned_launchers, shortcut_folder, tile_bundle, unpin
from openswap.claude_desktop_shortcut import file_label
from openswap.claude_desktop_update import UpdateJournal
from openswap.exceptions import TrashError
from openswap.macos_keychain import KEYCHAIN_ERRORS
from openswap.session import delete_macos_keychain_entry

SHORTCUT_WARNING = "Delete its shortcut in Applications › OpenSwap Profiles."
DOCK_WARNING = "Drag its icon off the Dock."


def check_removable(profile: Profile) -> None:
    """Refuse Default, whose folder is Claude's own, and a profile that is not archived."""
    if profile.kind == "default":
        raise ClaudeDesktopError(f"{profile.name} is Claude's own profile. It can only be archived.")
    if not profile.archived:
        raise ClaudeDesktopError(f"Archive {profile.name} first.")


def remove_profile(store: DesktopProfiles, identifier: str, *, app, dock=None) -> dict:
    """Remove an archived profile, deciding on its row as it is under the registry lock.

    Nothing changes until its Claude is confirmed closed and its Code login is
    confirmed gone from the Keychain. A folder the Trash refuses is put back
    and keeps its row; a registry that can't be saved after the folder went
    keeps it too. Either way, Remove again finishes. Launcher and Dock
    trouble only adds a warning to the result.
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
                _trash_folder(store, profile)
            except (TrashError, OSError) as exc:
                reason = exc.reason if isinstance(exc, TrashError) else exc.strerror or str(exc)
                raise ClaudeDesktopError(f"Could not move {profile.name}'s files to the Trash ({reason}). "
                                         "Its Claude Code sign-in was already removed. Choose Remove again to finish.") from exc
            store.save([p for p in rows if p.id != profile.id])
        finally:
            launch.release()
        # The profile is already removed; a lock file left behind is harmless.
        with suppress(OSError):
            (store.root / f"launch-{profile.id}.lock").unlink(missing_ok=True)
    return {"state": "removed", "profile": asdict(profile), "warnings": _remove_shortcuts(store, profile, dock)}


def _trash_folder(store: DesktopProfiles, profile: Profile) -> None:
    """Move ``<root>/<id>`` to the Trash as ``Claude profile <name>``; a folder already gone is fine."""
    folder = store.root / profile.id
    if not os.path.lexists(folder):
        return
    staging = Path(tempfile.mkdtemp(prefix=".remove-", dir=store.root))
    named = staging / f"Claude profile {file_label(profile.name)}"
    try:
        os.rename(folder, named)
        try:
            fsutil.move_to_trash(named)
        except TrashError:
            os.rename(named, folder)
            raise
    finally:
        with suppress(OSError):
            staging.rmdir()


def _remove_shortcuts(store: DesktopProfiles, profile: Profile, dock) -> list[str]:
    """Delete the profile's launchers in the standard folder and every Dock tile with its bundle ID."""
    warnings = []
    try:
        folder = shortcut_folder()
        for shortcut in owned_launchers(folder) if folder else []:
            if (shortcut.profile_id, shortcut.root) == (profile.id, store.root):
                shutil.rmtree(shortcut.path)
    except OSError:
        warnings.append(SHORTCUT_WARNING)
    bundle_id = BUNDLE_PREFIX + profile.id
    try:
        dock = dock or NativeDock()
        state = unpin(dock, lambda row: tile_bundle(row) == bundle_id,
                      store.root / "dock-backups" / f"{uuid.uuid4().hex}.plist")
        if state == "unpinned":
            dock.refresh()
    except Exception:
        state = "failed"  # native Dock access can fail in any way; the tile is dragged off by hand
    if state in ("managed", "failed"):
        warnings.append(DOCK_WARNING)
    return warnings
