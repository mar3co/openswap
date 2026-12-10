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
- 2026-12-09: Task 1 implemented in one commit ("Remove an archived Claude
  Desktop profile"; 19 files, +749 −104). `uv run pytest`: 8409 passed, 13
  skipped. Rebased onto main after the plan PR (#286) merged; the tree did
  not change. Review seats dispatched on Opus: cold (whole diff) and
  silent-failure (the removal path).

### Implementer departures from the plan (controller rulings)

- **D1, accepted: step 4 needed no new code.** The plan's premise was
  stale. `DesktopCodeConnector` already keeps only the notes of listed
  profiles (`claude_desktop_code.py`, the `_notes` filter in its poll), and
  the monitor drops statuses the same way, so 024's L1-m1 was already fixed.
  A test now pins that a removed profile is forgotten.
- **D3, accepted: the CLI also refuses without `--yes` outside a
  terminal,** not only with `--json`. It never reads an answer from piped
  input. Stricter than the stated default, in the same direction.
- **D4, accepted: Remove holds the profile's `launch-<id>.lock`** while it
  checks and removes, and refuses with the couldn't-confirm copy when an
  open still holds it. This covers an open that started before the profile
  was archived and isn't visible in `ps` yet. The lock file is deleted only
  after a successful removal.
- **D8, accepted: in the menus the running and Keychain refusals come
  after the confirmation,** because those checks run off the main thread.
  The outcomes table fixes what happens in each state, not the order of
  the questions. An unreadable update record refuses with the existing
  "Claude update recovery data is unreadable…" message, which says how to
  unblock it.
- **Strings the plan didn't spell out** (implementer-written, same voice):
  "<name> is Claude's own profile. It can only be archived.", "Archive
  <name> first.", "Pass --yes to confirm.", "Canceled.", the busy label
  "Removing profile…", and the CLI success line "Profile removed. <name>'s
  files are in the Trash." followed by any warnings.
- **D2, accepted: the shared Dock `unpin` changes two uninstall warnings
  on a managed Dock.** With no matching tile pinned, uninstall no longer
  warns that the organization manages the Dock; that warning was false.
  When the Dock's apps can't be read, it says it could not remove the
  tiles instead. Both review seats rated this benign.
- **D5, superseded by F2 below.**

### Review round 1 (2026-12-09): cold and silent-failure seats, Opus

No Critical findings from either seat. The pre-dispatch ruling check was
skipped: no ruling touches money or entitlement, and the notes give the
outcome for each state, which the next seat checks.

- **F1, Important, fix:** if the profile list can't be saved after the
  folder went to the Trash, the generic storage error hides that the files
  are already in the Trash and that Remove again finishes. Reachable on a
  full disk. (Silent-failure seat.)
- **F2, Important, fix:** a removal killed between the rename into the
  hidden staging folder and the Trash, or a failed rename back, leaves the
  files in `<root>/.remove-*`. The next Remove then drops the row and says
  they're in the Trash. Both seats reproduced it. The window is short, but
  it hides user data, and the fix is cheap, so it is folded in under the
  bug rule. Closes D5.
- **F3, Important, fix:** shortcut and Dock warnings reach the owner only
  by notification, which is dropped when notifications are off. They will
  show in the app, as Create shortcut's notice does. The approved
  notification stays for the clean case. (Silent-failure seat.)
- **Rejected:** launchers outside Applications → OpenSwap Profiles get no
  warning (silent-failure seat). This is a stated default of the approved
  plan.
- **Rejected:** the CLI prompt and the CHANGELOG line don't mention the
  Keychain (cold seat). Both are approved copy.
- **Accepted as is:** Remove holds the registry lock for up to about 13 s
  with a locked Keychain, and another profile's Open fails with a lock
  error in that window; a retry works (silent-failure seat, residual).
  Holding the lock is what keeps the Restore race safe.
- **Minors riding in the round (cold seat):** m1, a test that can't fail
  for the reason in its name (renamed and trimmed); m2, an unused
  `dock=None` parameter; m3, log the launcher and Dock errors that are
  swallowed; m5, "→" instead of "›" in the shortcut warning, matching the
  app's other strings; m6, docs gaps (the README CLI table, the ••• menu
  and Archived profiles text); m7, British "cancelled" in a log event and
  the Keychain reason value.
- **Filed:** the worker protocol's `cancelled` state is a wire value shared
  with OpenTag, so it is mar3co/openswap#289, not part of this change.
- Fix round 1 sent to the same Opus implementer (its context was about
  137k of the 400k threshold). Notes: the round-1 notes file in the
  session scratchpad, summarized above.
- 2026-12-09: fix round 1 committed ("Finish an interrupted profile
  removal and show its warnings"; 10 files, +148 −59). `uv run pytest`:
  8412 passed, 13 skipped.
  - F1: a failed save after the Trash step now says what was already done
    (the Trash name when this call moved files) and that Remove again
    finishes.
  - F2: staging is now `<root>/.remove-<id>`, and each Remove first sends
    this profile's leftovers there to the Trash.
  - F3: with warnings, the menu shows them in the app (`show_status`); the
    clean case keeps the notification.
  - m7: the Keychain reason value is now `canceled`. It is only matched in
    memory and written to `openswap.log`, never stored or sent.
  - m1 note: "notes and statuses are dropped" is pinned by the existing
    prune tests from #152, not by a new one.
  - Re-review: one cold seat on Opus over the fix commit. Under the hard
    budget, any non-Critical finding becomes a tracked issue, not another
    round.

### Final cold seat on fix round 1 (2026-12-09, Opus)

No Critical findings. Under the hard budget, its three Important findings
(all low reach) and four Minors are filed as one issue,
mar3co/openswap#290, not given another round:
- a quit between the row save and the shortcut cleanup strands the
  launcher and Dock tile;
- the success message says "in the Trash" when nothing was moved;
- the save-failure message can name a Trash item macOS renamed;
- the Minors: doubled punctuation, tracebacks in the log, a test that can't
  fail for its stated reason, and the docs' storage list omits
  `.remove-<id>/`.

Incident: the seat's first probe ran outside `tests/`, so the repo's
`_isolate_real_home` fixture didn't load. It wrote three fake launchers
into the owner's real `~/Applications/OpenSwap Profiles`, then moved them
to the session scratchpad. Checked afterwards: that folder holds only the
owner's own launchers (Default, Dover, VS Personal), and the Dock has no
stray tiles. The Keychain, Trash and Dock were faked in that run.

Review settled. The branch is ready for a PR; the manual Mac check in the
plan's test plan is still open.

### Merge (2026-12-09)

- Owner approved the merge. PR #292's CI passed (test, test-windows,
  macos-keychain), and the external reviewer reported no findings.
- Main had moved by seven commits (worker and attention work). The rebase
  conflicted only in CHANGELOG.md's Unreleased section. Resolved by
  keeping both sides, with New before Fixed as in earlier releases. No
  conflict review seat: the hunk is changelog text with no code. The full
  suite ran again on the rebased tree before the merge.
- Merged as #292 (squash 6333eef1) after CI passed on the rebased head.
  The build branch was deleted.

### Issue #290 follow-ups (2026-12-09)

- The owner asked for every item in #290 to be fixed. The fix went on its
  own branch, `claude/290-remove-followups`, stacked on #292 and rebased
  onto main after that merged. Same Opus implementer (about 180k of the
  400k threshold). The pre-dispatch ruling check was skipped: no ruling
  touches money or entitlement.
- One commit ("Finish profile removal cleanup before its row goes"; 7
  files, +132 −73). `uv run pytest`: 8480 passed, 13 skipped.
  - The launcher and Dock cleanup now runs under the locks before the row
    is saved away.
  - The Trash is claimed only when this call moved something: "<name> was
    removed." otherwise.
  - The save-failure message no longer names the Trash item, and reasons
    lose a trailing period.
  - `log_failure` moved to `logging_config` and is shared with the links
    module; the new log lines carry no paths or names.
  - The recreate test now runs attention's `apply` and `reconcile`.
  - The docs list `.remove-<id>/`.
- One cold seat on Opus: no Critical findings. One Important, low reach:
  warnings are lost when the save fails after the cleanup. It needs a
  failed Dock refresh or launcher delete plus a failed save in the same
  Remove. Three Minors (test and structure polish). All are in code this
  round added, and the Important fails the reach test, so the loop stops
  here: all four are filed as mar3co/openswap#303.

- Before the PR opened, main gained the 0.4.7 release (#301), which
  shipped Remove. The branch was rebased onto it without conflicts, and the
  commit added two Fixed lines under Unreleased in CHANGELOG.md, since
  these fixes now change released behavior. That commit is copy only,
  describing behavior the cold seat already reviewed, so it got no review
  seat. Gate: `tests/test_release_notes.py` plus the full suite.
- #304's test-windows run failed on one test:
  `test_session_notice_hooks_never_recreate_a_removed_profiles_folder` now
  runs attention's real writer, which calls `os.fchmod`, and Windows has
  none. The test got the same POSIX-only skip the attention test modules
  use; the other new tests ran on Windows. A one-line test marker, so no
  review seat.
- #304 merged as 693ac881 once all three checks passed on the rebased
  commit. A merge before the checks finished needed an admin bypass, which
  the app's permission check refused; the owner chose to wait instead.

### Issue #303 follow-ups (2026-12-09)

- Owner's request: "fix the issues in #303 too". Done inline by the lead
  agent rather than by an implementer: four small items, about 30 changed
  lines.
- The save-failure error now carries the shortcut and Dock warnings, as
  separate paragraphs after "Choose Remove again to finish." A Dock refresh
  failure is otherwise lost for good, since Remove again finds no tile to
  unpin. The docstring no longer says Remove again finishes whatever is
  left: a Remove killed between the Dock write and its refresh is not
  finished by it.
- Minors: the rename stub uses `fail_once`; the recreate test turns notices
  on so `reconcile` runs its install branch; the menu builds its summary
  line beside `body`.
- New test pins the warnings in the error for a launcher failure and a Dock
  refresh failure; it fails on main's code. `uv run pytest`: 8486 passed,
  13 skipped.
- One cold seat on Opus (diff under 150 lines): no Critical or Important.
  Its clean verdict was checked against the code: the menu shows the error
  in a modal alert (`menubar._show_error`), and nothing parses the message.
  One Minor, the docstring's "since" clause attached to the wrong claim,
  fixed in the same commit. No pre-dispatch ruling check: no dispatch, and
  no ruling on money or entitlement.
- No changelog line: the Unreleased entry already covers Remove again, and
  this only adds what to do to an error that needs two rare failures at once.
