# Plan 030 follow-ups: record

The findings plan 030 deferred, fixed after its rollout, plus the first directory listings. Plan 030's own record is [`030-assistant-steerable-sessions-record.md`](030-assistant-steerable-sessions-record.md). The tracking issue is mar3co/opentag#524.

## Scope

| Task | Issues | Repo and branch | Review seats |
|---|---|---|---|
| F1 Database fixes and text | mar3co/opentag#525, #527, #531, #536, #537, #538 | OpenTag `claude/030-fu-sql` (one migration), plugins `claude/030-fu-skill` | cold, silent-failure (concurrency, grant ends) |
| F2 iPhone Tasks tab | mar3co/opentag#535 | OpenTag, after F1 | cold |
| F3 Hosted-session fixes | mar3co/openswap#273, #274, #275, #276, #277 | OpenSwap `claude/030-fu-attention` | cold, silent-failure |
| F4 Task sandbox signals | mar3co/openswap#272 | OpenSwap `claude/030-fu-sandbox` | cold, containment |
| F5 Windows timing tests | mar3co/openswap#143 | OpenSwap, after F3 | cold |
| D Directory listings | none | Claude, ChatGPT, Muse, Grok | none |

Implementers run on Opus (the session's ruling).

## Dependency graph

- F1 and F2 share the one OpenTag worktree, so they run one after the other. F1 adds a migration, so no other OpenTag lane is open while it runs.
- F3 and F4 both change `claude_exec.py`, in different functions (F3: refusing a session at launch; F4: the sandbox profile). They depend on nothing the other changes, so they run as parallel lanes and merge one at a time.
- F5 edits tests that F3 may also edit (`test_worker_remote.py`), and may change runtime code, so it runs after F3 merges.
- F1's skill text and the plugins version go out in one plugins PR.

## Rulings

- **R1 (2026-12-08).** The owner asked to list OpenTag in all four directories (Claude, ChatGPT, Muse, Grok), starting with Claude. Nothing had been submitted before: the claude.ai Personal, VirtualShield and Ads Online organizations had no OpenTag submission, and the public directory didn't list it. The controller prepares and fills each submission. Declarations, terms and credentials are the owner's.
- **Directory status (2026-12-08).**
  - **Claude, plugin bundle.** A draft is saved under Personal: `mar3co/opentag-plugins`, path `opentag`, branch `main`, auto-publish on. Validation passes with warnings that don't block a first version:
    - four listing-only fields;
    - a false credential finding on the skill's "pass `next_before`" wording.

    mar3co/opentag-plugins#8 gave the listing its display name, links and icon location (1.1.1). The data handling answers come from the live privacy policy and terms:
    - personal data: reads and stores;
    - sends to no other service;
    - retained longer than 30 days (messages 30 days, task records longer);
    - not for under-18s.

    The compliance step (contact email, plus agreeing to the Directory Terms and three statements on the organization's behalf) is the owner's.
  - **Claude, MCP connector.** Exercise every tool on isolated test data before the test declaration.
  - **ChatGPT and Muse.** Each needs the owner's sign-in, SecureSuite LLC's business verification, and a review account with a paired sample Mac.
  - **Grok.** The single form at `x.ai/bot/marketplace/submit-a-plugin` takes the endpoint. Submitting accepts Cursor's Marketplace Publisher Terms. Third-party write-ups of those terms say listed plugins must be free to users and their open-source components permissive, with no GPL, AGPL or LGPL. OpenTag and the plugins are AGPL-3.0-only.
  - **Review accounts.** Production has four `example.com` accounts named for review, created 2026-11-22 and 2026-11-25. No record of their purpose or credentials was found.
- **R2 (2026-12-08).** mar3co/opentag-plugins#7 raised the plugins to 1.1.0, because a pinned `version` keeps marketplace installs on their cached copy. Each later skill change raises the version again.
- **R3 (2026-12-08).** The owner approved submitting Claude's plugin listing with the account email as the contact, and the four compliance statements. It was submitted the same day, at `main` `f717bb7`, and is waiting for Anthropic's security scan.
- **R4 (2026-12-08).** The owner asked to submit to Grok and will settle the Publisher Terms (AGPL, free use) right after.
  - The form is filled in: publisher OpenTag (`opentag`), endpoint `https://opentag.me/mcp`, targets Grok, Grok Bot and Cursor. The description says "Published by SecureSuite LLC".
  - The testing steps use the connector review pair (Morgan signs in; Rowan's agenda message is unread).
  - The owner adds the password, ticks the tested box, and submits. The controller never types a password.
- **R5 (2026-12-08).** The owner confirmed the four `example.com` review accounts are ours. The connector pair (`rowan`, `morgan`) are contacts with a demo exchange but no paired Mac. `app-review-casey` has a paired Mac.
- **R6 (2026-12-08), #538.** `allow` needs `tool_name` plus an input preview or a description. This follows plan 030's ratified rule that `allow` is listed only while the call it allows is shown.
  - Hosted Edit and Write prompts often carry `tool_name` alone today, so F3 adds the input preview to hosted prompts (folded into F3 as item 6).
  - Corrected 2026-12-08 by F3: `main` already builds `input_preview` for hosted prompts (`_hosted_prompt` uses the hook's own builder). The pre-dispatch claim that only hooks set it was wrong, so a Mac on 0.4.6 keeps `allow` for hosted Edit and Write prompts. F3 item 6 only tightened a test and the docs.
- **R7 (2026-12-08), pre-dispatch checks.**
  - **F3:** all five items were rewritten from the check (`followups/f3-check.md`).
    - #273 holds `applied` until Claude Code acts.
    - #274 is fixed at the source: no hosted fields once they would be refused, and the ladder is unchanged.
    - #275 covers every hold in force, and an open prompt still waits.
    - #277 keeps every hosted close.
  - **F1:** items 1–5 were rewritten from the check (`followups/f1-check.md`), under one rule: never confirm on a Mac's behalf in a way its later reconcile refuses.
    - #525 changes only what the database can prove.
    - #527 is narrowed to `poll` and new work.
    - #531 makes "ended" permanent for every key-expiry path, and the Mac's reconcile is still accepted.
    - #531 touches grant revocation, so F1 gets its one re-pass.

## Ledger

- **F4 (mar3co/openswap#272).** Commit `b4201fa1` on `claude/030-fu-sandbox`.
  - The sandbox profile adds `(deny signal)` and `(allow signal (target same-sandbox))`.
  - Three containment tests; the first fails on the old profile.
  - Full suite: 8379 passed, 13 skipped.
  - The controller added one sentence to `docs/worker-protocol.md`.
  - Codex: no gap; its own sandbox already has the rule.
  - The implementer raised one out-of-scope point: Codex's `auto_review` can approve commands outside Codex's sandbox. It is filed for a ruling.
  - One cold seat (under 150 lines). No Critical or Important findings, three Minors, which the controller fixed:
    - deleted the worker-side test, which can't fail for any profile change because Seatbelt checks only the sender;
    - the second-sandbox target now waits until its profile is in force;
    - the doc's signal sentence now follows the ssh sentence.
  - No re-review seat: the fixes change only tests and docs, and the suite was re-run (8378 passed, 13 skipped). Commit `97e9c2b9`, pushed.
- **F1 re-pass (2026-12-08), the round's single re-pass.**
  - Items 1 and 4: no problem. A later claim on the same Mac row is sound proof for OpenSwap; the docs note what a third-party worker loses.
  - Item 2: narrowed to `poll` alone, so submit and start keep the online reading the app shows. The readmission gate reads the heartbeat-only time.
  - Item 3 gained four rows:
    - both `pair` branches, pinned;
    - a session still admitted when every key expired ends at the reconnect;
    - still ended after a provisional `reconcile interrupted`;
    - `stale_epoch` ahead of every `lease_lost` branch.
  - The OpenSwap doc and reference service line for a same-registration session `stale_epoch` went to F3 as item 7.
  - F1 dispatched to a fresh Opus implementer.
- **F3 (mar3co/openswap#273–#277).** Commit `c889e29b` on `claude/030-fu-attention`.
  - Items 1–7 are done; every outcome row has a test that failed before the fix.
  - Full suite: 8399 passed, 13 skipped (baseline 8376).
  - About 470 changed lines on a concurrency path (the report lock), so the first review has two seats: cold and silent-failure, both on Opus.
  - Out of scope, from the implementer:
    - The reference server refuses `assistant_replies_enabled` without `attention_origin`, where OpenTag accepts it. The worker never sends it unacknowledged. It is folded into a fix round if one runs, otherwise filed.
    - A crash in the microseconds between writing a verdict and saving the queued `sent` leaves the reply unacknowledged. Not reachable in practice; noted only.
- **F3 review (2026-12-08).**
  - Silent-failure seat: two Importants, both new with this diff:
    - a failed capabilities send while the gate flips off and back on leaves hosted sessions off on the Mac while OpenTag keeps offering them, until the Mac registers again (reproduced by the seat's probe);
    - the report lock holds the sync thread while a report stalls on an unresponsive folder.
  - Cold seat: no Critical or Important. Two doc Minors:
    - the general `item_closed` definition lacks the hosted withdrawal case;
    - the same-registration `stale_epoch` text describes OpenTag behavior from F1.
  - **Release order:** OpenTag's F1 deploys before OpenSwap 0.4.7 is published.
  - **Unverified assumption, ledgered:** `applied` on a state change away from `requires_action` assumes Claude Code sends `control_cancel_request` before that state frame when it withdraws an unread answer. Only a live run shows the order, and the window is milliseconds. The live check doesn't probe it.
  - Fix round 1 (`followups/f3-fix1-notes.md`) went to the same implementer, resumed at 292,642 tokens of context (under 400k).
- **F3 fix round 1.** Commit `af688e11`.
  - The failed-send marker now forces a resend of the current set.
  - The withdrawal takes the report lock without waiting, and skips to a later pass when a report holds it.
  - The two doc Minors are fixed.
  - Full suite: 8403 passed, 13 skipped. Each new first-row test fails on `c889e29b`.
  - One cold seat on the fix diff (124 lines).
- **F1 (mar3co/opentag#525, #527, #531, #536, #537, #538).**
  - Commits: OpenTag `c7c062ac` on `claude/030-fu-sql`, plugins `f5e83bf` on `claude/030-fu-skill`.
  - One migration, `20261211090000`: two columns, `last_heartbeat_at` and `key_lapsed_at`, and seven copied functions. Only about 54 lines differ from their sources (`followups/f1-review/functions.diff`).
  - New pgTAP file with 124 assertions; 35 of them fail on the old functions, covering every changed row. The #536 race was shown failing then passing with a two-session script outside CI.
  - Gates:
    - pgTAP: 60 files, 3,709 assertions;
    - portal: 732; core: 1,209;
    - lint and typecheck clean;
    - plugin checks pass.
  - `main` gained two iOS-only commits (#553, #554) since the base. No file overlap, so the branch rebases before the PR.
  - First review: cold and silent-failure seats on Opus.
  - Out of scope, from the implementer:
    1. A confirmed session's renew still answers `lease_lost`, as today.
    2. Two narrow #525 cases:
       - a job abandoned after a cursor conflict, then canceled before a later claim, stays unconfirmed;
       - 90-day retention can delete the proving claim.
    3. #538's rule also removes `allow` from the owner's own items whose detail has only `tool_name`.
    4. The portal tells assistants "This connection was disconnected in OpenTag." for all three `unauthorized` causes. That is a copy decision for the owner.
- **F3 re-review of fix round 1: no Critical or Important.** Three Minors:
  - the general `item_closed` clause and the `_capabilities_sent` comment, both fixed by the controller in `0aa70aef`;
  - the `gate_still_off` cases pass on the parent too. They stay as regression coverage for row 2.
  - The seat's mutation checks show the stall test and both `gate_back_on` cases fail without the fix.
  - F3 is review-settled, and `claude/030-fu-attention` is pushed.
- **F1 review.**
  - **Silent-failure seat: one Important (reachable, rare).** #525's cancel-list rule cuts off OpenSwap's only retry for confirming a binding it abandoned after a `cursor_conflict`: openswap `remote.py:1104-1121` and `:1321-1355` rely on the service listing the job until it is confirmed.
    - Everything else probed fails safe: the reopen lock (a two-session probe with no deadlock), pair maintenance, `stale_epoch` ordering, null `last_heartbeat_at`, wake cancels, and the allow rule on owners' items (every OpenSwap allow path sends an input preview or description).
  - **Cold seat: no Critical or Important.** It confirmed each copied function differs from its source only as `functions.diff` shows, and reproduced the wake race failing on the old trigger and passing on the new. Three Minors:
    - test x6 passes vacuously;
    - "no wake while notices are off" overstates the code, since a wake queued before the switch still goes out;
    - the doc list of readmission-as-heartbeat readers is incomplete.
  - **Fix round 1** (`followups/f1-fix1-notes.md`):
    - #525 keeps listing what the Mac itself abandoned, or the change comes out and #525 closes with that reason;
    - the three Minors are fixed.
  - The same implementer was resumed at 299,578 tokens of context.
  - No pre-dispatch check: the ruling touches no money or entitlement, and it restores pre-F1 behavior for the affected state.
- **F1 fix round 1.** Commits: OpenTag `8f409910`, plugins `3d93bb4`.
  - #525 kept with a discriminator: a new `reconciled_at` column, backfilled from the 90-day audit log.
  - Test x6 is fixed, and a `claimed()` helper now raises if a start returned no job, which caught a second silent pass.
  - The notices wording and the doc lists are fixed.
  - Gates: pgTAP 3,719 assertions; portal 732; core 1,209; plugins pass.
- **R8 (2026-12-08), controller, a revisit of R7's #525 row: take #525's change out; mar3co/opentag#525 closes without a code change.**
  - The discriminator costs a column, a production backfill from the audit log and a heartbeat rule, only to remove a stale ID that OpenSwap ignores. The grant-end lock already skips cancelled jobs.
  - It still left two abandoned-job cases out of the list: a reconcile refused as final, and one older than the audit window.
  - Listing until confirmed is OpenSwap's retry channel for abandoned bindings, and keeping it is the only option with no gap.
  - Fix round 2 (`followups/f1-fix2-notes.md`) went to the same implementer, resumed at 358,813 tokens (under 400k).
- **F1 fix round 2.** Commit `69e72451`.
  - #525's change is fully removed: no `reconciled_at`, no leave-out rule. The controller confirmed the heartbeat's `cancel_job_ids` query is identical to `20261210090000`'s.
  - The abandoned-job case stays pinned (assertions 7 and 8).
  - Gates: pgTAP 60 files, 3,710 assertions; race script passes; portal 732; core 1,209; plugins pass.
  - Re-review: one cold seat on the combined fix diff (196 lines).
- **F1 re-review: no Critical or Important.** Two Minors, both fixed by the controller in `2ad6ec92`:
  - a repeated cancel-list assertion with a wrong name, removed;
  - the cap of 100 per heartbeat added to the doc sentence.
  - The file passes 124 of 124 on a fresh build.
  - The seat's mutation check confirms that putting back c7c062ac's rule fails the cancel-list test.
  - **F1 is review-settled.** It rebased cleanly onto `origin/main` (`a152859d`, iOS-only commits) and is pushed: OpenTag `claude/030-fu-sql` and plugins `claude/030-fu-skill`.
  - mar3co/opentag#525's body now states R8. It closes when the F1 PR merges.
- **F2 (mar3co/opentag#535).** Commit `de63b9de` on `claude/030-fu-app`, cut from `a152859d`.
  - The keep-or-show decision is extracted as `TaskRead.keepsValue` and tested over 13 errors × 3 states. It fails on a stub of the old rule, and two mutations fail too.
  - Every re-read of a shown detail now keeps the detail and the draft on a passing failure.
  - The Tasks tab's sign-out runs in its own task.
  - Gates: 323 Swift tests and 24 UI walkthroughs pass.
  - The implementer found an older bug: overlapping `forgetSignIn` calls can lose "OpenTag signed you out".
- **R9 (2026-12-09), controller:** the implementer's suggestion is adopted and folded in, not filed.
  - `AppModel` runs one sign-out at a time, and every caller waits on it. This fixes #535's first item for all 12 callers, where it was fixed only for the Tasks tab before, and the lost message too.
  - Round 2: `followups/f2-fix1-notes.md`, same implementer, resumed at 158,385 tokens.
  - No pre-dispatch check: there is no money or entitlement ruling, and the outcome table preserves today's messages.
  - Review: a cold seat plus a silent-failure seat (sign-out and concurrency), on both commits.
- **F2 round 2.** Commit `5d7e5dd1`.
  - `AppModel` keeps one in-flight sign-out task, the same pattern as `TokenManager.refresh`, and every caller awaits it. `TaskReadView`'s wrapper is removed.
  - No unit test: the behavior lives in `AppModel`'s private state, and `AppModel` isn't in the test target. Ruled acceptable; the review seats verify it by reading.
  - Unit tests: 323 pass.
  - Walkthroughs: 4 of 24 fail after a mock sign-in. The unchanged `de63b9de` tree fails the same 4 the same way under machine load of 160–300 (another session's UI tests), and passed all 24 in round 1. The controller re-runs them on a quiet machine before the PR.
- **R10 (2026-12-09), controller:** fold in the implementer's reported gap. A `forgetSignIn` that starts after another finished clears the refusal message; it is reachable through contacts `fail()`.
  - Round 3: `followups/f2-fix2-notes.md`, same implementer, resumed at 234,542 tokens.
  - The review seats run on all three commits.
- **F2 round 3.** Commit `b8ec4b75`.
  - `forgetSignIn` returns at once when the app is signed out and nothing is stored. An unreadable keychain still gets the full sign-out.
  - Unit tests: 323 pass.
  - Walkthroughs: 9 of 24 fail, all timed waits, at machine load of 58–195. They run in mock mode and never reach this code. The controller re-runs them on a quiet machine.
  - The implementer found that stale callers can sign out a newer sign-in: contacts `fail()` has no generation check, and there is the `signIn()` store gap. The fix is caller-side and outside this change. It was added to mar3co/opentag#428 as item 7, next to item 3's related race, rather than filed separately.
  - Review: a cold seat plus a silent-failure seat (sign-out and concurrency) on `a152859d..b8ec4b75` (57 lines).
- **F2 review.**
  - **Cold seat:** one Important, three Minors.
    - Important (older code, partly fixed by the diff): a sign-out waiting up to 30 s on the revoke then runs `becomeSignedOut`/`showRefusal` against a sign-in that changed meanwhile. That loses the refusal message after `confirmSignIn` or the owner's own "could not be reached" message, and it signs out a new sign-in (mar3co/opentag#428 item 3 for this path). Reachable on a 401 after a successful refresh.
    - Minors: the guard decision is untested; the mock-mode doc overstates; the `keepsOnPassingFailure` doc wording.
  - **Silent-failure seat:** the same race, plus one Important. A kept detail hides refresh failures, including lasting URLErrors (cellular off, certificate, captive portal), and plain tasks never retry.
- **R11 (2026-12-09), controller, revisits the controller's earlier call (keep the detail silently, which #535's fix direction also implied):**
  - A kept detail shows a "Couldn’t refresh" line with the error's message, cleared on the next good read. The draft stays.
  - Evidence: `isPassing` counts lasting URLErrors, and plain tasks have no 5-second loop.
  - The copy follows the existing "Couldn’t load tasks". The owner can overrule.
- **F2 fix round:** `followups/f2-fix3-notes.md`, same implementer, resumed at 256,594 tokens.
  - No pre-dispatch check: there is no money or entitlement ruling, and the round is small.
  - A scoped re-review follows.
- **F2 fix round.** Commit `d14a1cdc`.
  - **A:** `RefusedSignOut.continues(from:stored:now:)` is checked before `forget()` and again after the revoke. The sign-out stops if the app signed out another way or a new sign-in completed meanwhile.
  - **B:** that decision is tested in 9 states; the changed-sign-in rows fail on the round-3 rule. Both docs are fixed.
  - **C:** a "Couldn’t refresh: <message>" line appears as the detail's first row, orange, matching `Views.swift:293`'s "Could not refresh".
  - Unit tests: 324 pass. The same 9 walkthroughs time out at load around 270.
  - Two narrow gaps remain:
    - A stale call landing between a new sign-in's token store and the app marking it can still delete the new tokens, because `forget()` deletes whatever is stored.
    - The owner's own `signOut()` race.
    - Both were added to mar3co/opentag#428 (items 3 and 7).
  - Re-review: one cold seat on the fix diff (163 lines).
  - The controller is re-running the 9 walkthroughs alone. The load comes from other sessions' rspec suites and a WebDriverAgent device run.
- **F2 re-review.** No Critical. One Important and one Minor.
  - **Important:** the guard checks the app's sign-in state, but `forget()` deletes whatever the keychain holds, and `signIn()` changes the keychain before the app's state. A refusal sign-out racing "Sign in again" for the file lock can delete and revoke the new sign-in.
    - It is the same gap the implementer reported, and is now detailed in mar3co/opentag#428 item 7.
    - Under the reach rule it is a race measured in milliseconds, so it is filed rather than given a round. The convergence rule also applies: the finding is in code the previous round added.
  - **Controller fix, not a round:** the seat's one-line fix (capture `start` before `Task {`, so a queued `startOver` can't become the starting point) and the Minor (scope "A message showing stays" to the stopping case).
    - That is 2 changed lines with no seat. The capture is synchronous on the main actor at the caller's own check, which is what the callers' generation checks assume.
- **Walkthroughs.** The 9 failures repeat when run alone. The failure screenshot shows Sessions with "Checking" still spinning, so refresh never returned. It is past `lastUpdated` and awaiting `setBadgeCount` or `activities.updatePreviews`, so `didSignIn` never lands on Contacts.
  - Not this branch: `de63b9de` touches only the Tasks files and fails the same way, and passed all 24 on a fresh simulator in round 1.
  - Check run: the full suite on a brand-new simulator.
- **F2 walkthroughs, settled.** On a brand-new simulator, the full suite on the final tree passed all 324 unit tests and 19 of 24 walkthroughs. The 5 that failed were all landing waits after a sample-data sign-in.
  - Controls on that same simulator, a minute apart:
    - unmodified main `a152859d` failed 1 of those 5 (`AgentSetupTests…LandsOnContacts`);
    - the branch tip `2efde0e7` passed all 5.
  - The failures are load-sensitive timeouts (8 s waits on a refresh that awaits system calls) under other sessions' load of 55–280, not this branch.
  - Every walkthrough has passed on the final tree. The check simulator is deleted.
  - **F2 is review-settled.** `claude/030-fu-app` is pushed: `de63b9de`, `5d7e5dd1`, `b8ec4b75`, `d14a1cdc` and `2efde0e7`.
- **F5 (mar3co/openswap#143, #250).** Commit `6b57073a` on `claude/030-fu-timing`, based on `0aa70aef`.
  - 14 failures traced, each to a fixed wait, a timing bound or a loopback wall-clock window. No worker race.
  - Fakes now hold until released, waits share `WAIT = 20`, and a `patient_loopback` fixture stretches the reference service's bounds.
  - The only `src` change is a `REQUEST_TIMEOUT_SECONDS` constant, with the same value of 5.
  - Gates: full suite 8,403 passed and 13 skipped. Under forced load, 50 repeats of each target gave 897 passes and 3 failures. The 3 are background polling's `WAIT` waits on a starved runner, with no wrong outcome; accepted.
  - Its evidence supports making `test-windows` blocking after a run of green jobs. That is the owner's decision.
  - **Filed as mar3co/openswap#291** (Important, reachable, a status ruling): one transient failure marks the worker offline, and a launch in that window fails the job for good as `worker_disabled`. Verified in `remote.py` `_record` and `launch_allowed`, and in `runtime.py` `_finish_unlaunched`.
  - **Suggestion declined:** finishing a job abandoned before commit as unlaunched rather than INTERRUPTED. It is low value, and it changes pinned outcomes in concurrency-sensitive code.
  - Review: one cold seat on the diff (262 lines, mostly tests).
- **F5 review (cold seat).** No production change and no fixture leaks.
  - **Important, test-only:** the shutdown branch's wrapper swaps in its own pre-set event. It no longer pins that the runtime passes its shutdown event to `_launch_fence`, and a fence that ignored shutdown would hang until `runtime_limit_s=600`. This counts as a lost regression guard and gets a round, because the fix is cheap.
  - **Six Minors, riding along:**
    - fakes that hold for exactly `WAIT`;
    - four comments that say more than the code (the guard consequence, `WAIT`'s scope, urllib's per-socket timeout, and the e2e fixture's scope);
    - the e2e `finally` skipping `server.shutdown()`.
  - **Accepted:** the cadence tests drop the per-gap bounds and keep only "no coupling to the stalled request".
  - Fix round 1: `followups/f5-fix1-notes.md`, same implementer, resumed at 315,082 tokens.
- **F5 fix round 1.** Commit `3a62b009`.
  - The fence test pins the event identity and bounds the run at `WAIT`. Both mutations fail it.
  - The fakes hold for `HOLD = 3 * WAIT`.
  - `test_worker_remote.py`'s hard-coded waits moved onto `WAIT`, and the comments are fixed.
  - The reference handler's timeout moved to `Handler.timeout = 5`, so the e2e fixture can stretch it.
  - The e2e `finally` shuts the server down before it asserts.
  - Gates: full suite 8,403 passed and 13 skipped; the fence test repeated 500 times under load passed.
  - Re-review: one cold seat on the fix diff (137 lines), with the reference-server change called out.
- **F5 re-review.** No Critical, and no production or reference-server change. `Handler.timeout` was verified identical, live.
  - All findings are test-only or comments, none reachable on production. Under the convergence rule there is no further round; the controller fixed them in `e118ddf0`:
    - the e2e polling thread is a daemon;
    - the two pairing tests' short holds and joins move onto `HOLD` and `WAIT`;
    - the fence test joins the runner after its `finally`, and two of its comments are corrected;
    - the "request timeout" wording in `remote.py` (two docstrings) and `docs/worker-protocol.md` now says per socket step.
  - Full suite: 8,403 passed, 13 skipped. That is 17 changed lines, with no seat (mechanical and test-only).
  - **F5 is review-settled.** `claude/030-fu-timing` is pushed, based on `claude/030-fu-attention`.
- **2026-12-09: PRs open, at the owner's go-ahead ("Yes, open all six").**
  - Before opening, every branch was rebased onto current main.
    - OpenTag main had gained `20261211090000_mcp_oauth_source_limits` (the same version as F1's migration) and `20261212090000_mcp_oauth_device`, both already applied in production (checked read-only). F1's migration is renumbered to `20261213090000`; neither new migration touches its seven functions.
    - Rebased F1 gates: 141 migrations; 62 pgTAP files, 3,898 assertions; types match; portal 762; core 1,213; typecheck; lint.
    - OpenSwap main had gained plan files only. Suites: timing branch (it contains attention) 8,403; sandbox 8,378.
  - Bookkeeping correction: the sandbox fix closes mar3co/openswap#272 and the hosted-session fixes close #273–#277. mar3co/opentag#524's body had them swapped and is fixed; the commits were always right.
  - PRs:
    - mar3co/opentag#566 (F1, migration `20261213090000`);
    - mar3co/opentag#567 (F2);
    - mar3co/opentag-plugins#9 (1.1.2, merges after #566 deploys);
    - mar3co/openswap#296 (F4);
    - mar3co/openswap#297 (F3);
    - mar3co/openswap#298 (F5, stacked on #297, not yet `gh stack link`ed).
- **2026-12-09: PR review.**
  - **mar3co/opentag#566:** Codex found nothing. The Supabase preview branch applied every migration.
    - The controller found its own slip: the renumber commit staged only the file move, so the runbook line still named `20261211090000_assistant_session_fixes.sql`. Fixed in `15961d68`; no other reference to the old name remains.
  - **mar3co/opentag#567:** Codex raised one P2. A `forgetSignIn` for a newer sign-in that arrived during an older sign-out joined it, and the old sign-out stopped at its guard, so the new refusal was dropped. The app then stayed on signed-in screens.
    - Both F2 seats had noted it as narrow; adopted because the fix is small.
    - Fixed in `d3da611b`: a call joins a running sign-out only when made on the same sign-in; otherwise it waits, then runs its own. Unit tests: 324 pass on a fresh simulator.
    - **Cold seat:** no Critical.
      - Its Important (a stale refusal at an unguarded caller now waits, then signs out a new sign-in) is #428 item 7's stale-caller case with a wider window. It is narrow, so it was added to #428 rather than given a round.
      - Its Minor doc wording is fixed.
      - Its "extract and test the join decision" is declined: the branch is a single `Equatable` comparison, and a test would only assert `==`.
    - Replied on Codex's thread and resolved it.
- **2026-12-09: merges, under the owner's go-ahead.**
  - **mar3co/opentag#567** merged (`ed29a29e`).
  - **mar3co/opentag#566** merged (`f9f9cc6c`).
    - Production applied `20261213090000` after `20261212090000`, checked read-only.
    - The portal deployed for both merges.
  - **mar3co/opentag-plugins#9** merged.
  - **#296** merged (`56cf07dc`).
  - **#297:**
    - Conflicted with main after #296, in `CHANGELOG.md` only: both PRs added "Fixed" lines, and the resolution keeps both. `claude_exec.py` merged cleanly.
    - Rebased onto main; the suite passed on the merged tree (8,405 tests), and so did CI. Merged (`0cc71cd9`).
    - No conflict-hunk seat: the only hand-resolved hunk is changelog text kept from both sides, with no code.
  - **#298:**
    - Retargeted to main before #297 merged.
    - Rebased with `--onto origin/main 82b73e28` (clean); the suite passed (8,405 tests).
    - GitHub started no CI on the push, because the PR still showed #297's conflict. Closing and reopening it started the run. Merged (`55f9b131`).
  - **This record (#299):**
    - Its first `test-windows` run failed `test_configured_background_polling_loop`, a pairing test, on a main without #298. #298 adds `patient_loopback` to exactly that test for #143 and #250.
    - Rebased onto main with #298, then merged.
  - **Plan 029's record** (`claude/029-record`, never opened as a PR) opened as #300 under the owner's go-ahead. Its plans-index row is corrected to DONE.
  - The issues the PRs fix all closed on merge: OpenTag #525, #527, #531 and #535–#538, and #272–#277.
