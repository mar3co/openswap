# 031: Remove an archived Claude Desktop profile — record

Goal: let the owner remove a Claude Desktop profile from OpenSwap instead of
deleting its folder by hand. Plan:
[031-remove-desktop-profiles.md](031-remove-desktop-profiles.md). Repository:
`mar3co/openswap`.

## Why it was archive-only

PR #144 (2026-10-28) shipped Archive and Restore and no delete. Neither that
PR, plan 023 nor plan 024 records why. The docs' "Storage, recovery, and
removal" section sends the owner to delete the folder by hand, and says
OpenSwap doesn't delete Claude's Keychain entries. That premise was weaker
than it looked: OpenSwap already deletes Claude Code Keychain items for
scratch logins (`claude_desktop_code.delete_login_keychain_item`) and in
`credentials.py`. Removing a profile's own Code login the same way is
consistent with existing code. Claude Desktop's shared `Claude Safe Storage`
item is the one Remove must never touch (R2).

## Rulings

### R1 (2026-12-08): Remove sits under Archived profiles

Owner ruling. **Remove…** appears only on archived profiles, beside
Restore, in both the menu bar menu and the popover. The Archive dialog adds
a line saying the profile can be removed later.

Rejected: putting Remove in the Archive dialog (Archive / Remove… / Cancel),
the owner's first idea. A destructive button beside the safe default is one
misclick from losing a profile's conversations. Archiving first also turns
off the profile's shortcuts, account detection, Code setup and sign-in link
delivery, so Remove starts from a profile nothing else is using.

Supersedes: the archive-only design of PR #144.

### R2 (2026-12-08): the folder goes to the Trash; the Code login is deleted

Owner ruling. Remove moves the profile's folder to the Trash and deletes its
Claude Code login (`Claude Code-credentials-<hash>`) from the Keychain right
away.

Rejected: deleting the folder permanently. Trash keeps conversations
recoverable until it is emptied.

Accepted, stated to the owner in the question: until the Trash is emptied,
the folder still holds the Claude app's sign-in for that profile (its data
is encrypted with the shared `Claude Safe Storage` key, which stays).

Supersedes: the docs' "To permanently remove a profile, first sign out and
quit that profile in Claude, then remove its data folder yourself."

### R3 (2026-12-08): an open profile is refused, not quit

Owner ruling. If the profile's Claude is running, or the running check can't
tell, Remove refuses and asks the owner to quit it first.

Rejected: OpenSwap quitting it, then removing it once it closes.

### R4 (2026-12-08): the saved Claude Code account stays

Owner ruling. The account OpenSwap saved for switching stays in the Claude
page after the profile is removed.

Rejected: an unchecked "Also remove the saved Claude Code account" box in
the Remove dialog.

### Stated defaults (2026-12-08, not asked)

Listed in the plan under "Defaults in this plan": Default can't be removed;
the CLI's `remove` with `--yes` and `--json`; the folder's readable name in
the Trash; launchers outside the standard folder are left in place; Cancel
is the default button. Also: Remove refuses while a Claude update is running
or waiting to resume, because the update's resume looks each saved profile
up by ID.

### Approval (2026-12-09)

The owner approved the plan as written: rulings R1–R4, the stated defaults
above, and every line in its "Copy for the owner to approve" section.

## Facts checked (2026-12-08)

- On the owner's Mac, `security find-generic-password` (names only, no
  secrets) found `Claude Code-credentials-d20f1a32` and
  `Claude Code-credentials-568be94b` for two signed-in profiles' Code folders
  (`session.keychain_service_name`). A third profile had none. One
  `Claude Safe Storage` item (account `Claude Key`) is shared by every
  profile.
- `claude_desktop_update.snapshot` refuses to update while an archived
  profile is running, so an update's record only lists profiles that were
  active when it started.

## Execution ledger

- 2026-12-09: the owner chose **Opus** as the implementer model for this
  effort (Task 1 and every fix round). Build branch:
  `claude/031-remove-profile-build`.
- 2026-12-09: Task 1 dispatched to an Opus implementer.
