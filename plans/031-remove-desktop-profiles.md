# OpenSwap feature plan: remove an archived Claude Desktop profile

Status: DONE 2026-12-09 in mar3co/openswap#292; the manual Mac check is
still open. Accepted 2026-12-09 by the owner, with its stated defaults and
its copy. The owner's rulings R1–R4, the defaults stated below and progress are
in
[031-remove-desktop-profiles-record.md](031-remove-desktop-profiles-record.md).
Builds on Claude Desktop profiles (PR #144) and its reviews (plans 023, 024).

## Problem

A Claude Desktop profile can only be archived. Archiving hides it and turns
off its shortcuts, but keeps everything: its folder (conversations, the Claude
app's sign-in, its Claude Code folder), its Claude Code login in the Keychain,
its row in `profiles.json`, its launcher and its Dock tile. The docs tell the
owner to delete the folder by hand ("Storage, recovery, and removal" in
`docs/claude-desktop-profiles.md`). Doing that leaves the rest behind,
including a live Claude Code login in the Keychain that nothing can find any
more, because the item's name is a hash of the folder's path.

## What exists to build on

- **The store** (`claude_desktop.py`, `DesktopProfiles`). `profiles.json`
  version 6; `paths(profile)` gives `<root>/<id>/desktop` and
  `<root>/<id>/code`. Default (`kind == "default"`) points at Claude's own
  folder and has no folder in the store, and `ensure_default()` adds its row
  back whenever it is missing. The registry lock is `profiles.lock` (0.5 s);
  each profile also has `launch-<id>.lock`.
- **Archiving already turns a profile off.** `get()` without
  `include_archived` refuses it, so open, `create_shortcut`,
  `install_shortcuts`, sign-in link delivery (`claude_desktop_links`),
  account detection (`claude_desktop_monitor`) and Code setup all skip it.
  That is why Remove starts from an archived profile (R1).
- **The running check.** `ClaudeDesktopApp.running(app.launch_argv(desktop,
  code), desktop)` returns a PID or None and raises when it can't tell. It is
  the check behind Running / Not running / Could not confirm.
- **The Code login.** Claude Code keeps each profile's login in a generic
  password named `Claude Code-credentials-<hash of the Code folder path>`
  (`session.keychain_service_name`).
  `session.delete_macos_keychain_entry(dir, strict=True)` deletes it, treats
  an absent item as success, and raises when the Keychain can't confirm
  (locked, denied, timed out). The cleanup of scratch logins already uses it
  (`claude_desktop_code.delete_login_keychain_item`). Checked on the owner's
  Mac on 2026-12-08: signed-in profiles each have such an item, and every
  profile, Default included, shares one `Claude Safe Storage` item (account
  `Claude Key`) that encrypts the Claude app's data. Remove never touches that
  shared item.
- **The Trash.** `widget_install._move_to_trash(path)` (NSFileManager
  `trashItemAtURL`; a missing path is fine).
- **Launchers and the Dock.** Launchers live in `~/Applications/OpenSwap
  Profiles` (`claude_desktop_shortcut.shortcut_directory`), each marked with
  its profile ID and store root (`claude_desktop_dock.owned_bundle`). A Dock
  tile carries the launcher's bundle ID
  `com.opensoft.openswap.claude-profile.<id>`. Uninstall already deletes owned
  launchers and takes their tiles off the Dock after a backup
  (`uninstall._remove_profile_launchers`, `uninstall._unpin`).
- **The menus.** The menu bar menu (`claude_desktop_menu.py`) shows
  Archived profiles › Profile: <name> › Restore profile. In the popover
  (`menubar_panel.py`), an archived row has a Restore button and no actions
  menu. Actions go through `ClaudeDesktopMenu.perform`, which checks them
  against an allow-list and refuses while a Claude update is pending.
  `confirm(..., destructive=True)` exists (`menubar.py`). The help copy is
  in `menubar_display.claude_desktop_settings_rows` ("Archiving: …").
- **The CLI.** `openswap claude-desktop` (`claude_desktop.main`) has list,
  check, path, add, open, rename, archive, restore and shortcut.
- **Session notice hooks.** `attention.config_homes` lists every profile's
  Code folder from the registry. A recorded hooks file that no longer exists
  leaves the record on the next sweep (`attention._remove_recorded`).
- **Plan 024 ledger item L1-m1.** `DesktopCodeConnector._notes` is never
  pruned for deleted profiles. Nothing deleted profiles before; Remove does,
  so this task fixes it.

## Owner decisions (2026-12-08)

- **R1.** Remove sits under Archived profiles, beside Restore. A profile is
  archived first. The Archive dialog says it can be removed later.
- **R2.** The profile's folder goes to the Trash, so a conversation can still
  be recovered until the Trash is emptied. Its Claude Code login is deleted
  from the Keychain right away.
- **R3.** If that profile's Claude is open, or can't be confirmed closed,
  Remove refuses and asks the owner to quit it first. OpenSwap doesn't quit
  it.
- **R4.** The Claude Code account OpenSwap saved for switching stays.

## Defaults in this plan (stated, not asked)

- **Default can't be removed.** Its data is Claude's own folder, which
  OpenSwap never deletes, and `ensure_default()` would add its row back on
  the next start anyway. It can still be archived.
- **CLI.** `openswap claude-desktop remove <profile>` works on archived
  profiles only. In a terminal it asks "Move <name>'s files to the Trash?
  [y/N]"; `--yes` skips the question; `--json` without `--yes` refuses.
- **Name in the Trash.** The folder lands in the Trash as `Claude profile
  <name>` (the name made safe for a filename, as launcher names are), not as
  a 32-character ID. Finder adds its own suffix when the name is taken.
- **Launchers outside the standard folder** (made with `shortcut
  --directory`) stay where they are; clicking one says the profile wasn't
  found. Every Dock tile for the profile goes, wherever its launcher is
  (matched by bundle ID).
- **The confirmation's default button is Cancel**, so pressing Return does
  nothing destructive.

## Copy for the owner to approve

- **Archive dialog**, message: "Keeps sign-ins, data and open windows.
  Shortcuts are disabled until you restore this profile. You can remove it
  for good later from Archived profiles."
- **Menu item:** "Remove…". In the menu bar menu it comes after Restore
  profile under Archived profiles › Profile: <name>. In the popover, an
  archived row gets the same ••• button active rows have, with Remove… in
  it.
- **Confirmation:** title "Remove <name>?". Message: "Moves its
  conversations and files to the Trash, deletes its Claude Code sign-in on
  this Mac, and removes its shortcut and Dock icon. You can't restore it in
  OpenSwap afterward. Your saved Claude Code account stays." Buttons: "Move
  to Trash" (destructive) and "Cancel" (default).
- **Refused because it's open:** "Quit Claude <name> first, then remove it."
- **Refused because the check couldn't tell:** "Could not confirm Claude
  <name> is closed. Quit it, then try again."
- **Keychain refused:** "Could not remove <name>'s Claude Code sign-in from
  the Keychain, so nothing was removed. Unlock the Keychain and try again."
- **Trash failed:** "Could not move <name>'s files to the Trash (<reason>).
  Its Claude Code sign-in was already removed. Choose Remove again to
  finish."
- **Done** (notification): title "Profile removed", body "<name>'s files are
  in the Trash." If the launcher or the Dock tile couldn't be removed, the
  body adds "Delete its shortcut in Applications › OpenSwap Profiles." or
  "Drag its icon off the Dock."
- **Help**, the Archiving line gains: "Remove, under Archived profiles, moves
  a profile's files to the Trash."
- **Docs.** `docs/claude-desktop-profiles.md` replaces the "To permanently
  remove a profile…" paragraph with how Remove works. It says the folder in
  the Trash still holds that profile's Claude sign-in until the Trash is
  emptied, and that Default can't be removed.
- **CHANGELOG** (Unreleased › New): "Remove a Claude Desktop profile you
  archived: Archived profiles › Remove… moves its conversations and files to
  the Trash and takes away its shortcut and Dock icon. Your saved Claude Code
  account stays."

## Required outcomes

Each row is pinned by a test, except where the test plan says it's checked
by hand.

| State | Outcome |
|---|---|
| Profile not archived | No Remove in either menu. The CLI refuses: "Archive <name> first." Nothing changes. |
| Default, archived or not | No Remove in either menu. The CLI refuses and says Default can only be archived. Nothing changes; Claude's own folder is never touched. |
| That profile's Claude is running | Refused with the quit-first copy. Nothing changes. |
| The running check can't tell | Refused with the couldn't-confirm copy. Nothing changes. |
| Owner cancels (or presses Return) | Nothing changes. |
| Keychain can't confirm the delete (locked, denied, timed out) | Refused with the Keychain copy. Folder, row, launcher and Dock tile are unchanged. |
| Keychain item already absent | Counts as deleted; Remove carries on. |
| Folder can't be moved to the Trash | Row, launcher and Dock tile stay, and the profile is still listed as archived. The Keychain item is already gone, and the message says so. Remove again finishes the job. |
| Folder already gone (an earlier Remove moved it, or the owner deleted it) | Remove carries on and drops the row. |
| Registry can't be saved after the Trash step | Error shown. Remove again finishes (the folder-already-gone row above). |
| Launcher won't delete, the Dock is managed, or the Dock write fails | The profile is still removed; the notification carries the matching warning. A Dock change writes a backup first, as Dock setup does. |
| Success | The row is gone from `profiles.json`. `<root>/<id>/` is in the Trash under its readable name. The profile's `Claude Code-credentials-…` item is gone and `Claude Safe Storage` is untouched. Its launcher in the standard folder and its Dock tile are gone, and so is `launch-<id>.lock`. The saved Claude Code account is unchanged. The Code connector's notes and the monitor's status for that ID are dropped. Other profiles, open or not, are unaffected. |
| After success | Nothing in OpenSwap creates `<root>/<id>/` again: the hooks sweep, Code setup, account detection and the Claude update relaunch all skip a removed profile. |
| Restore, rename or a CLI edit races Remove | Remove decides on the profile as it is when it acts, read by ID. If Restore wins, Remove refuses because the profile is no longer archived. If Remove wins, Restore says the profile wasn't found. No interleaving leaves a restored profile without its folder. |
| A Claude update is running or waiting to resume | Remove refuses in the menus (as every profile action does today) and in the CLI: "Finish or cancel the Claude update first." The update's record lists the profiles it will reopen, and its resume looks each one up by ID (`claude_desktop_update._reattach` indexes `names[identifier]`), so a profile removed mid-update would break the resume. |

## Task

### Task 1: remove an archived profile (split rule: none; one task)

The whole change stays under the size ceiling, and every part goes through
one path (store → menus and CLI), so it is one task. The review seats for
this task are listed under Review seats below.

1. **Store and cleanup.** Add the removal to `DesktopProfiles` (or a small
   module beside it), with the outcomes above. Reuse; don't copy:
   `delete_macos_keychain_entry(strict=True)`, the existing Trash helper
   (move it somewhere shared rather than importing a private function from
   `widget_install`), and the launcher and Dock code uninstall uses (pull
   `_unpin` and the owned-launcher lookup into `claude_desktop_dock` so
   uninstall and Remove call the same function, and match tiles by bundle ID
   for Remove).
2. **CLI.** `remove` in `claude_desktop.main`, with `--yes` and `--json` as
   stated.
3. **Menus.** Remove… in the menu bar menu and in the popover (a ••• button
   on archived rows), `perform`'s allow-list, the confirmation, the refusals,
   the notification, the new Archive dialog line and the help line.
4. **State for a removed ID.** Drop it from `DesktopCodeConnector._notes`
   (closes 024 L1-m1) and from the monitor's statuses.
5. **Docs and CHANGELOG** as approved above.
6. **Tests** for every row of Required outcomes, with fake Keychain, Trash,
   Dock and running-check seams like the ones existing tests use. Run
   `uv run pytest` in full at the end.

## Review seats

- **Cold seat** (Opus, the diff only) on the whole diff.
- **Silent-failure seat** (Opus) on the removal path: the Keychain delete,
  the Trash move, the registry write, and the launcher and Dock cleanup. It
  deletes a credential and moves user data, so every error, missing, timeout
  and can't-tell branch must fail safe.
- No other lenses: there is no telemetry, and nothing changes who can
  access what.

## Test plan

- `uv run pytest` passes in full.
- **By hand on a real Mac** (the owner, or the executor with the owner's
  go-ahead, since it signs in to a real account):
  1. Add a throwaway profile, open it, sign in, and let Code setup finish.
  2. Archive it while it's open, then choose Remove: it refuses.
  3. Quit it and choose Remove. Then check:
     - the Trash has `Claude profile <name>`;
     - `security find-generic-password -s "Claude Code-credentials-<hash>"`
       finds nothing;
     - `security find-generic-password -s "Claude Safe Storage"` still
       finds the item;
     - the launcher and Dock tile are gone;
     - the saved Claude Code account is still in the Claude page;
     - Default and the other profiles still open signed in.
  4. Repeat the Remove with the Keychain locked, to see the Keychain
     refusal.

## Deliberately outside this plan

- Removing Default (stated above).
- Removing the saved Claude Code account along with the profile (R4).
- Signing the profile out on Anthropic's side. Remove only deletes what's on
  this Mac.
- Putting a removed profile back from the Trash through OpenSwap.
- Launchers in folders other than `~/Applications/OpenSwap Profiles`.
