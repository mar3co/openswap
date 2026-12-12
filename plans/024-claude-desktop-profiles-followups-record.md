# Claude Desktop profiles follow-ups: record

Follow-up to #144 (merged as 0b4fd90). This covers issues #145, #146, #148 and #149. #147 is a manual check on the first Developer-ID signed build, so it isn't covered here.

## Rulings

- 2026-10-28, user: implementers run on Opus. The fixes land in one follow-up PR based on main, not in #144.
- 2026-10-28, user: when the legacy slot is the active Code account, #146 verifies it with Claude Code's live credential, read-only. It is never refreshed, written or copied. If it verifies, the account is linked silently; otherwise behavior is as before. This supersedes the earlier "active account: behavior as today" outcome.
- 2026-10-28, controller: for #148, the registry lock is held for neither slot kind. A legacy slot is protected by restoring its credential and config before the engine mutation guard is released. It is not protected by holding the lock.
- 2026-10-28, controller: for #146, the refresh goes only through `engine.consume_backup_grant`, never `freshen_backup` or a direct refresh. A transient failure ends in the existing needs-attention state, with no automatic retry. A token that proves to be another account ends in "mismatch", and the slot is never overwritten.
- 2026-10-28, controller: for #145, detection and notice only. After a loss, no automatic claim happens until the user chooses Reconnect sign-in.

- 2026-12-08, user: when Claude takes `claude://` back after OpenSwap held it, OpenSwap asks macOS for it again once per Claude version, which means one consent prompt per Claude update. A declined prompt, or a second takeover on the same Claude version, pauses with a notice as before. Why: the logs showed Claude taking the handler at its Dec 3 14:33 update relaunch, while ordinary launches on Nov 29 and Dec 1 left it held. Under the never-claim-again rule, routing stayed off from Dec 3 to Dec 8, and an Exa connector callback started in one profile reached another. For takeovers on a new Claude version, this supersedes the two #145 rulings here and below ("no automatic claim until Reconnect sign-in").
- 2026-12-08, user: while sign-in is paused, OpenSwap explains the pause again when a second Claude profile opens, not just once per run. This extends #150 (a persisted pause is silent after a restart).
- 2026-12-08, controller: "after a Claude update" means the version differs from the one recorded at OpenSwap's last successful claim. If no version is recorded (OpenSwap has held the links since before this change, or the version can't be read), the takeover is reported, not asked back. "A second profile opens" means fewer than two of the Claude processes seen at the last check are still among those open now. So reopening profiles one by one, choosing an open profile, or a second check for the same launch does not repeat the alert.

- 2026-10-28, user: #145 early takeover. If Claude takes the handler back before the 2 s check, after OpenSwap held it in this run, OpenSwap behaves as for a late takeover: one notice, then a pause, and no automatic claim or consent prompt until Reconnect sign-in. A first claim in a run still happens. This supersedes the behavior pinned by `test_new_claude_instance_registering_again_reconnects_after_startup`.

## Pre-dispatch ruling check

Two Opus passes (the second because credential rulings changed) amended the briefs. In all, they made 15 + 9 corrections, including:
- the refresh gate
- the never-discard-a-refreshed-token rule
- 401 versus transient handling
- the restore ordering under the engine mutation guard
- arming detection when OpenSwap already owns the handler
- no notice while a consent sheet is open
- decoding the percent-encoded host
- keeping uninstall's failed-step reporting

The amended briefs are the lane notes below.

## Lanes

Dependency graph: the lanes share no source files. Lane 1 owns claude_desktop_code.py, oauth.py and engine/consume|freshen. Lane 2 owns claude_desktop_links.py. Lane 3 owns menu, uninstall, dock, presence, shortcut, guide and menubar_dialog. There is no migration, and nothing every lane appends to.

- Lane 1: #148, #146, #149 F-5 and F-11.
- Lane 2: #145, #149 F-6 and F-8.
- Lane 3: #149 F-2, F-3, F-4, F-7, F-9, F-10 and F-12.

## Lane notes


### Lane 1: Code setup credential path (issues #148, #146, #149 items F-5 and F-11)

Repo: mar3co/openswap. Read each issue in full first (`gh issue view <n> --repo mar3co/openswap --comments`).
Files you own: `src/openswap/claude_desktop_code.py`, `src/openswap/oauth.py` (only for the #146 response classification), the engine's backup refresh gate (`src/openswap/engine/consume.py`, `engine/freshen.py`) if a change there is truly needed, and their tests. Another lane owns `claude_desktop_links.py`, `claude_desktop_menu.py`, `uninstall.py`, `claude_desktop_dock.py`, `claude_desktop_presence.py`, `claude_desktop_shortcut.py`, `claude_desktop_guide.py` and `menubar_dialog.py`. If you need one of those, stop and say why.

The outcomes below are required. Design the mechanism yourself with the code in front of you.

#### #148: no Keychain write while holding the profile registry lock

Ruling: the lock is held for neither slot kind. A legacy slot is protected by restoring it, not by holding the lock.

| State | Required outcome |
|---|---|
| Code setup commits while the credential write is slow (up to the 5 s `security` timeout) | A concurrent profile open, identity-monitor write or `ensure_default` succeeds; it doesn't fail with "Failed to acquire lock". No Keychain or `security` subprocess runs while the registry lock is held, for either slot kind. |
| Profile changed or archived, detected before the slot write | The legacy slot is byte-for-byte unchanged. A new-number slot is never created. `test_profile_change_before_commit_leaves_a_legacy_slot_byte_for_byte_unchanged` keeps passing unmodified. |
| Profile changed or archived during or after the slot write, detected at the final locked check, legacy slot | The slot's original contents are restored, and nothing is committed to the registry. If the restore fails, a warning is logged naming only the exception type; the slot then keeps the new verified credential, which is for the slot's own email and organization. Add a test where the change lands during the credential write. |
| Same, new-number slot | The slot's written credentials and config are removed (today's abort path). |
| The credential write itself fails | No registry metadata is committed. A legacy slot is restored to its original contents; a new-number slot is removed. The failure surfaces as it does today. |
| Normal commit, no concurrent change | The same end state as today: slot written, registry row updated. |

Also required:
- The restore of a legacy slot, and the removal of a new-number slot, finish before the engine `AccountLeaseStore.mutation_guard()` that `save_verified_account` holds is released, so no credential consumer (usage collector, freshen) can run between the write and the restore.
- "Original contents" means the slot's credential and its config file, including absent ones: a config the save created is removed on restore.
- If the legacy slot's current credential or config can't be read at commit time (Keychain locked or denied), nothing is written and setup ends in "failed".

The fresh-row check and the final metadata commit stay under the registry lock. Add a test that shows the lock is free during the credential write (for example, a fake write that takes the registry lock with the normal 0.5 s timeout and succeeds).

#### #146: refresh an expired legacy-slot token before verifying

Ruling: the refresh goes only through `engine.consume_backup_grant`, never `freshen_backup` (it skips tokens not near expiry, and it fills the account UUID unguarded) and never a direct `oauth.try_refresh_oauth_credentials` call. Refresh tokens are single-use; the gate serializes their use with the usage collector and saves the new token only if the slot still holds the token it read. The account UUID is filled only by the existing guarded, credential-pinned `backfill_account_uuid` call in `_connect`. The connector itself never writes refreshed credentials to the slot; the slot holds whatever the gate left. Active accounts are never refreshed, because Claude Code owns those credentials.

Ruling (user, 2026-10-28): when the legacy slot is the active Code account, verify it with Claude Code's live credential, read-only: never refreshed, never written, never copied into the slot. If that verifies, complete and matches, the account is linked silently. If it is rejected or incomplete, use browser login as today. If it is transient, the state is "failed". A contradicting identity means "mismatch". Reading the live credential must not change Claude Code's sign-in in any way.

Classify every profile-endpoint answer like this: 200 with complete identity = verified. 200 with organization, email or `account.uuid` missing = incomplete. 401, 403, 404 and other 4xx except 429 = rejected. Network error, timeout, 429 or 5xx = transient.

| State | Required outcome |
|---|---|
| Legacy slot (not active), backup token verified | Behavior as today. No refresh. |
| Backup token transient | "Failed" (needs attention), no browser login. |
| Backup token rejected or expired | Refresh through the gate. Then: |
| → the gate returns credentials with no error, and the new token verifies and matches | The account is linked silently. No browser login. |
| → new token verified, but a non-empty server field contradicts the Desktop profile (different account UUID or organization) | "Mismatch" (needs attention). No browser login, and the slot is never overwritten by a later browser credential for another account. |
| → new token incomplete (fields missing, nothing contradicting) | Browser login as today. |
| → new token rejected | Browser login. |
| → new token transient | "Failed", no browser login. |
| → gate `invalid_grant`, `invalid_client`, `no_refresh_token` or `store-unmirrored` | Browser login. |
| → any gate outcome whose error is set (even when credentials come back, for example `transient` with `stashed=True`), plus `consume-busy`, `skip-live-session` and `stash-unreadable` | "Failed", no browser login. |
| Backup token incomplete | Browser login as today. |

"Failed" and "mismatch" are the existing needs-attention states, which the user retries with a click. Don't add any automatic retry.

To tell a rejected answer apart from a transient one, add a classifying call or result in `oauth.py`, leaving `fetch_oauth_profile`'s existing callers unchanged. Extract the outcome decision so it is unit-testable, and test it state by state. This is a credential path: the connector writes nothing to the slot itself, and every branch that leads to a browser login must not overwrite a slot proven to hold another account.

#### #149 F-5 and F-11

- F-5: `_discard_login` with `except Exception: pass`. Log a warning naming only `type(exc).__name__`, never the exception text.
- F-11: if `self._sweeper.start()` raises, reset `_sweeper` so a later poll can start a sweeper again. Test it.

#### Rules

- Commit on your worktree branch with plain imperative subjects. No AI attribution trailers. Use American English.
- Run `uv run pytest` (the full suite) on your final tree. Report the pass/fail counts and any failures with their first error line.
- Don't add comments that narrate code. Match the file's style.
- Suggestions: if you see a better or simpler solution, put it in a "Suggestions" section of your report, and still implement this brief as written. If a suggestion would change a required outcome above, ask before starting. "None" is the expected answer.
- Report: what changed per item, the tests added, the gate results, and suggestions.

### Lane 2: Claude link handling (issue #145, issue #149 items F-6 and F-8)

Repo: mar3co/openswap. Read each issue in full first (`gh issue view <n> --repo mar3co/openswap --comments`).
Files you own: `src/openswap/claude_desktop_links.py` and its tests. If a fix needs another source file (for example, to show a notice from the menu), stop and say which file and why before editing it. Another lane owns `claude_desktop_code.py`, `claude_desktop_menu.py`, `uninstall.py`, `claude_desktop_dock.py`, `claude_desktop_presence.py`, `claude_desktop_shortcut.py` and `menubar_dialog.py`.

The outcomes below are required. Design the mechanism yourself with the code in front of you.

#### #145: notice lost `claude://` ownership, never re-claim

Advisor constraint, binding: never re-prompt. Every `setDefaultApplicationAtURL` claim can show the macOS consent sheet, so loss detection must never call it.

| State | Required outcome |
|---|---|
| Detection is armed whenever OpenSwap is seen as the handler, whether from the 2 s check (OpenSwap already owned it, the usual case after login) or after a successful claim | Armed. |
| Armed, and a later check (well after the 2 s check, long enough for a slow Claude cold start) finds `current()` is not OpenSwap while profiles still need the handler | Show one notice, through the existing error/notice callback, telling the user to choose Reconnect sign-in in the profile menu. No claim call. From then on, no automatic claim happens on later Claude launches until the user chooses Reconnect sign-in. |
| Armed, and `current()` is still OpenSwap | Nothing. |
| `current()` raises or returns nothing | Nothing is shown and nothing is claimed. |
| Ownership is lost and stays lost across later Claude launches | No second notice and no claim. Only a Reconnect sign-in that succeeds re-arms detection. |
| A claim or hand-back is in progress (a consent sheet may be open), or OpenSwap itself handed the handler back | No check and no notice. |
| Features off, no profile needs the handler, or a quit/restore is in progress | No check and no notice. |
| OpenSwap never became the handler (the claim failed or was declined) | The existing claim-failure handling applies, and this check adds no notice. |

Extract the decision (state → notice or not) so it is unit-testable, and test it state by state.

#### #149 F-6 and F-8

- F-6: `_hand_back` calls `previous()` before checking `current() != application`. Look `previous()` up only in the branch that uses it, with no behavior change otherwise.
- F-8: `ordinary_link` matches the auth routes on the raw netloc and path, so a percent-encoded route (`claude://claude.ai/m%61gic-link#…`, or an encoded host such as `claude://%6Cogin/…`) counts as ordinary and gets forwarded. Required outcome: a link whose percent-decoded netloc and path match an auth route is classified as auth, exactly like the unencoded form. Malformed percent escapes must not raise. Ordinary links are unchanged. Test the encoded, malformed and plain forms.

#### Rules

- Commit on your worktree branch with plain imperative subjects. No AI attribution trailers. Use American English.
- Run `uv run pytest` (the full suite) on your final tree. Report the pass/fail counts and any failures with their first error line.
- Don't add comments that narrate code. Match the file's style.
- Suggestions: if you see a better or simpler solution, put it in a "Suggestions" section of your report, and still implement this brief as written. If a suggestion would change a required outcome above, ask before starting. "None" is the expected answer.
- Report: what changed per item, the tests added, the gate results, and suggestions.

### Lane 3: Menu, uninstall, Dock and dialog cleanups (issue #149 items F-2, F-3, F-4, F-7, F-9, F-10, F-12)

Repo: mar3co/openswap. Read issue #149 in full first (`gh issue view 149 --repo mar3co/openswap --comments`). It describes each item.
Files you own: `src/openswap/claude_desktop_menu.py`, `uninstall.py`, `claude_desktop_dock.py`, `claude_desktop_presence.py`, `claude_desktop_shortcut.py`, `menubar_dialog.py`, `claude_desktop_guide.py`, any caller of `BrandDialog`, and their tests. Another lane owns `claude_desktop_code.py` and `claude_desktop_links.py`. If you need either, stop and say why.

Required outcomes:

- **F-2:** the chooser's notes depend on which kinds of profile failed their check, not on a total count. A failure of the existing (Default) profile, whether from `ensure_default` or its own per-profile check, counts as Default once. Both notes show only when the Default and at least one managed profile failed. Test Default-only (including when both Default checks fail), managed-only, and both.
- **F-3:** when `_choose_signin_profile(held=None)` runs while not blocked, with features on and no quit or restore in progress (`signin_links.stopping`), it shows the existing "Start again from the intended Claude profile" message. In the other cases (on Quit, for example) it stays silent, like the existing check right below it. Test both.
- **F-4:** in `receive_signin`'s background `work()`, any exception queues a result, so `busy` clears and the callback isn't kept past `MAX_AGE`. Existing outcomes for `ClaudeSwitchError`/`OSError` are unchanged. Test it with an unexpected exception type.
- **F-7:** the uninstall dialog treats an unreadable shortcuts folder (`PermissionError` or another `OSError` from `iterdir()`) as having no owned launchers and doesn't raise. The uninstall run itself keeps reporting an unreadable folder as a failed step (today's behavior); don't turn it into a clean result or a warning. Test the dialog case.
- **F-9:** the "running" dot is an explicit per-item option of `BrandDialog`, set only by the Claude guide items in `claude_desktop_guide.py` that show it today. The dot is drawn only when the item opts in and has an image, so there is still no dot when Claude isn't installed (image is None). The rendered output for every current caller is unchanged.
- **F-10:** write `_prune_backups`'s slice as `backups[1:-(BACKUPS_KEPT - 1)]` (or equivalent) with identical behavior, and confirm with the existing tests.
- **F-12:** simplify `owned_bundle(info=)` only if it is clearly simpler with identical behavior. Otherwise leave it and say why in the report.

#### Rules

- Commit on your worktree branch with plain imperative subjects. No AI attribution trailers. Use American English.
- Run `uv run pytest` (the full suite) on your final tree. Report the pass/fail counts and any failures with their first error line.
- Don't add comments that narrate code. Match the file's style.
- Suggestions: if you see a better or simpler solution, put it in a "Suggestions" section of your report, and still implement this brief as written. If a suggestion would change a required outcome above, ask before starting. "None" is the expected answer.
- Report: what changed per item, the tests added, the gate results, and suggestions.

## Review dispositions

### Lane 3 (#149 menu, uninstall, Dock, dialog)
- Cold seat: one Important. An unexpected discovery exception showed the "check folder permissions" message. Fixed in 793fdd5, and the test now pins the exact text. `OSError` keeps the folder-permissions message, as F-4 requires.
- Cold seat on 793fdd5: clean.
- Note: the `suspend` route of the release test covers a state barely reachable in production. Coverage note only, no change.
- Pre-existing, noted by the fix seat: `poll` shows a discovery error before checking stopped, blocked or suspended. Ledgered as a Minor for the final review.
- F-12 left unchanged: dropping `info=` adds a second plist read and can read the version from a different file.

### Lane 2 (#145, F-6, F-8)
- Cold seat and silent seat: the same Important. In `_claim`'s `ClaudeDesktopError` branch, a stale `held=True` gives two alerts. Goes to fix round 1.
- Silent seat: the one-shot 30 s check is used up while busy or uncertain. Rated Important, because it is a behavior change on a reachable path. Goes to fix round 1.
- Silent seat: the paused state is silent after a restart. It predates this change and touches the menu, so it is filed as #150.
- Cold seat policy note: an early takeover re-claims on every launch. User ruling above; goes to fix round 1.
- Pre-dispatch reader on fix round 1: a Reconnect must always claim (never answer with "Choose Reconnect"), and the `claim_pending` test is reworked. Notes amended.
- Fix round 1 (e2a6b9f), cold seat: two Important findings with low reach, both in code the round added:
  - "wait" when `current()` is None never retries.
  - The `reconnecting` flag is consumed before `_needed()`'s early return.
  Under the convergence rule, there is no further per-task round. Both go to the final review's single fix dispatch. One Minor: unbounded polling of `current()` while it raises. Ledgered.
- Trade-off accepted by the ruling: if Claude re-registers its scheme on every launch, launching a second profile in the same OpenSwap run asks for Reconnect again.

### Lane 1 (#146, #148, F-5, F-11)
- Cold seat and silent seat: no Critical. Important findings, all in fix round 1:
  - A: the gate could spend the live token after a switch (both seats).
  - C: 408 counted as rejected.
  - D: the active branch with an empty backup.
  - E: `skip-live-session` stuck with the wrong remedy.
  - F: an active account with no live credential.
  Minor G: the `_commit_guard` docstring.
- Pre-dispatch reader on fix round 1:
  - F's premise was backwards (`""` means absent, `None` a read error), so it became test-only.
  - A: "active" now means the live config's identity, and an unreadable read means "failed".
  - B (stale restore): refuted. Every slot writer holds the provider mutation guard. Dropped.
  - C: extended to a non-JSON 403.
  - D: extended to a backup with no access token.

- Controller fix: `tests/test_bundle_move.py` read the real /Applications and ~/Applications, so 7 tests failed on any Mac with OpenSwap installed (main too). Isolated in the fixture. Covered by the final review's cold seat.
- Lane 1 fix round 1 (C: ed31ab0; A, D, E, F, G: 9c270f1). Cold and silent seats: no Critical, no Important. The gate's `refuse_active` is opt-in, and only Desktop Code setup passes it, so `setup_session` and the other callers are unchanged.

### Merge
- Lanes 3, 2 and 1 cherry-picked onto `claude-desktop-profiles-followups` with no conflicts. Full suite: 6232 passed, 9 skipped, 0 failed.

### Ledgered for the final review's single fix dispatch
- L2-a (Important, low reach): `claim_step` returns "wait" when `current()` is None, and nothing retries it.
- L2-b (Important, low reach): `reconnecting` is consumed before `_claim`'s `_needed()` early return.
- L2-m1 (Minor): unbounded polling of `current()` while it raises. Note only.
- L3-m1 (Minor, pre-existing): `poll` shows a discovery error before checking stopped, blocked or suspended.
- L1-m1 (Minor): `_notes` is never pruned for deleted profiles.
- L1-m2 (Minor): the `consume_backup_grant` docstring should say a `skip-active` refusal can follow a session-profile resync write ("nothing consumed", not "nothing written").
- L1-m3 (Minor): the "is this slot's account active" comparison is written twice (consume.py and claude_desktop_code.py). Use one strict engine helper.
- L1-m4 (Minor): dead `rejected` assignment for 403 in `oauth.py`.

### Whole-branch final review (5 seats: cold and silent on Code setup, cold and silent on links, cold on menu/uninstall/tests)
- No Critical findings.
- Code setup cold seat, Important: abandoning a legacy repair after its write restored a spent backup after the write had invalidated the session-profile credential, which can log the account out. Ruling (controller, 2026-10-28): keep the new verified credential on a post-write abandon. This supersedes the #148 "restore the original" ruling. Cleanup W7.
- Code setup cold seat, Important: the "mismatch" message names a remedy the user can't take, and a live-token contradiction on the active branch should be "failed". Cleanup W8.
- Code setup silent seat, Important: a stale live token on the active account went to browser login. Ruling (user, 2026-10-28): "Open Claude Code once, then continue setup", with no browser login. Cleanup W9.
- Links silent seat, Important: a dropped Reconnect (same as L2-b; cleanup W2). Also, a persisted pause is silent after a restart. This is #150, folded in because it is cheap and this branch makes it more likely. Cleanup W3.
- Menu seat, Minor: the F-3 branch is unreachable. Removed (W5). F-3 resolves as "no change needed", because suspension only happens on Quit or disable, where silence is right.
- Cleanup wave: W1–W14 in one fix dispatch, with the pre-dispatch ruling check first. After it come one cold seat, the gates, and the PR. Every non-Critical finding after that becomes an issue.

### Cleanup wave
- Pre-dispatch reader corrected W2, W3, W6, W8 and W9 before dispatch.
- Implemented in f3a24d6..5c7a2ad. Full suite: 6261 passed, 0 failed.
- Final cold seat and silent seat on the wave: no Critical. The remaining non-Critical findings (live-token contradiction loop, live-path mismatch wording, silent drop on a fast disable and re-enable, a pause not cleared once held, doc wording) are filed as #151 under the hard budget. The review loop is closed.

### After the PR opened
- Codex review on #152, P1 (Important): W1 made a held handler that reads as missing claim again, which can show the consent prompt with no user action. Fixed in a52f5b0: it now waits, and the ownership check keeps checking until the owner resolves. Cold seat: no Critical. The remaining "wait has no bound" finding is added to #151.
- The changelog entry was added at the user's request (aa97ef4, c11ee12). A cold seat corrected two overclaims: browser sign-in for new accounts, and asking for the profile on non-Google links.
- 2026-10-28, user: the leftover helper branches (lane-a..d, worktree-agent-*) and their worktrees were deleted, after confirming their commits are on main or this branch.

## 2026-12-08: ask for links back after a Claude update

Review dispositions (cold and silent-failure seats on Opus, first round):
- Cold, Important: the first loss after install asked for the links back with no Claude update (no version was recorded yet, and the test fixture hid that). Fixed: the version is recorded on every successful claim. A missing version is reported.
- Cold and silent, Important: the paused-while-shared alert repeated when an open profile was chosen from the menu, and could show twice for one launch. Fixed by remembering the open Claude processes.
- Silent, Important (product): reopening N profiles after an update showed N−1 alerts. Fixed to match the user's wording, "when a second profile opens" (controller ruling above).
- Silent, Minor: a failed Claude version read was not logged. Fixed (`claude_version_unavailable`).
- Cold, Minor: `claim_step` rows with inputs that can't reach it, and duplicated coverage. Rows dropped and tests merged.
- Re-review (one cold seat on the fix round, Opus), Important, ruled by design: a declined or failed claim with two or more Claude instances open shows PAUSED, and the wrong-profile alert does not follow for those same instances. The user is told at the moment of the decline, and the agreed rule is "when a second profile opens".
- Re-review, Minor: the version mark in `_lost` was pinned by no test. Kept, because it is the once-per-version bound when the handler comes back without a claim. Now pinned by a test.
- Re-review, Minor: a `claim_step` test name claimed update coverage. Renamed back. No further seat, since this round's changes were Minors only and the review loop converged.
- Cold, related, not adopted: a reclaim does not check that the new owner is Claude.app. Since versions are recorded at claim time, a takeover by another router or OpenSwap build on the same Claude version is reported. Only a takeover after a Claude update asks back, once per version, and the user can decline.

## 2026-12-09: take links back after every Claude takeover

Rulings:
- 2026-12-09, user: when Claude takes `claude://` back, OpenSwap takes it back without a notice, at every Claude launch, not once per Claude version. A takeover by an app other than Claude still pauses with a notice, and a declined or failed claim still pauses. This supersedes the 2026-12-08 ruling above ("asks macOS for it again once per Claude version … a second takeover on the same Claude version pauses") and the #145 rulings it superseded in part, including the 2026-10-28 early-takeover ruling. Why: the Dec 8 premise, that ordinary launches leave the handler held, does not hold. On Dec 9 OpenSwap lost the handler at 12:15 (Default relaunched on unchanged 18.35363.2) and at 20:03 (18.57950.1, the version claimed on at 14:45). Claude 18.57950.2 runs `deep_link:register_client` on every startup with `keepExistingDefault: false`. Every OpenSwap claim in the logs (Nov 5, Nov 13, Nov 26, Dec 8, Dec 9) completed in 1–4 s, so no consent sheet appears on this macOS, and the "never re-prompt" advisor constraint behind the per-version limit doesn't apply here. If macOS ever shows a sheet, declining it pauses as before.
- 2026-12-09, user: the paused-while-shared notice reads "Automatic sign-in is paused, and more than one Claude profile is open, so …". The old wording ("paused while more than one Claude profile is open") read as if a second profile caused the pause.
- 2026-12-09, user ("can't we do that automatically?"): a pause saved by an earlier OpenSwap is dropped once, so no Reconnect is needed after updating. Pauses from earlier versions can't be told apart by cause. A dropped pause that came from a real failure retries one claim, which pauses again with its notice if it fails.
- 2026-12-09, controller: "Claude" means the handler's bundle identifier is Claude's (`com.anthropic.claudefordesktop`), wherever it's installed. The Claude version recorded at each claim is no longer needed, so it's removed.

Review dispositions (first round: a cold seat and a silent-failure seat, both Opus):
- Both seats, Important (reachable: two profiles reopening at login or after an update): Claude registering while a claim-back was in flight completed as a mismatch, which paused links with the PAUSED notice until Reconnect. Fixed: the outcome is extracted as `claim_outcome`. A granted claim that Claude took back counts as "taken" (held, no pause, no notice) while a launch check is still pending to claim it back. With none left it fails as before, so links never stay with Claude unannounced.
- Both seats, Important (narrow reach): `_verify` deferred the claim to the next poll. A None owner or an unreadable profile store in that one poll dropped the takeover with no notice. Fixed: `_verify` runs the claim check in the same poll, through the same error handling as the launch check (`_check_claim`).
- Cold, Minor: a test name overclaimed Reconnect coverage. Renamed.
- Cold, Minor: the `LEGACY_KEYS` comment didn't mention the claimed version. Reworded.
- Cold, Minor, no change: for the disabled, not-needed and quitting cases of `test_no_loss_check_while_the_handler_is_in_flux_or_unneeded`, `_claim`'s own early return also suppresses the notice. `ownership_lost`'s `ended` and `needed=False` branches stay pinned by its unit table.
- Silent, Minor, no change: `MacOSLinks.is_claude` is native plumbing that the fake doesn't exercise. It fails safe: a bundle that can't be read counts as another app, which pauses with a notice.
- Fix-round re-review (one cold seat, Opus): no Critical, no Minor. One Important, low reach: a stale pause while OpenSwap holds the handler (needs a claim reported as failed that macOS applied) now makes a later takeover silent, where `_lost` used to show OWNERSHIP_LOST. It is the consequence of the existing #151 item "A pause is never cleared once OpenSwap holds the handler", so under the one-fix-round budget it is recorded in that item's body, not fixed here. The #151 doc-wording item ("and OpenSwap does not hold them") was folded into this branch's docs edit.
- 2026-12-10, after rebasing onto #311: Codex's re-review raised the same stale-pause finding (P2). The user's merge condition is Codex's approval, so the #151 stale-pause item is fixed here after all, superseding "recorded in that item's body, not fixed here" above. Fix: when the claim check finds OpenSwap holding the handler, it clears a set pause (that item's direction), which covers a pause from an earlier run (quit during the consent sheet, approved later). A claim macOS reports as failed but applied is decided where it completes: `claim_outcome` returns "held" whenever OpenSwap owns the handler, so it never pauses.
- Cold seat on that fix (Opus), Important, adopted: clearing the pause at the claim check alone missed a failed-but-applied claim when Claude retook the links before the 2-second check; the pause then stayed with no claim-back. Fixed by the `claim_outcome` change above. Minors adopted: the docs named only the rare trigger (now "whenever OpenSwap's check finds it holding the links, for example after OpenSwap restarts"), the changelog said "set while OpenSwap still held" (now "left in place while OpenSwap holds"), and the earlier-run test's `owned` row, which the new test covers, is dropped. No further seat: the `claim_outcome` change's input states (applied or not, reported ok or not, owner unreadable, completing during quit, where `_hand_back` reads the real owner) were traced by hand; reverting any part of the fix fails its tests; and Codex reviews the pushed commit before merge.

## 2026-12-10: issue #151 follow-ups outside the links file

Branch `claude/issue-151-followups`, cut from main. The links-file items (stale pause, unknown-handler wait, doc wording) stay with #309.

Rulings:
- User, 2026-12-10, superseding #151's fix direction for the live-token contradiction ("treat it as a mismatch whose note says to sign in to Claude Code again"): when Claude Code's config names this profile's account but its login answers as another, and the config held still through the profile call, setup leaves that login alone and opens a separate browser sign-in for this account. Why: other Claude apps rewrite the config alone (#46), so the login is usually the user's real one. The mismatch note sent people to replace it, and its add path can save the other account's token under this slot when that token has expired (the fail-open in `_reject_foreign_credential_capture`). Code: `verdict` returns "foreign", and `_verify_legacy` returns None, so the existing scratch-folder authorization repairs the slot. A config that changed during the call stays transient.
- Controller: one function, `login_mismatch`, writes both notes. The live branch says "Claude Code's current login" and the saved branch "The saved Claude Code login". Both end "This replaces that login."
- Controller: an answer with the same (or no) email and another organization says "answers for a different organization" and names the profile's organization to choose. A detected profile always has an organization name (`_validate_detection_time`), so there is no fallback.
- Controller: no change for "A sign-in callback can be dropped silently". The premise is refuted:
  - `_toggle_desktop_features` refuses with `SWITCH_OPEN` while discovery is busy.
  - Links reach `receive_signin` only when idle: not busy, updating, blocked or in a modal.
  - Update actions need not busy.
  - Quit sets stopping, so silence is right.
  - `held is None` with sign-in still wanted therefore can't happen. This matches the W5 ruling on F-3 above.

Review dispositions:
- Round 1, one cold seat (Opus). The diff was under 150 lines, so no silent-failure seat. No Critical.
  - Important, fixed: an organization-only disagreement read as "a different account" with no organization to choose.
  - Minor, fixed: the changelog overclaimed that the account is always named.
  - Not adopted: making the config re-read lazy. Its only effect is a torn read failing safe to "failed", and laziness would duplicate verdict's status check.
- Round 2, one cold seat on the fix round (Opus).
  - Important with a Critical-class path, fixed by the user ruling above: the persistent-contradiction mismatch advised replacing a working Claude Code login, in the #46 state. The owner was told before the loop reopened.
  - Important, downgraded with a reason: a switch that rolls back during the profile call can read as settled. Under the ruling, that now opens a sign-in that still links the right account, with no data effect; the race needs a failed config write at that moment. Not filed.
  - Minors fixed: the gate test now keys its expected note on `after or backup`; the changelog and docs wording was rewritten for the new outcome.
  - Not adopted: computing `settled` only on a contradiction (same reason as round 1).
- Round 3, the last cold seat (Opus), on the ruling's change. No Critical. It confirmed that no path writes Claude Code's login or saves a credential under the wrong slot.
  - Important, docs only: the saved-login paragraph still promised a mismatch message for Claude Code's own login, which now gets the separate sign-in. Mapped to Minor, since it is wording with no behavior. Fixed: that paragraph now covers saved logins only.
  - Important, filed in #151 under the budget: a live mismatch with no `accountUuid` in the config and a uuid-only answer still gets the replace-the-login note. It needs a config without an account ID, which current Claude Code and OpenSwap always write.
  - Minors, all fixed with no further seat, since none changes behavior:
    - Neutral wording about the cause, since #46 hasn't confirmed the writer.
    - The changelog narrowed to accounts saved by an earlier OpenSwap, with the organization half only.
    - The new test looks tokens up in a dict and gives the browser a distinct credential, so it pins the repaired slot. It also gains a torn-config row.
    - `login_mismatch`'s bool parameter renamed to `current`.
  - Noted, not adopted: checking the slot's own saved credential before opening a browser. The user ruled for the separate sign-in.

## 2026-12-10: the last two #151 items

Branch `claude/issue-151-last-two`, cut from main after #309 and #311 merged.

Rulings (controller, within #151's fix directions):
- Unknown handler: the wait is bounded by time, `UNKNOWN_OWNER_WAIT` = 120 s past the ownership check (about 150 s after a Claude launch), not by a check count, since the check runs every poll. Past the bound, `ownership_lost` counts an owner macOS cannot name, or cannot read, as taken. `claim_step` waits on an unknown owner only while an ownership check is still `pending` (`verify_at` set), so the claim check `_verify` hands it to reports it lost: `_lost` pauses and shows OWNERSHIP_LOST, whose text ("no longer open in OpenSwap") fits a missing handler. An owner that cannot be read at all ends in `_check_claim`'s SETUP_FAILED. The bound counts from when the check was due, so a wait spent while a claim was in flight or the profile store was unreadable counts toward it. That edge only reports sooner, and Reconnect recovers it. A later Claude launch moves the check and restarts the wait, which is harmless: a launching Claude registers itself, so the owner becomes known.
- No-uuid config: in `verdict`'s live branch, when the config has no account uuid and the answer has no email, an answer that contradicts the profile counts as unvouched and is handled like a contradiction of the config: "foreign" (separate browser sign-in) under a config that held still, "transient" under one that changed. With an email in the answer, or a uuid in the config, the existing rules stand. The docs already say a login that "answers as another" account gets a separate sign-in, so they are unchanged for this item.


Review dispositions (one cold seat, Opus; the diff is under 150 changed lines):
- Important, filed as #313, not fixed here: after a "foreign" verdict, Claude Code's login is still the other account's while its settings name this slot. On the next switch, `_classify_outgoing_credential` cannot attribute a partial answer (no email) and fails open, writing that login over the slot's fresh sign-in. This is the engine's documented fail-open for partial identities. It is pre-existing (before this branch the no-uuid case was a "mismatch" with an unlinked slot, which the switch overwrote the same way), and #311's merged path reaches it with partial answers too. This branch's precondition, settings with no account uuid, needs an old Claude Code. The fix belongs in the switch engine with its own silent-failure seat. It weakens the 2026-12-10 user ruling for partial answers only: with a complete answer, the engine classifies the login as "alien" and never writes it.
- Important by the scale, accepted with no change: an owner that cannot be read at all past the wait shows SETUP_FAILED a second time per Claude launch (once at the 2 s check, once when the wait ends), where it used to show once and then keep checking every second. The second alert accurately reports the check giving up. Reach needs `MacOSLinks.current` to raise persistently, which `URLForApplicationToOpenURL_` doesn't.
- Minors adopted: the changelog line says "after a Claude launch"; the unknown-owner test is renamed to `..._waits_then_counts_as_lost`; `verdict` computes the profile contradiction once.
- Minor, not adopted: no router-level test for an unreadable owner past the wait. The pure-function row pins the decision, and `_check_claim`'s SETUP_FAILED handling is unchanged.

## 2026-12-11: #313, switches backing up another account's login

Branch `claude/issue-313-outgoing-backup`, cut from main.

Ruling (user, 2026-12-11, by starting the #313 task as briefed): `_classify_outgoing_credential` returns "alien" for a partial identity that matches no managed slot and whose uuid the outgoing slot's recorded uuid rules out (a different uuid, or the same uuid with a conflicting organization). The credential is preserved in a safety copy, nothing is written into the slot, and the existing alien warning shows. A partial identity against a slot with no recorded uuid stays "unresolved" (fail-open). This partly reverses the inherited #117 design (upstream commit 26def0a7), which failed open on every partial identity as indistinguishable from schema drift; `test_partial_identity_matching_nothing_falls_open` pinned it, and that test is now `test_partial_identity_matching_nothing_falls_open_only_without_a_recorded_uuid` and covers both cases.
- Why: in the #46 state, the config names slot A while Claude Code's login is account B's. When B's profile answer has no email, the next switch wrote B's login over A's, the poisoning #117 set out to stop. That happens after the Desktop "foreign" separate sign-in (#311, `claude/issue-151-last-two`), and also without it for any slot that records a uuid.
- Drift tradeoff: if the profile endpoint's uuid field ever changed meaning, every switch from a slot with a recorded uuid would now preserve instead of backing up a rotated login. That already happened with complete answers, since an email-and-org match with a conflicting uuid was already "alien". The newly exposed case is drift that also drops email or organization. `_resolved_matches_slot_identity` already condemns on a uuid conflict, so the engine is now consistent with its probe.
- Self-switch side effect: a reconcile whose under-lock classification is now "alien" restores the slot's stored login and reports "Repaired". That is the existing alien behavior.

Review round 1 (cold and silent-failure seats, Opus): neither found a Critical, and neither found an Important caused by the diff.
- Important, pre-existing, folded in by controller ruling and then reverted (see round 2): the lenient org rule lets a sibling slot's login pass as the outgoing slot's. Personal and organization slots of one account share its uuid.
- Important by the scale, filed as #314 (no data effect): a partial answer missing the organization, whose uuid one managed organization slot records, classifies "alien" rather than "foreign". The warning says the login matches no managed account instead of naming the slot.
- Important by the scale, no known state: the uuid fallback compares the stored uuid unstripped. No writer of padded uuids is known, so no change.
- Minors adopted: the table test is renamed `test_partial_identity_classification_by_outgoing_slot_uuid` and asserts `foreign_slot` too. The docstring and ruling say "matching no managed slot". The changelog says which accounts still back up. Not adopted: splitting the two-case fail-open test.

Review round 2 (cold and silent-failure seats, Opus, on the round-1 fold-in): no Critical. The core #313 rule was verified again.
- The sibling fold-in covered only one direction (cold): an organization slot whose personal sibling's login is live, with an answer carrying no organization, still passed as own-rotated. It could also regress (silent): if personal-account answers carry their personal org's uuid, a personal slot saved with org "" beside a Desktop-created slot recording that org would have its own rotations treated as the other slot's and never saved. It also made cached probe verdicts depend on other slots' rows. Which direction is reachable depends on whether `/api/oauth/profile` returns an organization for personal tokens, which the code can't tell. Controller ruling: revert the fold-in, superseding round 1's ruling to fold it in, and file the shared-uuid leniency in both directions with the open question as #315. Per the review-convergence rule, the round's new findings were in code the previous round added, and the other was pre-existing.
- After the revert, the diff is the round-0 code both seats verified, plus the Minors above. No further seat.


## 2026-12-11: #315, slots sharing one account uuid

Branch `claude/issue-315-sibling-slots`, cut from main after #316 and #317 merged.

Evidence (this Mac, organization fields read as yes/no flags only, no values or tokens): Claude Code's live login is a personal account, and its config records an organization uuid named "<email>'s Organization". All three personal slots record an organization. Slots 1 (personal) and 4 (team) share an account uuid and record different organizations. So personal answers carry an organization, and the code's premise that "a missing resolved org is indistinguishable from a personal account" (inherited from upstream) doesn't hold for current answers. The #315 bug needs a slot saved without an organization (older saves, the migration fallback in `engine/slots.py`), or an answer that leaves the organization out.

Rulings (user, 2026-12-11):
- Case 1: a slot recording no organization, whose account uuid another slot records with the answer's organization. The login is that other slot's: kept in a safety copy with a warning naming it, never saved to the slot without an organization. Accepted cost: if the two slots are really one account saved twice, the older copy stops receiving its refreshed login and needs signing in again.
- Case 2: an answer without an organization when several slots share its account uuid. The user asked whether OpenSwap could detect the owner instead of choosing blind. Ruling: tell them apart by the plan each login records (`subscriptionType`: Pro or Max is personal, Team or Enterprise is an organization). When the plan can't single one out (two organizations on one account, or a plan not recorded on the live login or any candidate's saved login), set the login aside with a warning. Accepted cost: if it was the outgoing slot's own refreshed login, that slot may need signing in again.

Implementation: `_uuid_owners(data, uuid, org, credentials, prefer)` in `engine/identity.py` returns the slots a login may belong to. A slot recording the answer's organization wins (`prefer` among duplicate records). Otherwise every slot sharing the uuid whose organization is blank on either side is a candidate, and several are narrowed by plan. The switch classifier and `_resolved_matches_slot_identity` (background resync, auto-restore, `live_credential_owner`) both use it. The probe now takes the resolved login's bytes. An ambiguous answer is "alien" at a switch and unverifiable (None, never cached) in the probe. `_lineage_key` now includes the (slot, organization) pairs of other slots sharing the slot's uuid, so a cached verdict isn't reused after a sibling slot is added, removed or changes organization. A slot whose uuid no other slot shares keeps its previous behavior, including the leniency for a missing organization on either side.

Not done: the warning for an ambiguous login uses the existing "does not match a managed account" text, which is wrong when two managed slots could own it. Added to #314, which tracks naming the slot in that warning.

Review round 1 (cold and silent-failure seats, Opus): no Critical.
- Important (both seats), revisit of the case 1 ruling: an older record with no organization beside a newer record of the same account and organization (re-added, or created by Desktop setup) was treated as "the other slot's login". Its own rotations went to a safety copy. The background check cached False, and the menu showed "belongs to another account — a switch repairs it". Following that advice, or choosing the active slot, set the working login aside and wrote the slot's spent backup over it, signing Claude Code out. Signing in again landed on the newer record (`add_account` matches on email and organization). Ruling (user, 2026-12-11, superseding case 1 as first ruled): an account has one personal organization, so candidates all on personal plans, like the login, are one owner. Personal versus organization plans go to the slot whose plan matches (case 1's sibling outcome stands). Two organization plans, or a plan not recorded, can't be told apart.
- Important (both seats): a self-switch on a login several slots could own restored the slot's backup over it ("Repaired"), which can sign Claude Code out. Fixed with a new classifier kind, "ambiguous": a self-switch returns before any write and isn't reported as repaired; a switch to another slot preserves the login like "alien".
- Ruling (user, 2026-12-11): the warning for "ambiguous" says OpenSwap couldn't tell which saved account the login belongs to. This part of #314 is done here.
- Important (cold), fixed: duplicate records of one uuid and organization, with an answer that leaves the organization out, were ambiguous. Candidates recording the same organization are now one owner, `prefer` when among them.
- Important (silent), pre-existing, fixed: a single no-organization candidate was accepted even when its saved login's plan contradicted this login while other slots share the uuid. It is now ruled out by plan, so the login is "alien".
- Related (cold), pre-existing, fixed: `live_credential_owner` reported "other" for the slot asked about when an earlier duplicate record also owned the login. It now prefers the slot asked about.
- Hardening (silent), folded in: `extract_oauth_data` returns None for JSON that isn't an object, instead of raising from `plan_kind` during a switch.
- Filed as #318, not fixed (no reachable state with current answers, which always carry an organization): costs of the ambiguous path. A sibling backup that can't be read makes the login ambiguous, which sets aside the outgoing slot's own rotation. Plan reads for siblings run under the switch's credential locks. The background check re-probes an ambiguous login every pass.
- Minors adopted: the `_lineage_key` and `_probe_verdicts` annotations and comments describe the sibling component; the stale "indistinguishable from a personal account" and "returned own-rotated above" comments are reworded; a test pins `prefer` with the outgoing slot second; `_login` is one module-level test helper; the changelog says "saved account" and describes the self-switch.

Review round 2 (cold and silent-failure seats on Opus, on d62edf49). No Critical. Both seats found the same Important, in code round 1 added:
- Important, fixed: the classifier returned "ambiguous" whenever several slots could own the login, even when the outgoing slot wasn't one of them (a personal slot active while an org-less team record and the team's own record both match a team login). The self-switch then left another account's login in place, so the card's repair did nothing ("Claude Code's login changed while checking" on every click). It is now "ambiguous" only when the outgoing slot is among the candidates. Otherwise the login is set aside and the slot restored.
- Important, fixed: an ambiguous self-switch printed nothing in the terminal and put no warning in the JSON result. It now prints "Already on Account-N" with the warning "OpenSwap couldn't tell which of your saved accounts Claude Code's current login belongs to, so it was left in place and not written into Account-N.", and JSON results carry the same warning. Wording extends the user's "Say it couldn't tell" ruling to the self-switch case.
- Silent, Important, fixed: the switch-away warning named no recovery step, though the slot may now hold a used-up login. It now ends "If Account-N later cannot authenticate, log in as it and run: openswap add --slot N", as the foreign warning does.
- Silent, latent, no change: `live_credential_owner` can report "other" for a slot whose own verdict is None. Its only UI caller runs after a cached False verdict, so this can't surface.
- Minors adopted: the changelog says only pairs where one record lacks its organization were affected; the `_uuid_owners` and probe docstrings name when the plan check runs and the empty-owner False case; the self-switch test uses the reachable shape (an org-less team record beside the team's own) and covers the terminal.
- Convergence: this round's findings were all in code round 1 added. No further fix round; the fix gets one scoped cold seat.

Final cold seat (Opus, on 6ed52ceb). No Critical.
- Important, fixed: when only other slots could own the login, it was set aside as "does not match a managed account", though a team record matched it. main named that record (foreign, or foreign-synced with no safety copy when its backup already holds the login). Among the owners, the one recording the login's organization is now named, as main did: an org-less sibling may be a duplicate record, but the login is that account's either way. With no such record (two org-less team records), it stays "alien": still set aside and restored, with wording that says no account matches. Tracked in #318 rather than another round.
- Minors adopted: the switch-away test checks the recovery sentence; the `_uuid_owners` docstring reflow; this record's claim about main; the changelog says the self-switch says so.
- Convergence: the finding was in code the previous round added. Folded in without a further seat, since the fix restores main's attribution for this shape and the tests pin both owner shapes.

## 2026-12-11: clearer sign-in link notices

Branch `claude/signin-popup-copy`, cut from main after #316 merged.

The user found the "Claude links no longer open in OpenSwap" notice unclear. It came from the installed 0.4.6: Claude Desktop's auto-update relaunched Claude, which re-registered itself for `claude://`, and 0.4.6 reports every takeover. #309 (merged, unreleased) already claims the links back silently after each Claude launch, per the 2026-12-09 ruling, so that case stops showing a notice once a release ships.

Ruling (user, 2026-12-11): when another app takes the links, the notice names it. Text: "Claude sign-ins and app connections from your browser now open in {app} instead of OpenSwap, so they may open in the wrong Claude profile. To fix it, click ••• next to a Claude profile in OpenSwap's Claude Desktop tab and choose Reconnect sign-in." When macOS names no app, the first sentence says they "no longer come back through OpenSwap". The paused, shared-paused, setup-failed and "Move OpenSwap to Applications" notices point to the same ••• menu instead of "the profile menu". Log reasons are now passed explicitly rather than looked up by message text, which a formatted message can't match.

Review dispositions (one cold seat, Opus; diff under 150 lines):
- Important by the scale, no change: the app is named by its bundle's file name, so another copy of OpenSwap holding the links would read "now open in OpenSwap instead of OpenSwap". Unreachable: "lost" needs the links held in this process, and the shared `menubar.lock` keeps a second copy from running and claiming meanwhile. A copy that claims while this one is quit is claimed back silently at the next start, since `held` is unset in a new process.
- Important by the scale, no change: if the popover fails to attach, there is no Claude Desktop tab to point to. Only on that error path; Reconnect is still in the native profile menu.
- Minors adopted: the declined-claim test asserts the PAUSED notice exactly, and the set-handler error passes its log reason explicitly. Not adopted: tests pinning each log reason, which only the log reads.

Rulings (user, 2026-12-11, asked whether the notice could offer to relink and whether we do our best to prevent it), added to the same PR:
- The notices that Reconnect sign-in fixes (links taken by another app, paused, paused while shared, setup failed) get a Reconnect button that does what the menu item does, without opening a profile. "Not now" leaves sign-in paused, and the notice still says where the menu item is for later.
- When no app is set to open Claude links once the post-launch wait ends, OpenSwap takes them back without a notice, since no app is there to conflict with. A notice shows only if taking them back fails. This supersedes the 2026-12-09 rule that an owner macOS cannot name counts as lost, the #316 notice for it, and the "no longer come back through OpenSwap" wording above, which no notice uses now.
- An app other than Claude that takes the links is still not overridden silently: it may be a link router the user chose, and both apps would keep taking the links from each other. Unchanged from 2026-12-09.

Review dispositions for the Reconnect button and the quiet claim (cold and silent-failure seats, Opus). No Critical.
- Cold, Important, fixed: the unreleased #316 changelog line still said OpenSwap pauses with a notice when no app holds the links. Reworded to the new behavior.
- Both, Minor, adopted: three stale comments on the unknown-owner wait; the test fixture now chooses Reconnect inside the notice, as the app does, and covers the unreadable-profile-store notice; a test name.
- Cold, Minor, not adopted: the "Move OpenSwap to Applications" notice keeps the app-wide "openswap" title, since it has no Reconnect action. Silent, Minor, not adopted: log lines telling a notice's Reconnect from the menu's, and an unknown owner's claim from a first claim; the outcome lines already show what happened.
- Silent and cold, checked and clean: the button runs inside the modal after each caller has set its state, the timer can't run during the modal, no path makes a second request, and an unknown-owner claim that fails ends paused with one notice.

## 2026-12-11: naming a set-aside login's possible owners (#314, #318 item 4)

Branch `claude/set-aside-warning-owner`, cut from main after 0.4.8.

Ruling (user, 2026-12-11, "Yes, fix it here" on fixing the switch warning that calls a saved account's login unmanaged):
- Only the report of a login set aside as "alien" changes. A new `_unmatched_kind` looks at the slots recording the login's account uuid through `_uuid_owners`, which accepts a missing organization on either side (#314). One owner whose saved plan doesn't contradict the login is named, as `foreign` or `foreign-synced`. Several that organization and plan can't tell apart give a new outcome, `ambiguous-foreign`, which is routed like `alien` (#318 item 4). This widens #314's fix direction ("attribute only when exactly one slot records that uuid") to several slots told apart the way the outgoing slot's siblings are since #315.
- The `ambiguous-foreign` warning extends the #315 ruling "say it couldn't tell" and names the slots: "OpenSwap couldn't tell which of your saved accounts the live login belongs to: Account-2 or Account-3. It was preserved and not written into Account-1. If one of them later cannot authenticate, log in as it and run: openswap add --slot <its number>".
- The classifier returns its owner slots as a list: one for `foreign` and `foreign-synced`, several for `ambiguous-foreign`, none otherwise.
- Whether a login is written into the outgoing slot never changes. Main's attribution runs first and unchanged, including its exact (uuid, organization) match and the fail-open for partial answers against a slot with no recorded uuid. Checked by comparing main and this branch on every two-slot state and a million random three-slot states (uuid, organization, email, saved plan, a backup holding the login's lineage; answers with and without email, organization or uuid): the only differences are `alien` becoming `foreign`, `foreign-synced` or `ambiguous-foreign`. `foreign-synced` skips a safety copy, since that slot's backup already holds the login.
- Cost carried into #318: when a login is unmatched and several slots record its uuid, `_unmatched_kind` reads their saved logins' plans under the switch locks (item 2), and an unreadable one counts as a possible owner (item 1). Both affect the warning only.

Review round 1 (cold and silent-failure seats, Opus) on the first version, which replaced main's exact (uuid, organization) match with `_uuid_owners` for every login. No Critical with a reachable state.
- Silent, Critical by effect but needing a partial answer, which current Claude answers never are: with several org-less slots sharing the login's uuid whose plans all contradict it, and an outgoing slot with no recorded uuid, the plan filter left no owner, so the login was backed up into the outgoing slot where main set it aside. Fixed by the restructure above.
- Silent, Important, partial answers only: an outgoing placeholder slot's own refreshed login was set aside and blamed on a sibling, where main backed it up. Fixed by the restructure.
- Both, Important, reachable with complete answers: a lone org-less record whose saved plan contradicts the login was named as its owner (the plan check is skipped when one slot records the uuid); and a record holding the login's exact organization lost to an earlier org-less duplicate, or to a plan filter. Fixed: main's exact match runs first, and `_unmatched_kind` checks a single owner's plan.
- Minors adopted: the `alien` and `foreign-synced` docstrings; a leftover `foreign_slot` name in a test; an over-long assert. Not adopted: a list form for three or more names ("Account-2 or Account-3 or Account-4" is clear enough for a rare case). A table row that passes on main too is kept as a guard.

Review round 2 (one cold seat, Opus, on the restructure). No Critical. Its own fuzzing of main against the branch agrees: only `alien` results change, to `foreign`, `foreign-synced` or `ambiguous-foreign`, and no state changes whether a login is written into the outgoing slot.
- Important by the scale, pre-existing, no reachable state: with an answer that leaves the organization out, main's exact fallback names the first org-less slot recording the uuid, with no plan or sibling check, before `_unmatched_kind` runs. Routing it through `_uuid_owners` could empty the owners and fall open, the round 1 Critical. Filed as #318 item 5. The changelog's claim about such answers is dropped. The test row pinning that state's main result stays, as the guard that the login is set aside and not backed up.
- Important by the scale, downgraded with a reason (no wrong output): two records of one uuid and organization beside an org-less third are named together ("Account-2 or Account-3"), where without the third one is named. The text is true either way, and reaching it needs duplicate records of one organization. Not changed.
- Minors adopted: a stale "treat as alien" comment, a missing word in the helper's docstring, an inexact comment on `_uuid_owners`' plan check, and the switch test now asserts the possible owners' backups are untouched. Not adopted: removing the organization filter duplicated at the caller (it decides main's own-slot attribution), and the second read of a single owner's backup (set-aside path only).
- No further seat: the fixes after round 2 are comments, a docstring, changelog text and a test assert.
