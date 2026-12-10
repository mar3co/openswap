"""Removing an archived Claude Desktop profile, with the Keychain, Trash, Dock and processes faked."""

import copy
import json
import os
import plistlib
import shutil
import uuid
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from openswap import attention, fsutil, macos_keychain
from openswap import claude_desktop as cd
from openswap import claude_desktop_menu as ui
from openswap import claude_desktop_remove as cr
from openswap.claude_desktop_update import UpdateJournal
from openswap.exceptions import LockError, TrashError
from openswap.menubar_display import desktop_profile_actions
from openswap.models import Platform
from openswap.session import keychain_service_name
from openswap.settings import write_attention_settings
from tests.test_claude_desktop import Item
from tests.test_uninstall import FakeDock, launcher

REMOVED = "Work's files are in the Trash."


def pinned(bundle_id, guid):
    return {"GUID": guid, "tile-type": "file-tile", "tile-data": {"bundle-identifier": bundle_id}}


@pytest.fixture
def mac(tmp_path, monkeypatch, block_real_keychain):
    """An archived Work beside an active Personal, each with a Code login, a launcher and a Dock tile."""
    monkeypatch.setattr(Platform, "detect", classmethod(lambda cls: Platform.MACOS))
    root = tmp_path / "Desktop Profiles"
    monkeypatch.setattr(cd, "default_root", lambda: root)
    store = cd.DesktopProfiles()
    work, other = store.add("Work"), store.add("Personal")
    work = store.update(work.id, archived=True)
    (store.paths(work)[0] / "conversation").write_text("kept")
    (store.paths(other)[0] / "conversation").write_text("other")
    store.lock(f"launch-{work.id}.lock")  # left behind by an earlier open
    account = macos_keychain.keychain_account_name()
    item = (keychain_service_name(store.paths(work)[1]), account)
    keychain = block_real_keychain
    keychain.data.update({item: "work login", (keychain_service_name(store.paths(other)[1]), account): "personal login",
                          ("Claude Safe Storage", "Claude Key"): "shared key", ("Claude Code-credentials", account): "active login"})
    trash = tmp_path / "Trash"
    trash.mkdir()
    moved = Mock(side_effect=lambda path: shutil.move(str(path), str(trash / path.name)))
    monkeypatch.setattr(fsutil, "move_to_trash", moved)
    folder = Path.home() / "Applications" / "OpenSwap Profiles"
    launchers = {"work": launcher(folder, "Work", work.id, store.root),
                 "personal": launcher(folder, "Personal", other.id, store.root),
                 "other store": launcher(folder, "Work elsewhere", work.id, tmp_path / "another store")}
    bundle = f"com.opensoft.openswap.claude-profile.{work.id}"
    dock = FakeDock([pinned("com.anthropic.claudefordesktop", 1), pinned(bundle, 2),
                     pinned(f"com.opensoft.openswap.claude-profile.{other.id}", 3), pinned(bundle, 4)])
    monkeypatch.setattr(cr, "NativeDock", lambda: dock)
    app = cd.ClaudeDesktopApp(tmp_path / "Claude.app", platform="darwin",
                              run=Mock(return_value=SimpleNamespace(returncode=0, stdout="", stderr="")))
    monkeypatch.setattr(cd, "ClaudeDesktopApp", lambda: app)
    monkeypatch.setattr(ui.threading, "Thread", lambda **kw: SimpleNamespace(start=kw["target"]))
    menu = ui.ClaudeDesktopMenu(store=store, prompt=Mock(), show_error=Mock(), show_status=Mock(), changed=Mock(),
                                notify=Mock(), confirm=Mock(return_value=1), app_factory=lambda: app,
                                monitor=Mock(statuses={}))
    return SimpleNamespace(store=store, work=work, other=other, keychain=keychain, item=item, trash=trash, moved=moved,
                           folder=folder, launchers=launchers, dock=dock, app=app, menu=menu)


def state(m):
    """Everything Remove may change, for asserting that nothing did."""
    return (m.store.registry.read_bytes(),
            sorted(str(p.relative_to(m.store.root)) for p in m.store.root.rglob("*")),
            dict(m.keychain.data), copy.deepcopy(m.dock.apps), sorted(p.name for p in m.folder.iterdir()),
            sorted(p.name for p in m.trash.iterdir()))


def remove(m):
    return cr.remove_profile(m.store, m.work.id, app=m.app)


def fail_once(real, error):
    """``real``, raising ``error`` the first time it is called."""
    calls = []

    def call(*args):
        calls.append(args)
        if len(calls) == 1:
            raise error
        return real(*args)

    return call


@pytest.mark.parametrize("login", ["signed in", "never signed in"])
def test_removal_trashes_the_folder_under_its_name_and_takes_only_its_own_login_launcher_and_tiles(mac, login):
    m = mac
    if login == "never signed in":
        del m.keychain.data[m.item]
    keychain = {k: v for k, v in m.keychain.data.items() if k != m.item}
    # Another profile being open never blocks removing this one.
    m.app.run.return_value.stdout = f"42 {m.app.binary} --user-data-dir={m.store.paths(m.other)[0]}\n"
    before = copy.deepcopy(m.dock.apps)
    assert remove(m) == {"state": "removed", "profile": asdict(m.work), "trashed": True, "warnings": []}
    assert [p.id for p in m.store.list(include_archived=True)] == [m.other.id]
    assert (m.trash / "Claude profile Work" / "desktop" / "conversation").read_text() == "kept"
    assert (m.trash / "Claude profile Work" / "code").is_dir()
    assert sorted(p.name for p in m.store.root.iterdir()) == sorted(
        [m.other.id, "profiles.json", "profiles.lock", "dock-backups"])
    assert (m.store.paths(m.other)[0] / "conversation").read_text() == "other"
    assert m.keychain.data == keychain
    assert not m.launchers["work"].exists()
    assert m.launchers["personal"].is_dir() and m.launchers["other store"].is_dir()
    assert m.dock.apps == [before[0], before[2]]
    m.dock.refresh.assert_called_once()
    [backup] = (m.store.root / "dock-backups").iterdir()
    assert plistlib.loads(backup.read_bytes())["persistent-apps"] == before


@pytest.mark.skipif(os.name != "posix", reason="the worker and its hooks are POSIX-only")
def test_session_notice_hooks_never_recreate_a_removed_profiles_folder(mac, tmp_path, monkeypatch):
    m = mac
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(attention, "program", lambda: "/Applications/OpenSwap.app/Contents/MacOS/openswap")
    backups = tmp_path / "backups"
    hooks = m.store.paths(m.work)[1] / "settings.json"
    attention.apply(backups, True)
    assert hooks.is_file()  # installed while archived, and recorded for a later removal
    remove(m)
    write_attention_settings(backups, notices=True)
    attention.reconcile(backups)
    attention.apply(backups, False)
    assert not (m.store.root / m.work.id).exists()


@pytest.mark.parametrize("case", ["active", "default archived", "default active"])
def test_only_an_archived_profile_other_than_default_is_offered_or_removed(mac, case, capsys):
    m = mac
    if case.startswith("default"):
        m.store.default_desktop.mkdir(parents=True)
        (m.store.default_desktop / "config.json").write_text("Claude's own")
        default = m.store.ensure_default()
        if case == "default archived":
            m.store.update(default.id, archived=True)
        name, message = "Default", "Default is Claude's own profile. It can only be archived."
    else:
        m.store.update(m.work.id, archived=False)
        name, message = "Work", "Archive Work first."
    before = state(m)
    assert cd.main(["remove", name, "--yes"]) == 1
    assert capsys.readouterr().err.strip() == message
    assert state(m) == before and m.moved.call_count == 0
    if case.startswith("default"):
        assert (m.store.default_desktop / "config.json").read_text() == "Claude's own"
    menu = m.menu.menu(SimpleNamespace(MenuItem=Item))
    rows = [row for item in menu.children for row in [item, *item.children] if row.title == f"Profile: {name}"]
    assert rows and not any(child.title == "Remove…" for row in rows for child in row.children)
    item = next(p for p in m.menu.settings_state()["items"] if p["name"] == name)
    assert "remove" not in [action for _, action in desktop_profile_actions(item)]


@pytest.mark.parametrize("check", ["running", "ps fails", "folder in use", "still launching"])
def test_an_open_or_unconfirmed_profile_is_refused_and_nothing_changes(mac, monkeypatch, check):
    m = mac
    desktop = m.store.paths(m.work)[0]
    if check == "running":
        m.app.run.return_value.stdout = f"42 {m.app.binary} --user-data-dir={desktop}\n"
    if check == "ps fails":
        m.app.run.side_effect = OSError("ps unavailable")
    if check == "folder in use":
        m.app.run.return_value.stdout = f"42 /Other/Claude --user-data-dir={desktop}\n"
    if check == "still launching":
        monkeypatch.setattr(cr, "LAUNCH_LOCK_TIMEOUT", 0.1)
        launching = m.store.lock(f"launch-{m.work.id}.lock")
        assert launching.acquire()
    before = state(m)
    m.menu.perform("remove", m.work.id)
    m.menu.poll()
    m.menu.show_error.assert_called_once_with(
        "Quit Claude Work first, then remove it." if check == "running"
        else "Could not confirm Claude Work is closed. Quit it, then try again.")
    m.menu.notify.assert_not_called()
    assert state(m) == before and not m.menu.busy
    if check == "still launching":
        launching.release()


@pytest.mark.parametrize("failure", ["locked", "denied", "timed out", "security missing"])
def test_a_keychain_that_cannot_confirm_the_delete_leaves_everything(mac, monkeypatch, failure):
    m = mac

    def delete_password(service, account):
        if failure == "security missing":
            raise FileNotFoundError("/usr/bin/security")
        raise macos_keychain.KeychainError(f"security delete-generic-password {failure}")

    monkeypatch.setattr(macos_keychain, "delete_password", delete_password)
    before = state(m)
    with pytest.raises(cd.ClaudeDesktopError) as caught:
        remove(m)
    assert str(caught.value) == ("Could not remove Work's Claude Code sign-in from the Keychain, so nothing was removed. "
                                 "Unlock the Keychain and try again.")
    assert state(m) == before and m.moved.call_count == 0


@pytest.mark.parametrize("failure", ["trash refused", "rename failed"])
def test_a_folder_the_trash_refuses_stays_with_its_row_and_remove_again_finishes(mac, monkeypatch, failure):
    m = mac
    if failure == "trash refused":
        def refuse(path):
            raise TrashError(path, "Operation not permitted.")

        m.moved.side_effect = refuse
    else:
        monkeypatch.setattr(cr.os, "rename", fail_once(os.rename, PermissionError(1, "Operation not permitted")))
    before = state(m)
    with pytest.raises(cd.ClaudeDesktopError) as caught:
        remove(m)
    assert str(caught.value) == ("Could not move Work's files to the Trash (Operation not permitted). "
                                 "Its Claude Code sign-in was already removed. Choose Remove again to finish.")
    after = state(m)
    assert m.item not in m.keychain.data and after[2] == {k: v for k, v in before[2].items() if k != m.item}
    assert after[:2] + after[3:] == before[:2] + before[3:]
    assert m.store.get(m.work.id, include_archived=True).archived
    assert (m.store.paths(m.work)[0] / "conversation").read_text() == "kept"
    m.moved.side_effect = lambda path: shutil.move(str(path), str(m.trash / path.name))
    assert remove(m)["warnings"] == []
    assert (m.trash / "Claude profile Work" / "desktop" / "conversation").read_text() == "kept"
    assert [p.id for p in m.store.list(include_archived=True)] == [m.other.id]


@pytest.mark.parametrize("folder, error, reason", [
    ("moved now", OSError(28, "No space left on device"), "No space left on device"),
    ("already gone", cd.ClaudeDesktopError("A Claude Desktop profile path is not a plain file or directory."),
     "A Claude Desktop profile path is not a plain file or directory"),
])
def test_a_registry_that_cannot_be_saved_says_what_was_done_and_remove_again_finishes(mac, monkeypatch, folder,
                                                                                        error, reason):
    m = mac
    if folder == "already gone":
        shutil.rmtree(m.store.root / m.work.id)  # an earlier Remove moved it, or the owner deleted it
    monkeypatch.setattr(m.store, "save", fail_once(m.store.save, error))
    with pytest.raises(cd.ClaudeDesktopError) as caught:
        remove(m)
    assert str(caught.value) == (
        f"Could not finish removing Work ({reason}). "
        + ("Its files are in the Trash and its Claude Code sign-in was removed. "
           if folder == "moved now" else "Its Claude Code sign-in was removed. ")
        + "Choose Remove again to finish.")
    assert (m.trash / "Claude profile Work").is_dir() is (folder == "moved now")
    assert m.item not in m.keychain.data and not (m.store.root / m.work.id).exists()
    assert m.store.get(m.work.id, include_archived=True).archived
    assert not m.launchers["work"].exists() and len(m.dock.apps) == 2
    assert remove(m) == {"state": "removed", "profile": asdict(m.work), "trashed": False, "warnings": []}
    assert m.moved.call_count == (1 if folder == "moved now" else 0)
    assert [p.id for p in m.store.list(include_archived=True)] == [m.other.id]


@pytest.mark.parametrize("trouble, warning", [("launcher", cr.SHORTCUT_WARNING), ("refresh", cr.DOCK_WARNING)])
def test_a_registry_that_cannot_be_saved_keeps_the_shortcut_and_dock_warnings(mac, monkeypatch, trouble, warning):
    m = mac
    if trouble == "launcher":
        monkeypatch.setattr(cr.shutil, "rmtree", Mock(side_effect=PermissionError(1, "Operation not permitted")))
    else:
        m.dock.refresh.side_effect = cd.ClaudeDesktopError("Reopen the Dock")
    monkeypatch.setattr(m.store, "save", fail_once(m.store.save, OSError(28, "No space left on device")))
    with pytest.raises(cd.ClaudeDesktopError) as caught:
        remove(m)
    assert str(caught.value) == (
        "Could not finish removing Work (No space left on device). Its files are in the Trash and its Claude Code "
        f"sign-in was removed. Choose Remove again to finish.\n\n{warning}")
    assert m.store.get(m.work.id, include_archived=True).archived


@pytest.mark.parametrize("stage", ["Dock", "registry"])
def test_a_remove_killed_before_its_row_goes_is_finished_by_remove_again(mac, monkeypatch, stage):
    m = mac
    if stage == "Dock":
        m.dock.write = fail_once(m.dock.write, SystemExit())
    else:
        monkeypatch.setattr(m.store, "save", fail_once(m.store.save, SystemExit()))
    with pytest.raises(SystemExit):
        remove(m)
    assert m.store.get(m.work.id, include_archived=True).archived
    assert (m.trash / "Claude profile Work").is_dir() and not m.launchers["work"].exists()
    assert len(m.dock.apps) == (4 if stage == "Dock" else 2)
    assert remove(m)["warnings"] == []
    assert [p.id for p in m.store.list(include_archived=True)] == [m.other.id]
    assert len(m.dock.apps) == 2 and m.moved.call_count == 1


@pytest.mark.parametrize("where", ["menu", "menu with a warning", "terminal"])
def test_with_nothing_to_move_removal_makes_no_trash_claim(mac, capsys, where):
    m = mac
    shutil.rmtree(m.store.root / m.work.id)  # the owner deleted it
    if where == "menu with a warning":
        m.dock.managed.return_value = True
    if where == "terminal":
        assert cd.main(["remove", "Work", "--yes"]) == 0
        assert capsys.readouterr().out.splitlines() == ["Profile removed."]
    else:
        m.menu.perform("remove", m.work.id)
        m.menu.poll()
        if where == "menu":
            m.menu.notify.assert_called_once_with("Profile removed", "Work was removed.")
        else:
            m.menu.show_status.assert_called_once_with(f"Work was removed.\n\n{cr.DOCK_WARNING}")
            m.menu.notify.assert_not_called()
    assert m.moved.call_count == 0 and m.store.list(include_archived=True) == [m.other]


@pytest.mark.parametrize("interruption", ["killed before the Trash", "Trash refused and the folder can't go back"])
def test_files_left_midway_go_to_the_trash_on_the_next_remove(mac, monkeypatch, interruption):
    m = mac
    other = m.store.root / f".remove-{m.other.id}" / "Claude profile Personal"
    other.mkdir(parents=True)  # another profile's leftover
    if interruption == "killed before the Trash":
        m.moved.side_effect = SystemExit
        with pytest.raises(SystemExit):
            remove(m)
    else:
        rename, renames = os.rename, []

        def no_way_back(source, target):
            renames.append(target)
            if len(renames) == 2:
                raise PermissionError(1, "Operation not permitted")
            rename(source, target)

        def refuse(path):
            raise TrashError(path, "The volume is read-only")

        monkeypatch.setattr(cr.os, "rename", no_way_back)
        m.moved.side_effect = refuse
        with pytest.raises(cd.ClaudeDesktopError) as caught:
            remove(m)
        assert str(caught.value) == ("Could not move Work's files to the Trash (The volume is read-only). "
                                     "Its Claude Code sign-in was already removed. Choose Remove again to finish.")
        # The Trash still refuses: nothing is lost and a later Remove tries again.
        with pytest.raises(cd.ClaudeDesktopError, match="The volume is read-only"):
            remove(m)
    left = m.store.root / f".remove-{m.work.id}" / "Claude profile Work"
    assert (left / "desktop" / "conversation").read_text() == "kept"
    assert not (m.store.root / m.work.id).exists()
    assert m.store.get(m.work.id, include_archived=True).archived
    m.moved.side_effect = lambda path: shutil.move(str(path), str(m.trash / path.name))
    assert remove(m)["warnings"] == []
    assert (m.trash / "Claude profile Work" / "desktop" / "conversation").read_text() == "kept"
    assert not (m.store.root / f".remove-{m.work.id}").exists()
    assert [p.id for p in m.store.list(include_archived=True)] == [m.other.id]
    assert other.is_dir() and sorted(p.name for p in m.trash.iterdir()) == ["Claude profile Work"]


@pytest.mark.parametrize("trouble, warnings", [
    ("launcher", [cr.SHORTCUT_WARNING]),
    ("managed", [cr.DOCK_WARNING]),
    ("managed, nothing pinned", []),
    ("write", [cr.DOCK_WARNING]),
    ("changed", [cr.DOCK_WARNING]),
    ("refresh", [cr.DOCK_WARNING]),
    ("no AppKit", [cr.DOCK_WARNING]),
])
def test_shortcut_and_dock_trouble_still_removes_the_profile_and_says_what_to_do(mac, monkeypatch, trouble, warnings):
    m = mac
    if trouble == "launcher":
        monkeypatch.setattr(cr.shutil, "rmtree", Mock(side_effect=PermissionError(1, "Operation not permitted")))
    if trouble.startswith("managed"):
        m.dock.managed.return_value = True
    if trouble == "managed, nothing pinned":
        m.dock.apps = [m.dock.apps[0], m.dock.apps[2]]
    if trouble == "write":
        m.dock.write = Mock()  # the Dock doesn't keep the change
    if trouble == "changed":
        snapshots = iter([copy.deepcopy(m.dock.apps), []])
        m.dock.snapshot = lambda: next(snapshots)
    if trouble == "refresh":
        m.dock.refresh.side_effect = cd.ClaudeDesktopError("Reopen the Dock")
    if trouble == "no AppKit":
        monkeypatch.setattr(cr, "NativeDock", Mock(side_effect=ImportError("No module named Foundation")))
    before = copy.deepcopy(m.dock.apps)
    m.menu.perform("remove", m.work.id)
    m.menu.poll()
    m.menu.show_error.assert_not_called()
    if warnings:
        m.menu.show_status.assert_called_once_with("\n\n".join([f"Profile removed. {REMOVED}", *warnings]))
        m.menu.notify.assert_not_called()
    else:
        m.menu.notify.assert_called_once_with("Profile removed", REMOVED)
    assert [p.id for p in m.store.list(include_archived=True)] == [m.other.id]
    assert (m.trash / "Claude profile Work").is_dir()
    assert m.launchers["work"].exists() is (trouble == "launcher")
    if trouble in ("write", "changed", "refresh"):
        [backup] = (m.store.root / "dock-backups").iterdir()
        assert plistlib.loads(backup.read_bytes())["persistent-apps"] == before
    if trouble.startswith("managed"):
        assert m.dock.apps == before and not (m.store.root / "dock-backups").exists()


def test_menu_offers_remove_under_archived_profiles_and_cancel_is_the_default(mac):
    m = mac
    archived = m.menu.menu(SimpleNamespace(MenuItem=Item)).children[-1]
    [row] = archived.children
    assert [child.title for child in row.children[:2]] == ["Restore profile", "Remove…"]
    item = next(p for p in m.menu.settings_state()["items"] if p["id"] == m.work.id)
    assert desktop_profile_actions(item) == [("Remove…", "remove")]
    m.menu.confirm.return_value = 0
    before = state(m)
    row.children[1].callback(None)
    m.menu.confirm.assert_called_once_with(
        title="Remove Work?",
        message="Moves its conversations and files to the Trash, deletes its Claude Code sign-in on this Mac, and "
                "removes its shortcut and Dock icon. You can't restore it in OpenSwap afterward. "
                "Your saved Claude Code account stays.",
        ok="Move to Trash", cancel="Cancel", destructive=True)
    assert state(m) == before and not m.menu.busy
    m.menu.confirm.return_value = 1
    row.children[1].callback(None)
    m.menu.poll()
    m.menu.notify.assert_called_once_with("Profile removed", REMOVED)
    assert not m.menu.busy and m.store.list(include_archived=True) == [m.other]


@pytest.mark.parametrize("answer", ["y", "n", "", None])
def test_cli_asks_in_a_terminal_and_only_yes_removes(mac, monkeypatch, capsys, answer):
    m = mac
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    asked = []

    def ask(prompt):
        asked.append(prompt)
        if answer is None:
            raise EOFError
        return answer

    monkeypatch.setattr("builtins.input", ask)
    before = state(m)
    assert cd.main(["remove", "Work"]) == (0 if answer == "y" else 1)
    assert asked == ["Move Work's files to the Trash? [y/N] "]
    if answer == "y":
        assert capsys.readouterr().out.splitlines() == [f"Profile removed. {REMOVED}"]
        assert m.store.list(include_archived=True) == [m.other]
    else:
        assert capsys.readouterr().out.strip() == "Canceled."
        assert state(m) == before


def test_cli_needs_yes_for_json_or_outside_a_terminal(mac, monkeypatch, capsys):
    m = mac
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("asked")))
    before = state(m)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert cd.main(["remove", "Work", "--json"]) == 1
    assert json.loads(capsys.readouterr().out) == {"ok": False, "error": "Pass --yes to confirm."}
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cd.main(["remove", "Work"]) == 1
    assert capsys.readouterr().err.strip() == "Pass --yes to confirm."
    assert state(m) == before
    m.dock.managed.return_value = True
    assert cd.main(["remove", m.work.id, "--yes", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == {"ok": True, "state": "removed", "profile": asdict(m.work), "trashed": True,
                    "warnings": [cr.DOCK_WARNING]}
    assert m.store.list(include_archived=True) == [m.other]


@pytest.mark.parametrize("record", ["waiting", "unreadable"])
def test_a_pending_claude_update_refuses_removal(mac, capsys, record):
    m = mac
    journal = UpdateJournal()
    if record == "waiting":
        journal.write({"schema": 1, "id": uuid.uuid4().hex, "root": str(m.store.root), "before": "1.0.0",
                       "target": "1.0.1", "profiles": [m.other.id], "docked": [], "restored": [], "phase": "waiting"})
    else:
        journal.path.write_text("{")
        journal.path.chmod(0o600)
    before = state(m)
    assert cd.main(["remove", "Work", "--yes"]) == 1
    assert capsys.readouterr().err.strip() == (
        "Finish or cancel the Claude update first." if record == "waiting"
        else "Claude update recovery data is unreadable. Choose Cancel update in OpenSwap to unblock profiles.")
    m.menu.perform("remove", m.work.id)
    m.menu.show_error.assert_called_once_with("Choose Resume update or Cancel update before managing Claude profiles.")
    m.menu.confirm.assert_not_called()
    assert state(m) == before


def test_restore_and_remove_never_leave_a_restored_profile_without_its_folder(mac):
    m = mac
    m.store.update(m.work.id, archived=False)
    with pytest.raises(cd.ClaudeDesktopError, match="^Archive Work first.$"):
        remove(m)
    assert m.store.get(m.work.id).archived is False and (m.store.root / m.work.id).is_dir()
    m.store.update(m.work.id, archived=True)
    restore = []

    def trash(path):
        # Restore arrives while Remove is working: it waits on the registry and gives up.
        with pytest.raises(LockError):
            m.store.update(m.work.id, archived=False)
        restore.append(True)
        shutil.move(str(path), str(m.trash / path.name))

    m.moved.side_effect = trash
    remove(m)
    assert restore == [True]
    with pytest.raises(cd.ClaudeDesktopError, match="not found"):
        m.store.update(m.work.id, archived=False)
