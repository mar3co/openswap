# 030: Sessions an assistant starts and steers — record

Goal: let an assistant connected to OpenTag start a Claude Code session on
the owner's Mac and keep steering it (follow-up messages, its permission
prompts), instead of today's one-shot headless task (`jobs_start`). Tracking
issue: mar3co/opentag#524. Builds on plan 029 (assistant session control).
Spans OpenSwap (`mar3co/openswap`) and OpenTag (`mar3co/opentag`).

## Rulings

### R1 (2026-12-08): the session runs in the background

Owner ruling. An assistant-started session runs like a task: in the worker,
sandboxed, no window, unattended, with the Mac locked. The assistant sends
follow-up messages and reads each answer.

Rejected: a visible Terminal window the owner can watch and take over.
`openswap claude` loads OpenSwap's channel on Claude Code's development flag,
and Claude Code asks someone at the Mac to confirm it at every start
(`src/openswap/attention.py`, `launch_claude`), so such a session can't start
while the owner is away.

### R2 (2026-12-08): the assistant decides the session's permission prompts

Owner ruling. When the session wants to do something the account's Claude
Code settings would ask about, the prompt goes to the assistant, which may
allow or deny it.

Rejected: denying it as tasks do (`--permission-prompts none`).

Accepted risk, stated to the owner in the question: an assistant approves
tool use in a session it started itself, with nobody in the loop, using the
owner's shell and credentials. This adds to plan 029's accepted risk (session
text can steer the assistant).

Settled 2026-12-08 (owner: "yes"): answering these prompts also needs
`sessions:reply` and the Mac's **Replies from assistants** switch, as every
other assistant reply does (plan 029 R3). Without either, the session's
prompts are denied, as a task's are.

### R3 (2026-12-08): "Start tasks" covers it

Owner ruling. The existing `jobs:start` permission ("Start tasks on your Macs
without asking you first") lets an assistant start these sessions. No new
scope or consent checkbox.

Rejected: a separate "Start sessions and keep talking to them" checkbox.

### R4 (2026-12-08): no notices to the owner, but the app shows them

Owner ruling. The owner's iPhone and Watch get no notice when an
assistant-started session ends a turn or asks something; the assistant
handles it. Amended the same day by the owner: "while the assistant handles
it i should be able to monitor from openTag app". The OpenTag app shows
these sessions so the owner can follow them.

Rejected: notices like the owner's own sessions.

Settled 2026-12-08 (owner: "yes to both, and I can stop it from the app"):
from the app the owner can stop an assistant-started session and answer its
prompts in the assistant's place. Read as covering both; confirmed when the
owner approved the spec.

### R5 (2026-12-08): a session ends after 30 minutes waiting

Owner ruling. A session waiting for the assistant's next message (or an
answer to its prompt) ends on its own after 30 minutes. The 4-hour task limit
still holds.

Rejected: 15 minutes (scheduled assistants such as Claude Duet and Muse would
often find their session gone) and 2 hours (the Mac and the owner's Claude
logins held long after the assistant went quiet).

Consequences stated to the owner in the question: while a session is open its
Mac runs no other task (one job per Mac) and OpenSwap can't switch Claude
logins, auto-switch included (the Claude lease guard).

### R6 (2026-12-08): every assistant sees these sessions

Owner ruling. Every assistant connected to the workspace sees an
assistant-started session's items and, with `sessions:reply` and the Mac's
switch, answers or messages it, as with the owner's own sessions.

Rejected: only the assistant that started it.

### R7 (2026-12-08): the app shows them in the Tasks tab

Owner ruling. The app shows an assistant-started session as a task in the
Tasks tab (last answer, waiting prompt, answer, Stop), not in the Sessions
list, so the badge and the watch's count stay about the owner's own sessions,
on installed builds too.

Rejected: the Sessions list.

### R8 (2026-12-08): a Mac that drops off keeps its session going

Owner ruling, from spec review finding P2. When the Mac is unseen for more
than 15 seconds (Wi-Fi blip, lid closed), the session keeps running and the
assistant picks it back up after the Mac reconnects. Consequence stated in
the question: OpenTag marks the job `interrupted` meanwhile, and changing
that is extra protocol work; the spec does it (a session job returns to
`running` when its Mac renews it).

Rejected: ending the session.

### R9 (2026-12-08): disconnecting the starting assistant ends its sessions

Owner ruling, from finding M4. Disconnecting the assistant that started a
session, or its removal from the workspace, ends the session at once, as its
queued tasks are already cancelled.

Rejected: keeping it running for the owner's other assistants.

### R10 (2026-12-08): only follow-up messages count toward the reply budget

Owner ruling, from finding O7. Allowing, denying or answering an
assistant-started session's prompts doesn't count toward the connection's 30
replies an hour; follow-up messages do (they start turns, the loop the
budget bounds).

Rejected: everything counting, as for other sessions.

### R11 (2026-12-08): starting a session also needs "Stop tasks it asked for"

Owner ruling, from Task 1's review (API-surface and cold seats): a connection could
hold `jobs:start`, `sessions:read` and `sessions:reply` without `jobs:cancel`, start a
session, and then be unable to end it; the session would hold the Mac's one admission
until it had waited 30 minutes (or its runtime limit). Owner: "Must be able to stop".
`sessions_start` now needs `jobs:cancel` too: four scopes, in the listing, the SQL check,
the docs and the skill. Supersedes decision 1's three-scope list (the spec is amended to
cite R11). The consent copy stays as approved.

Rejected: letting the starting assistant stop its own sessions without `jobs:cancel`;
leaving the gap (the 30-minute end and the app's Stop cover it).

### R12 (2026-12-08): messages starting with "/" are no longer refused

Owner ruling (asked at the end of implementation): drop the refusal of hosted-session
follow-ups whose text starts with `/`. Supersedes spec decision 4's refusal (the spec's
lines on it cite R12).

Why: the session runs with `--disable-slash-commands`, and every message follows its
sender's note, so the refusal blocked only text that happens to begin with a path
(`/Users/…`) and protected nothing. OpenSwap `c5ee92f4`.

### R13 (2026-12-08): the approvals consent line mentions stopping

Owner ruling: mention stopping. `attention:approvals` now reads "Review, approve and start
task requests, and stop sessions, on your Macs" (was "Review, approve and start task requests
on your Macs"). The scope also covers the app's Stop (`task_stop`). Existing sign-ins keep
their grant; only the wording changes. OpenTag `42f16996`.

The wording the controller first proposed, and the owner picked ("Review, approve, start and
stop tasks and sessions on your Macs"), overclaimed. A cold seat found that the app can't
stop tasks (`task_stop` matches sessions only) and can't start sessions (only an assistant's
`sessions_start` can). The controller corrected the words to keep the owner's intent, and
says so to the owner.

### Stated to the owner (2026-12-08), no ruling needed

- A worker restart or OpenSwap update ends an open session (`interrupted`).
- The stdio control protocol (`--permission-prompt-tool stdio`,
  `control_request` `can_use_tool`) is how Anthropic's Agent SDKs drive Claude
  Code but is not documented for other hosts (anthropics/claude-code#111046,
  open). Mitigation in the spec: Claude jobs already run only on a pinned,
  live-checked binary, and the live check gains a session round trip, so a
  protocol change fails at re-pin, not in a session.

### Folded in: the Claude Code version floor

Found in research (2026-12-08): `MIN_VERSION` is 2.1.7
(`src/openswap/worker/claude_cli.py:34`), but every job passes
`--permission-prompts`, which needs 2.1.259. A pin between them passes `pin`
and then fails on an unknown option. Folded into Task 3 (the floor rises to
what jobs and sessions need) rather than filed: same file, same task.

## Spec review (2026-12-08)

One cold seat (Opus) on the draft, given the spec and both codebases, no
design context. No Critical; 17 Important, 6 Minor. The controller checked
P1, P3, O6, O8, M1, T1 and T2 against the code before adopting (all hold).
Dispositions, all reflected in the revised spec:

- P1 (Important): a clean quit or update ends a job `cancelled`
  (`worker_disabled`), not `interrupted` (`runtime.py:1583-1585`). Adopted:
  decision 5 table.
- P2 (Important): a Mac unseen 15 s leaves the job provisionally
  `interrupted` while the session runs. Owner ruling R8; re-admission on
  renew (Task 1).
- P3 (Important): the report never carries **Send details**
  (`protocol.py:455`). Adopted: `details_enabled` in the report (Tasks 1, 5).
- P4 (Minor): `initialize` and session state frames. Adopted.
- O1 (Important): background work starts turns without a message. Adopted:
  waiting comes from state frames; the idle item closes `superseded`.
- O2 (Important): concurrent prompts. Adopted: one item per prompt.
- O3 (Important): ending at the deadline with a prompt pending. Adopted:
  deny waiting prompts, interrupt, `succeeded` with the last finished answer.
- O4 (Important): a turn ending in an error. Adopted: the session ends
  `failed` with that diagnostic (decision 5, for the owner to confirm).
- O5 (Important): all three switches gate a prompt. Adopted (decision 3).
- O6 (Important, security): `allow` only when the whole call is shown
  (`attention.py:2604-2610`). Adopted; the consequence is in decision 3.
- O7 (Important): the reply budget throttles prompts. Owner ruling R10.
- O8 (Important): a queued task expires after 2 hours
  (`20261204090000:195-197`). Adopted: decision 6.
- O9 (Minor): the runtime limit is the start's `runtime_limit_s`. Adopted.
- M1 (Important): one bad item refuses the whole report (`20261203090000:684-686`).
  Adopted: `job_id` accepted for a session job of the same Mac in any state.
- M2 (Important): items of a Mac that never returns stay open. Adopted:
  closed with the job's end, the Mac's removal, or 30 minutes unseen.
- M3 (Important): a late reply. Adopted: `item_closed`, never extends.
- M4 (Important): the starting assistant disconnected; the kill switch.
  Owner ruling R9; the kill switch cancels too (decision 5, to confirm).
- M5 (Important): sender naming and `/` commands. Adopted: plan 029's rules.
- T1 (Important): the live check gates are shared (`live.py:46-54`).
  Adopted: a separate session gate; `hosted_sessions` offered only with it
  (decision 2).
- T2 (Important): close pushes for never-notified items
  (`20261130051014:134-136`). Adopted: excluded.
- T3 (Minor): name the containment change. Adopted (Task 4 and its seat).
- T4 (Minor): Task 1 too large. Adopted: split into Tasks 1 and 2
  (migration rule each).
- S1 (Minor): a frames-only writer. Adopted, with a test.
- S2 (Minor): never report a hosted item without `job_id`. Adopted.

## Execution ledger

### Implementer model (2026-12-08)

Owner: Opus for every implementer dispatch of this plan (tasks and fix rounds).

### Dependency graph (2026-12-08, before the first dispatch)

Edges (A → B: B uses what A creates or changes), from the spec's tasks and a grep of the
functions each replaces:

- Task 1 → Task 2: the items' `job_id` column and `attention_item_json`; the session marker on
  jobs that `tasks_list` and `task_detail` read; `attention_reply`'s grant scoping (Task 2 adds the
  budget exemption); the generated DB types file. Both migrations `create or replace` functions in
  the same migration chain, so they run one after the other.
- Task 2 → Task 3: the app operations (`list`, `reply`, `tasks_list`, `task_detail`,
  `task_stop`) the app calls.
- Task 4 → Task 5: `protocol.py`, `remote.py` and the reference server (both edit them), and Task
  4's session interface (events and inputs) that Task 5's items consume.
- Cross-repository (no shared files): the wire names (`hosted_sessions`, `mode`,
  `details_enabled`, item `job_id`) are fixed by the spec, so Task 1 (validator, SQL) and Tasks 4–5
  (worker, reference server) build against the spec text, not each other's code.

Lanes: OpenTag 1 → 2 → 3 (each OpenTag migration task runs with no other OpenTag lane open);
OpenSwap 4 → 5 beside it from the start (different repository, as plan 029 ran Task 3 beside
Task 1). Task 3 (Swift only) starts once Task 2's operations are review-settled.

Environment: the OpenTag lane uses its own worktree and its own database in the local Supabase
stack's Postgres for pgTAP (plan 029's `opentag_t1` pattern), never the shared `postgres`
database or any remote. The OpenSwap lane uses `uv run pytest` in its own worktree.

Rollout (for the owner later): Task 1's validator deploy, then Task 1's migration (acknowledges
`hosted_sessions`), Task 2's migration, the OpenSwap release (Tasks 4–5), the Apple build (Task 3).
OpenSwap only offers `hosted_sessions` after a session live check, so the order is safe at every
step.

### Dispatches

#### Task 1 (OpenTag protocol and start), implemented 2026-12-08

Commits: validator `10d6a61b` (`claude/030-protocol-validator`); migration
`20261208090000_assistant_sessions_start.sql` and portal `19cce79f` (`claude/030-sessions-start`);
plugins `cca8e54` (`claude/030-sessions-start`). Diff 1,415 lines (migration 893, about 120
changed lines against the functions it copies; tests 335). Gates per the report: typecheck, lint
(0 errors), core 1209, agent 1524, portal 729, scripts 22, pgTAP 57 files / 3,294 assertions
(new file 133), DB types diff empty, plugins validate and CI shape checks pass. Implementer
context at hand-back: 353k tokens (under 400k).

Implementer's flagged choices, ruled by the controller:
- Disconnect copy keeps the existing sentence about approved tasks before the two approved
  sentences, which appear verbatim: adopted (it adds no claim the copy didn't already make).
- `attention_item_json` always carries `job_id` (null for the owner's own sessions): adopted;
  Task 2 and Task 3 consume it, and the Swift decoder ignores unknown keys.
- ChatGPT review cases: the new `sessions_start` case replaced the `workers_list` one. **Not
  adopted:** restore `workers_list` and add no session-start case. `jobs_start` (#516) shipped
  without one, and a start case would make OpenAI's review depend on a Mac that passed the session
  live check and spend its Claude usage on every reviewer run. It has no behavior effect, so it
  rides in Task 1's fix round if one runs, otherwise the cleanup wave.
- Kill or suspend trigger versus the owner's approve path, a possible deadlock that Postgres
  aborts: sent to the silent-failure seat for a verdict.
- Re-admission always to `running` (or `cancel_requested`): adopted, as the spec says.
- `sessions_start` guidance in its tool description, not in the server instructions: adopted.

Review seats (Opus, diff only): SQL family — cold and silent-failure, given a per-function diff
against each previous definition (`fndiff.py`); portal and plugins family — cold; whole task —
API-surface lens.

Review (2026-12-08; four Opus seats: SQL cold (CS), SQL silent-failure (SF), portal and plugins
cold (CT), API-surface (AS)). No Critical. Dispositions:
- AS1/CT2, assistant can't stop its own session without `jobs:cancel`: Important; owner ruling R11.
- AS2/CT1, existing `jobs:start` grants gain `sessions_start` without the new copy: not reachable,
  because production has no live grant with `jobs:start` (read-only query, 2026-12-08). Re-check
  before the migration merges.
- CS1/SF1 (kill or suspend trigger versus poll claim and cancels), SF2/CS3 (deadlock with
  `worker_dispatch_call`), AS3/CS2/SF3 (suspension racing a start): races in milliseconds, but
  the effects are a Mac whose admission nothing releases and a session in a suspended workspace.
  The fix is cheap and in code this task added, so they fold into fix round 1 as required
  outcomes (item 2).
- SF5, grant end locks Macs for sessions that can never run again: folded (item 3). The older
  heartbeat behavior behind it is filed as mar3co/opentag#525.
- CS5/SF4, `attention` acknowledgement not required: folded (item 4).
- CS4b, re-admission flapping when renew comes before the heartbeat: Important, reachable on wake;
  folded (item 5). CS4a (claimed or starting re-admitted as `running`): no change (spec).
- CT3, guidance contradicts the steering flow on hosts without the skill: Important, folded
  (item 6).
- CT4, ChatGPT review case: moot under the controller ruling above (item 7).
- Minors, riding in round 1: AS4 (empty scope list), AS5/CT5 (`switches` doc), AS6 (`job_id` in
  the `session.attention` event), CT6 (audit doc), SF6 (`OR` operand order), CS6 (tests that
  can't fail for the reason they claim). AS7 (consent copy over-promises in the harmless
  direction): no change.
- Fix round 1 notes: `task1-fix1-notes.md`. A pre-dispatch ruling check (Opus) runs first, because
  the notes carry R11 (entitlement) and state and error decisions.

#### Task 4 (OpenSwap hosting), implemented 2026-12-08

Commit `b89c7103` on `claude/030-session-host`: 25 files, +1,732/−162 (new `claude_session.py`
394, `tests/test_worker_sessions.py` 790). Gates per the report: full suite 8,309 passed,
13 skipped; sessions 28; containment 97; CI runs no lint. Implementer context at hand-back:
152k tokens.

Interface for Task 5: `runtime.adapters["claude"].sessions` is a `SessionHub` (`subscribe`,
`get`).
- Events: `Idle(job_id, last_message)`, `TurnStarted`, `PromptAsked(job_id, request_id,
  tool_name, tool_input, question)`, `PromptWithdrawn`, `Ended`.
- `HostedSession` inputs: `message`, `allow`, `deny`, `answer(request_id, positions)`, `stop`.

Implementer's judgment calls, ruled by the controller:
1. 30 minutes waiting with no finished turn ends `failed` `job_expired`: adopted. There is no
   answer for `result.md`, and the code is on the closed list.
2. `requires_action` counts as waiting, but output while in it restarts the clock: adopted.
3. Each Claude live check's session result decides `sessions`, so a later failing check turns
   sessions off while tasks keep running: adopted (fails safe).
4. The reference server's re-admission flips back to interrupted when a renew comes before the
   heartbeat: it must mirror OpenTag's re-admission once Task 1's fix round 1 settles it (item 5).
   That goes into Task 4's fix round.
5. Evidence detail key `account_mode_honoured` renamed `account_mode_honored`: adopted (nothing
   reads it).

`capabilities` re-sent mid-registration: OpenTag replaces the stored set on every call (checked
in `worker_protocol_call`), so this works.

Review seats (Opus, diff only), five, because the diff is over 550 lines across two families:
- host family (`claude_session.py`, launch, containment, lifecycle): cold, silent-failure and
  concurrency, and containment;
- protocol family (capabilities, reference server, live check, floor, docs): cold and
  silent-failure.

Task 1 pre-dispatch ruling check (Opus, one pass). It amended items 2–6 and M3 before dispatch:
- one "live session" set, by current facts, for the kill switch, suspension and grant end;
- per-state end states, replacing "exactly as `jobs_cancel`" (which needs maintenance under
  Mac locks, the reverse lock order);
- suspension protected like the kill switch;
- the `attention` and `offline_worker` rows split;
- re-admission rows that can be met (`register` and `reconcile` excluded; one re-admission per
  return; heartbeats failing while renews succeed; tasks and connectivity on today's rule);
- **security:** a session another connection started is treated like the owner's own (answer
  only when the owner asks). An assistant's own sessions are the `job_id`s its own start or
  `jobs_get` shows, never any non-null `job_id`. The carve-out lives only in the four-scope
  guidance; the allow and start rules are in the instructions; the skill's Ground rules bullet
  is named;
- M3 becomes a behavior item: `job_id` is in the event's published `payloadSchema` too.

No re-pass: no ruling on money or entitlement changed (6a changes guidance, not what the server
allows).

Task 1 fix round 1 dispatched to the same implementer (349,737 tokens measured, under 400k).

Task 4 review (five Opus seats). No Critical. The containment seat confirmed:
- every launch property still holds;
- outside text can't become a frame;
- an allow can't widen beyond one call;
- no mode or flag skips asking.

Dispositions:
- Important, fixed in round 1 (`task4-fix1-notes.md`):
  - an error turn still publishes `Idle` and accepts a message it loses (host cold);
  - `Ended` before other events, on two threads (host cold, host silent);
  - inputs apply after `stop()` or the deadline (both);
  - listeners can change the allowed input (host silent; containment Minor);
  - an empty answer replaces the last one and turns a timed-out success into
    `provider_unavailable` (host silent);
  - `hosted_sessions` offered with a Codex account pinned (protocol cold);
  - `live status` shows the stored opt-in (protocol cold, protocol silent);
  - the session gate's unproven stop leaves the lease held while the check passes (protocol
    silent);
  - the reference server and doc renew answers mirror OpenTag (judgment call 4, protocol Minors).
- Not reachable: `hosted_sessions` offered before Task 5 relays items (Tasks 4 and 5 ship in one
  release).
- Pre-existing, filed: a sandboxed job can signal any process of the user, including the worker
  (containment): mar3co/openswap#272. Sessions widen its reach; it needs its own live-check
  verification, so it is not folded.
- To Task 5's notes:
  - verdicts not tied to what was shown (whole-call rule, `questions_whole`);
  - request IDs of an unhashable type;
  - the 1,000-character message bound;
  - no `details_enabled` before items are relayed.
- Not reachable, no change: a timed-out write applied at EOF; `SandboxNetworkAccess` (Claude
  Code's own sandbox can't run inside this profile).
- Minors riding in round 1: the test pump that runs no iteration, the dead journal guard, the
  doc's env var listed as argv, an unused test variable.

Task 4 fix round 1: pre-dispatch check skipped. The notes follow the spec's endings table and
judgment call 1, and carry no ruling on money, entitlement or a success answer's meaning.
Dispatched to the same implementer (149,315 tokens measured).

One review seat wrote throwaway experiment files into Task 4's worktree and deleted them. The
worktree was checked clean at `b89c7103`.

Task 4 fix round 1: `d6a38de1` (11 files, +339/−104).
- Full suite: 8,317 passed, 13 skipped.
- The 12 new or changed tests fail on `b89c7103`.
- The Edit tool worked in the lane worktree, so the owner's folder access is in place.

Mechanisms:
- Events go through a per-session outbox with one publisher at a time; `Ended` is queued under
  the lock that ends the session. `end()` may return before `Ended` is delivered.
- An unproven stop in the session gate fails the live check, as other gates do.
- The reference server keeps a re-admitted session running while renews succeed and heartbeats
  fail. To reconcile with Task 1's choice when the lanes merge.

Review: cold and concurrency seats (Opus, diff only).

OpenTag lane location (2026-12-08). Task 1's fix round stopped at its first edit. A PreToolUse
hook refuses writes from this session to any other worktree of the OpenTag repository; adding
folders doesn't lift it. The OpenSwap lane, another repository, was not affected. OpenTag's tasks
are a chain (1 → 2 → 3), so they all run in this session's own worktree (`sharp-turing-92f493`):
- `claude/030-sessions-start` is checked out there;
- the old lane worktree is detached (branch and commits kept);
- the Task 2 and Task 3 briefs are updated to create their branches there.

No shell-edit workaround is used. Task 1's fix round resumed (223,688 tokens measured).

Item 5's choice (Task 1): while heartbeats fail and renews succeed, a re-admitted session stays
interrupted until a heartbeat comes. OpenSwap's reference server keeps it running instead. To
align in Task 4's next round, or the cleanup wave.

Task 4 fix round 1 review (cold and concurrency, Opus). No Critical. Outbox ordering confirmed
under 300 randomized stress rounds. Findings, all in code round 1 added:
- Idle after an empty-answer turn repeats the earlier answer (concurrency 3). Important,
  reachable. It reverses the controller's own round-1 item 5 ruling: `Idle` reports the turn that
  just finished (None when it had no answer); `result.md` keeps the last non-empty answer.
- The live check prints "sessions here" when the Mac won't offer them (cold 1). Important,
  reachable.
- Not reachable on production:
  - the reference server's renew for never-launched claims (cold 2);
  - `stale_epoch` on renew read as offline (cold 3);
  - a `BaseException` in a listener sticks the outbox (concurrency 1);
  - the deadline refusal isn't latched (concurrency 2, a millisecond race).
- Minors: a doc on revocation and a comment.

Convergence ruling: every finding is in code the previous round added, so there is no Task 4
round 2. Task 4 is settled at `d6a38de1` (pushed). The items are cheap and in files Task 5 builds
on, so they ride in Task 5's brief as C1–C8 with required outcomes, plus C3 (the reference server
mirrors Task 1's re-admission choice). Task 5's review seats cover them, and no issues are filed.

Task 5 dispatched (fresh Opus implementer) from `d6a38de1`, worktree `030-session-items`, with
the Task 4 review's items for Task 5 (whole-call rule and `questions_whole`, request ID types, the
1,000-character bound, no `details_enabled` before relaying, withheld items without the
acknowledgement) and C1–C8. Pre-dispatch check skipped: the brief transcribes the spec, and the
added items carry no ruling on money or entitlement. C1 changes an event's meaning toward what
the spec already says (the last answer).

Task 1 fix round 1:
- Commits: `36a5d51f` (OpenTag, +522/−120) and plugins `b1c5bb5`.
- Gates: typecheck; lint (0 errors); core 1209, agent 1524, portal 731, scripts 22; pgTAP
  57 files / 3,333 assertions (new file 172); DB types diff 0; plugins checks (review cases match
  `4bbb641`).

Mechanism:
- One `worker_session_live` predicate.
- Lock order: grant → workspace settings → workspace row → Macs (`created_at, id`) → jobs. Every
  job write holds its Mac's lock. The trigger locks the Macs of live sessions. Starts and
  `worker_dispatch_call` (prepare, approve, jobs_submit) take settings `FOR SHARE` before the Mac.
- Interleavings (a)–(e) were reproduced with two psql sessions on round 0 and shown fixed.
- Item 5: `readmitted_at`; re-admission only when no re-admission since the last heartbeat; a
  re-admitting renew sets `last_seen_at`; while heartbeats fail, the session stays interrupted.
  Sent to Task 5 as C3.
- `mcp_assistant_request_view` gains `mode`.
- `job_id` added to the `session.attention` event and its `payloadSchema`.

Review: cold and silent-failure/concurrency (Opus), with the fix diff, the per-function diff and
the plugins diff.

Task 1 fix round 1 review (cold and concurrency, Opus). No Critical. Findings:
- **Important, reachable (rare): disconnect and the kill switch skip a session the Mac reconciled
  as interrupted without stop proof** (OpenSwap's `_abandon` after `cursor_conflict`). It is
  still running and is left uncancelled (concurrency 1). The cause is the controller's amended
  "live" set from the pre-dispatch check, which keyed on `interrupted_unseen`.
- Kill switch versus the iPhone's `approval_start` (`approval_get` locks the Mac before the
  settings): a deadlock in milliseconds, introduced by round 1's lock-order change (cold 1).
- A session already stopping is cancelled and audited again by grant end or kill (cold 2; audit
  and `updated_at` only).
- Purge versus `tasks_list` lock order: an older deadlock, reproduced, and widened by plan 030
  (concurrency 2). Recorded in mar3co/opentag#525's body.
- The re-admission sighting lets a heartbeat-failing Mac's poll claim a task: not reachable with
  the current OpenSwap client (it polls only after a heartbeat). Filed as mar3co/opentag#527.
- Minors:
  - the fenced pgTAP cases miss the epoch check;
  - a suspension assertion can't fail;
  - a comment at migration :682 overclaims (to the cleanup wave);
  - formatting in `contacts.test.ts`.

Convergence ruling: every finding is in code round 1 added, or older, so there is no Task 1
round 2. Task 1 is settled at `36a5d51f`, validator `10d6a61b`, plugins `b1c5bb5`, all pushed.
The items are cheap, and Task 2's migration replaces the functions involved (`attention_app_call`
is Task 2's), so they ride in Task 2's brief as K1–K6 with required outcomes. The migration
:682 comment goes to the cleanup wave. A pre-dispatch check runs on Task 2's brief, because K3
changes which sessions are cancelled.

The reviewer's scratch database `opentag_rev_t1` was dropped after the review.

Task 2 pre-dispatch check (Opus, one pass). K1–K6 hold, with two refinements: K1's order is grant
→ settings → Mac, and K3 lets the Mac prove its own end state. Twelve findings on the brief's
own items, ruled by the controller (no owner-visible copy changes; each follows an existing
ruling or existing copy):
- **A1.** `tasks_list` carries each session row's state, because R7's row shows a state.
- **A2.** A state table over job facts and open items. Before a session starts and while it
  stops, the state is null, so the app shows the task's existing labels ("Queued", "Starting",
  "Stopping"; already shipped copy). `working`, `waiting`, `needs_answer` and `ended` apply once
  it runs. A job that can never confirm is `ended`.
- **A3.** The last answer is shown in `waiting` (the open idle item, with Read more) and after
  `succeeded` (`result.md`); otherwise null. Item detail isn't kept after close (today's privacy
  rule).
- **A4.** After Stop, a grant end or any end: replies refused `item_closed`, pending replies never
  handed out, no actions. This upholds "<assistant> can't continue it".
- **A5.** Open items are shaped as `item` returns them.
- **A6.** R10 restated: verdicts on session items are neither counted nor refused.
- **A7.** Wakes still enqueued (pinned).
- **A8.** The 30-minute close shows by the next minute.
- **A9.** `task_stop` accepts sessions only, needs `attention:approvals`, and a repeat is a no-op.
- **A10.** Session items left out of the portal's `attention_owner_list`, by analogy with R7 (the
  owner monitors them in the app's Tasks tab).
- **A11.** Job items don't count in the owner's close-push decision.
- **Mac side (to Task 5).** After any connectivity gap the worker re-sends its full report, so
  items closed `unknown` after 30 minutes unseen reopen (R8).

No re-pass: no ruling on money or entitlement changed (A6 restates R10).

Task 2 dispatched to Task 1's implementer, which holds the migration, the lock order and the lane
database (184,706 tokens measured), on a new branch `claude/030-app-operations` from `36a5d51f`
in the session's worktree.

#### Task 5 (OpenSwap session items), implemented 2026-12-08

Commit `0841b033` on `claude/030-session-items`, from `d6a38de1`: 12 files, +756/−115.
- Full suite: 8,352 passed, 13 skipped. The sessions, remote and origin files passed five runs in
  a row.
- Each new rule was undone on a scratch copy and its test failed.
- Implementer context: 274k tokens.

C1–C8 and the resend after a connectivity gap are done. The resend triggers when the worker was
offline before a successful heartbeat, or when more than 15 seconds of the service's clock passed
between two heartbeats.

Implementer's notes, ruled by the controller:
1. Nothing refused `/` text before. Plan 029's sender note prefix already keeps an assistant's
   message from starting with `/` in the owner's sessions. The refusal is added for hosted
   sessions (spec decision 4). Adopted.
2. `stale_epoch` on forwarded events after a superseded registration takes connectivity offline
   until the next heartbeat, as for tasks today. Reachable only when the same process
   re-registers. Ledgered, not reachable.
3. Whether `claude -p` writes `sessions/{pid}.json` is unverified, and so is whether the owner's
   OpenSwap hooks fire in the hosted process. Sent to the API-surface seat to verify.
4. Notices off drops hosted items like every item, and prompts are denied at once (decision 3).
   Adopted.
5. The reference server takes `details_enabled` only after the acknowledgement (stricter than
   OpenTag). Adopted.

Review seats (Opus, diff only), five, because the diff is over 550 lines across two families:
- items family: cold, silent-failure, and API-surface (including the hosted process versus the
  owner's hooks);
- protocol family: cold and silent-failure.

Task 5 review (five Opus seats). No Critical. The seats confirmed:
- the whole-call rule;
- the sender note;
- duplicate, malformed and late replies;
- restart;
- that no hosted item is ever reported without its `job_id`;
- that the hosted process never counts as one of the owner's sessions. `claude -p` writes no
  `sessions/{pid}.json`. The profile's own hooks do run in the hosted process, but the Seatbelt
  rule denying Unix-socket connections keeps them from reaching the worker; a seat tested this.

Dispositions (fix round 1 notes: `task5-fix1-notes.md`):
1. **Notices off drops hosted items for good** (cold items, silent-failure items, API-surface).
   Important: the session can't be steered even after notices return. Fix. Ruling: the prompts
   wait, items are withheld while notices are off and reported again when they return. This is
   by analogy with the spec's Running row for a reply switch turning off. It reverses my adoption
   of the implementer's note 4.
2. **The opening check reads only local switches** (all three items seats). An item can open
   that no report carries (`hosted_sessions` withdrawn mid-session, `attention_origin` not
   acknowledged). Important; fix. Ruling: one opening rule, the three switches plus this
   registration's acknowledgements of `attention`, `attention_origin` and `hosted_sessions`.
3. **A switch going off while a prompt waits** (silent-failure items, API-surface: "deny it").
   Refuted. The spec's Running row decides it: the prompt waits, or the session ends at 30
   minutes. The reverse mismatch (the owner's replies on, the assistants' off, denied at once) is
   decision 3; only the docstring is wrong. Minor, fixed in the round.
4. **A restarted Mac's binding never settles on OpenTag** (cold protocol, silent-failure
   protocol). OpenTag has refused `events`, `upload` and `reconcile` from a new registration for
   a job an earlier registration claimed since #137. The reference server and the client expect
   them accepted. The binding stays pending, the Mac reads offline every pass, and it never
   claims again. It predates plan 030, but every worker start registers anew, so any update or
   reboot mid-job hits it. Long sessions make that likely. This reverses my ruling on the
   implementer's note 2 ("same process only, not reachable"): that premise was wrong.
   Production has had one remote job, which is why it has never shown up there. Important. Fixed
   on OpenTag's side, folded into Task 2 (`task2-fold-fence.md`). OpenTag accepts those three,
   and `renew` answers `stale_epoch` for a session and `lease_lost` for a task, as the reference
   server does. Task 5 documents it.
5. **The `/` refusal** (cold items). The sender note always comes first and the session runs with
   `--disable-slash-commands`, so the refusal protects nothing and refuses messages starting with
   a path. It was owner-confirmed (decision 4), so it goes to the owner as a revisit with a
   recommendation to drop it for hosted sessions. Unchanged until the owner rules.
6. **A reply recorded `applied` for a request Claude Code withdrew in the same milliseconds**
   (silent-failure items). Not reachable by the reach test (a millisecond race). Filed as
   mar3co/openswap#273.
7. **A report refused for `job_id` strips the owner's items** (silent-failure protocol,
   API-surface 4). Needs a lost response, or a race of one response time, after an owner action.
   Filed as mar3co/openswap#274.
8. **The full report resends after any failed sync call, not only a heartbeat gap** (cold
   protocol). Minor: it only adds load. Rides in the round.
9. **Minors:** the `details_off` test cases can't fail (cold items); the module docstring names
   the Seatbelt rule (API-surface 5).

Pre-dispatch ruling check: one Opus pass on both notes files, because items 2 and 4 change a deny
decision and a protocol error answer.

#### Task 2 (OpenTag app operations), implemented 2026-12-08

Commit `b613900a` on `claude/030-app-operations`, from `36a5d51f`. 11 files, +1,458/−16.
- The migration copies 15 functions and adds four helpers (`session_job_phase`,
  `attention_item_answerable`, `attention_item_waiting`, `session_state`). The real delta is about
  120 changed lines.
- Tests: 124 new pgTAP assertions.
- Gates: pgTAP 58 files, 3,460 assertions, 0 failed; typecheck; lint; core, portal, agent and
  scripts suites; agent build.
- Mutation checks: each rule broken on purpose fails its assertions.
- K1 and K4 reproduced with three connections: deadlocks before, none after. Scripts are in
  `030-briefs/il2/`.
- Implementer's choices:
  - `last_answer` is filled only in `waiting`. After `succeeded`, the result is the existing
    artifact.
  - "Unseen" counts the latest heartbeat, report or registration.
  - Replies not handed out before a stop end `expired` or `item_closed`.
  - The `sessions_reply` description was updated for A4 and A6.
- Suggestion: the consent line for `attention:approvals` ("Review, approve and start task
  requests on your Macs") doesn't say the scope now also stops sessions. Ruling: it's copy the
  owner approved, so it goes to the owner with the end-of-effort asks. No change meanwhile.

The fence fix (`task2-fold-fence.md`) arrived after the commit. It goes in as a second commit once
its pre-dispatch check returns, with one cold seat of its own (under 150 lines).

Review seats (Opus), the full set for a migration's first review:
- cold (diff only);
- silent-failure and concurrency;
- API-surface (the docs Task 3 is written against).

Pre-dispatch check (one Opus pass on `task2-fold-fence.md` and `task5-fix1-notes.md`): three
Important and two Minor findings. All were adopted, and no re-pass was needed because no ruling
touches money or entitlement.
1. A later registration's reconcile confirms only with stop or unlaunched proof. `interrupted`
   without proof stays unconfirmed, and the job stays claimed under its earlier registration. My
   first wording ("is confirmed") would have let a reconcile without proof take a still-running
   session out of K3's reach.
2. A session item that OpenTag reopens (reported again after notices off, a withdrawn
   acknowledgement or 30 minutes unseen) wakes the subscribed assistants, as a new item does.
   Today a reopen wakes no one, so the steering assistant would never learn it can answer
   again. Lands on OpenTag, as Task 2's second folded item.
3. The opening rule ignores connectivity: under the same registration, a prompt that arrives
   while the Mac is offline opens an item that is reported on reconnect (R8).
4. Minor: a session's `renew` after the later registration reconciled it may answer either
   `stale_epoch` or `lease_lost`; the doc says so.
5. Minor: notices off applies no reply; Stop and the deadline still end the session.

Dispatched:
- Task 2's second commit (both folded items) to its implementer, resumed at 210,838 tokens. It
  builds its gate database under a new name while the seats read `b613900a`.
- Task 5's fix round 1 to its implementer, resumed at 271,890 tokens.

Task 2 review (three Opus seats on `b613900a`). No Critical. The seats confirmed:
- ownership;
- the lock order (60 kill/unkill cycles, 120 Tasks-list calls, 240 Stops and 360 heartbeats ran
  together without a deadlock);
- Stop;
- the notice exclusions;
- the reply budget;
- holding back replies after a Stop;
- the state derivation across 13 states.

Dispositions (`task2-fix1-notes.md`):
1. **`last_answer.text` can be null** (API) and **`last_answer` skips the 24-hour detail rule**
   (silent-failure). Important, both reachable: Send details turned off mid-session, or an item
   open over 24 hours. Fix: `last_answer` is null whenever the item's own detail isn't shown.
2. **Assistants told to read a reason `sessions_get` doesn't show after a Stop** (API; the cold
   seat's Minor 1). Important: every Stop reaches it. Fix: the refusal says the session is
   stopping or has ended, and the descriptions name that reason.
3. **Stop racing the Mac's deletion answers 403 `unauthorized`** (silent-failure). The app reads
   that as a sign-in that can't be renewed. A narrow race, but the fix is cheap and the round
   runs anyway. Fix: `not_found`, and a missing job or Mac reads as ended everywhere (the
   `attention_reply` fail-open Minor rides with it).
4. **An unseen session reads `working` past its runtime limit** (API I3; the silent-failure
   observation). Refuted: the Mac enforces the limit with `time.monotonic`, which stops while the
   Mac sleeps. A Mac asleep past the limit has paused its session, and R8 keeps it going. A
   switched-off Mac re-registers on boot, which ends the session.
5. **A session ended by an expired key reads `running` after the Mac reconnects** (cold I1).
   Refuted as a defect: the session really is still running on the Mac. The reach is also
   narrow, since rotation keeps an online Mac's key fresh. Doc wording only (M1).
6. **Minors, riding in the round:** the removed Mac's `close_reason`, the errors table, `job_id`
   in the list example, the interrupted-then-stopped label, and two tests that can't fail or
   rest on a fake row.
7. **`task_detail` reads the Mac unlocked** (silent-failure Minor). No change: one response can
   be stale, and the next read corrects it.

Pre-dispatch check skipped for this round: no ruling on money or entitlement, the rulings are
small, and the round's seats verify them. The round went by message to the Task 2 implementer
(fold rule), while it was finishing the folded items.

Task 2's folded items: commit `230abeeb` (fence and reopen wakes). pgTAP 3,496 assertions, 0
failed. Mutation checks fail their assertions. The implementer asked a question:
- **Question:** a reopen wake reuses the item ID as its `webhook-id`, which receivers dedupe on.
- **Controller ruling (fix notes item 5):** the first wake keeps the item ID as shipped; each
  reopen wake gets its own ID, stable across retries. The docs tell receivers to "Deduplicate on
  `webhook-id`", so the same ID would get the reopen dropped. Reopen wakes are new in this
  branch.
- The implementer's context measured 335,383 tokens after `230abeeb`. Fix round 1 and item 5 go
  to it now; any later round goes to a fresh agent.

Task 5 fix round 1: commit `b3f3b0d4`, +192/−49. Full suite 8,359 passed. Review: cold (diff
only) and silent-failure seats, because items 1–2 touch state shared between threads.

Task 5 fix-round review (two Opus seats). No Critical. The seats confirmed:
- no allow without the sender's switch;
- items kept through notices off, and closed on restart;
- the acknowledgement check read across threads (a half-updated read can only deny);
- unpair and re-pair;
- the heartbeat-gap resend (no needed resend lost);
- the renew docs against both servers.

Findings:
1. **A removed Mac still counts as acknowledged** (both seats). The same holds for an attention
   404 epoch and a CLI re-pair while the old session runs. A new prompt opens an item no report
   will carry and waits out the 30-minute limit instead of being denied at once. Fails safe (it
   can never be allowed). A removed Mac can't take other work anyway, and the re-pair is
   deliberate.
   **Convergence ruling:** the finding sits in the check this round added, and its effect is a
   delayed deny on a Mac nobody can steer. Task 5 settles; the fix goes to the cleanup wave:
   the check also requires a state that isn't final, an epoch whose attention isn't
   unsupported, and a binding for the session's job.
2. **Minors, to the cleanup wave:**
   - `docs/worker-protocol.md:765-767` still says an item that leaves `items` without a close
     "ended without an answer". Hosted items now come back when notices return.
   - Pin the reported actions (deny only) of a prompt whose details went off after it opened.
   - `_attention_sent` can be overwritten by a request in flight across a sleep. This predates
     plan 030 and isn't realistically reachable; a generation guard is cheap.
3. **Observation, no change:** an assistant's allow queued at the service in the seconds before
   a notices-off report lands is applied if notices return within the reply's 10-minute life.
   This is consistent with the docs and with plan 029's reply life.

Task 5 settled at `b3f3b0d4`, pushed (`claude/030-session-items`).

Task 2 fix-round review (two Opus seats on `230abeeb` and `045237f8`). No Critical. The seats
confirmed:
- the fence: only the current registration acts; another Mac's job is `not_found`; a never-claimed
  job is `stale_epoch`;
- outcomes can't be rewritten or revived; sessions aren't re-admitted across registrations;
  cancels survive;
- Stop and replies fail closed on missing rows;
- the reopen trigger fires only on a reopen of a `job_id` item, and each reopen's `event_id` is
  stable across retries and lapsed claims.

Findings:
1. **Portal deployed before the migration** (silent-failure, Important; the cold seat's M1).
   Every session wake goes out with `webhook-id: undefined` and no `eventId`. A receiver
   deduplicating on `webhook-id` then drops every session wake after the first. The runbook says
   nothing orders the two within a merge, so this is reachable.
2. **Reopen wakes ignore the notices switch** (cold I1). The cold seat graded it Important, the
   silent-failure seat Minor. Not reachable from OpenSwap, which reports no items with notices
   off; the docs contradict it.
3. **Wakes for a stopping or ended session's item** (cold I2, silent-failure Minor 2). Each costs
   the assistant a run on `actions: []`. Reachable in a race, or after a Stop while the Mac
   slept.
4. **Two wakes for one open state** when an item closes and reopens before its first wake is
   delivered (cold I3).
5. **Minors:** the Grok routine prompt doesn't mention `event_id`, so it ignores reopen wakes;
   one Live Activity test passes by chance on random IDs; the deploy note understates both
   orders.

**Convergence ruling:** every finding is in code the previous round added, and none is Critical.
Task 2 settles at `045237f8` and is pushed. All five go to the cleanup wave, which runs before
any PR opens.
- (1): the portal falls back to the item ID, and the runbook states both deploy orders.
- (2)–(4): a reopen wakes only under the same conditions as a first wake (notices on, the
  session answerable), and an item has at most one undelivered wake per subscription.

OpenSwap whole-branch final review (Opus: cold, plus silent-failure and containment).
Silent-failure seat, one new Important:
- **After a sleep over 24 hours, Allow is offered on a prompt whose call isn't shown.**
  - The hosted 30-minute wait runs on `time.monotonic` and pauses while the Mac sleeps (R8).
  - OpenTag stops serving an item's detail after 24 hours, and `attention_offered_actions` drops
    `answer` without the detail but never `allow`.
  - On wake, the full report reopens the item and wakes the assistant. It sees `detail: null`
    with `allow` offered, and an allow is applied.
  - The seat confirmed the worker side by experiment and the OpenTag side by reading.
  - Reachable: a laptop closed over a weekend with a prompt waiting.
  - Ruling: must be fixed in the cleanup wave before any PR. OpenTag offers and accepts `allow`
    only while the item's detail is served, as for `answer`.
- **Minor:** `HostedSession.stop()` and its `stopped` ending have no production caller (every
  cancel goes through `interrupt()`).
- **Minor (docs):** "30 minutes of waiting" doesn't say sleep doesn't count.
The seat confirmed containment, the prompt-to-stdin gate, event order, every ending and the
protocol fences.

OpenSwap final review, cold seat. Full suite 8,359 passed. One Important, low reach:
- **A session claim re-sent after the gate turned off.** If a poll's response is lost and the
  session gate turns off before the next poll, both servers re-send the admitted claim. The
  worker rejects it as malformed on every pass and claims nothing until a restart.
- Ruling: cheap and within plan 030's scope, so it joins the cleanup wave. The worker fails the
  claim unlaunched and goes on.

Minors, to the cleanup wave:
- the unused `stop()` (both seats agree);
- the `CHANGELOG.md` wording;
- a test half that can't fail (`observe({}, True)`).

OpenSwap cleanup wave dispatched (`openswap-cleanup-notes.md`) to the Task 5 implementer, resumed
at 357,483 tokens. Pre-dispatch check skipped: the rulings deny more or fail a claim unlaunched,
both fail-safe, with no money or entitlement. The wave's seats will be cold plus silent-failure,
because item 1 is on the prompt gate.

#### Task 3 (iPhone app), implemented 2026-12-08

`1b0b7481` on `claude/030-app-tasks` from `045237f8`. 11 files, +311/−63, all under `apps/apple/`.
Full iOS scheme: 305 unit tests and 24 walkthroughs, 0 failures. Suggestions: none.

Beyond the brief:
- The session detail reloads every 5 seconds until the job finishes. Without it, reply results
  and the session state never update on screen.
- `ItemSections` and `LastMessageSection` were pulled out of the Sessions item detail, so both
  screens share them.
- "Answer this one on the Mac." is hidden for items with a `job_id`.

Controller's screenshot check (light and dark Tasks tab and session detail):
- The copy matches the approved table.
- Stop sits below the prompt and scrolls clear of the tab bar.
- More screenshots requested: Stop clear of the tab bar, the confirmation, and the waiting
  session's last message.

Review: one cold seat (Opus).
- Silent-failure seat skipped: the app holds no gate of its own, since the server enforces every
  scope, state and answerability check.
- Task 3's diff is left out of OpenTag's final review, because its own seat runs now and a fix
  round could change it.

Task 3 screenshots, second set, checked by the controller:
- Stop scrolls fully clear of the tab bar.
- The confirmation reads "Stop this session? Claude can't continue it." On iOS 27 it opens as a
  popover with no Cancel button; tapping outside dismisses it.
- The waiting session shows its last message with Read more, then the quick replies and the
  message field. Light and dark both match.

Task 3 review (cold, Opus). No Critical. Four Important, all reachable and in Task 3's own code,
so it gets fix round 1 (`task3-fix1-notes.md`):
1. One failed automatic refresh stops refreshing for good, and replaces the screen with the error
   view, losing a half-typed reply.
2. Refreshing, and "Notify me", never stop for an `ended` session the Mac never confirmed (Mac
   removed, interrupted past its limit). Each refresh writes two or three dispatch audit rows.
3. An open idle item's last message is hidden outside `waiting`.
4. A reply refused as `item_closed`/`session_ended` while the item still reads open shows
   "already answered or gone".
- Minor (rides in the round): a walkthrough assertion that can't fail.

Rulings:
- **Stop states (controller correction, which the seat raised as a product question).** The
  spec's Stop "cancels the job as `jobs_cancel` does". The brief's narrower rule (working,
  waiting, needs_answer) was the controller's own amendment, not the owner's, and the seat showed
  it leaves a session queued on an offline Mac unstoppable from the phone. Withdrawn: Stop shows
  exactly when `task_stop` would cancel (queued, claimed, starting, working, waiting, needs an
  answer, interrupted and able to come back). It's hidden while stopping, ended or finished.
- **Audit volume of the 5-second refresh.** No change. Refreshing runs only while the detail is
  open, in the foreground and the session is live (after item 2). `remote_worker_audit` is purged
  after 90 days (`20261002162724:407`).
- Pre-dispatch check skipped: no money or entitlement. Stop shows only where the server already
  accepts it, and the server enforces scope and state.
- Implementer resumed (context measured at 96,328 tokens).

OpenTag whole-branch final review (main `27309b26`..`045237f8`, plus plugins `b1c5bb5`):
- About 3,000 changed lines outside tests, across two entry-point families, so each family gets
  its own seats:
  - SQL (worker protocol, reports, items, jobs, wakes, purge): cold and silent-failure;
  - API (MCP tools, attention API, deliveries, core validator and scopes, plugins, docs): cold
    with the API-surface lens, and silent-failure with authorization.
- Each seat gets the list of already-queued findings, so it doesn't re-report them.

#### OpenTag whole-branch final review, results (2026-12-08)

Four Opus seats, with no Critical finding. API silent-failure: no Important either. Adjudication:


##### API cold seat (with the API-surface lens)
- I1 (Important, to the wave): client-facing texts say one event per item or dedupe on item id, but reopen wakes send another event under a new event_id. Fix: say an item gets another event when it reopens and dedupe on eventId / event_id. Places:
  - mcp-server.ts:878 (the session.attention description; it also omits job_id);
  - docs/assistant-connectors.md:76 ("only the item's ID goes to Grok");
  - plugin SKILL.md, both copies, ~line 165.
- M2: the attention:approvals consent copy doesn't mention Stop. This is the owner's open question 2; no change unless the owner rules.
- M3: scope descriptions:
  - jobs:cancel "Stop tasks it asked for" doesn't say sessions;
  - jobs:start says "sessions" even when sessions:reply is off.
  Consent copy was approved by the owner (R11: the copy stays as approved), so this is listed for the owner, with no change unless they rule. The SKILL table row (not consent copy) goes to the wave.
- M4 (to the wave): assistant-connectors.md tool table:
  - the jobs_cancel row says only tasks;
  - the requests_get and jobs_list rows don't mention mode.
- M5 (to the wave): plugin SKILL.md, both copies:
  - the reasons `actions` can be empty leave out a stopping or ended session;
  - too_many_requests lacks the exemption for allow, deny and answer on job_id items.
- M6 (to the wave): the MCP requests_get and jobs_list descriptions don't say mode reads as task after retention.

##### API silent-failure seat (with the authorization lens): no Critical or Important
- M1, folded into the deploy-order item: if the portal deploys before the migration, webhook bodies omit job_id, which `events/list` declares required. A job_id can't be invented, so the outcome is the runbook's: the migration goes first, and the runbook states what each order does. The portal's event-id fallback still covers the event id.
- M2 (unreachable; folded because it's cheap and in the same migration): `sessions_start` doesn't require `mcp_grant_live`, which every session tool and wake does. A grant that can't steer could start a session. Outcome: start refuses exactly as the session tools do when the grant isn't live.

##### SQL silent-failure seat: one Important
- I1 (Important, reachable though narrow; to the wave):
  - The state: a session is interrupted while its Mac is unseen, and the Mac's key then expires. The session reads ended, so the kill switch, suspension, grant end and the owner's Stop all skip it (Stop answers ended and does nothing).
  - What goes wrong: when the Mac reconnects (pending key or pasted renewal, with no new registration) and the same registration renews, the session is readmitted as `running` with no cancel, even though the grant is revoked or the workspace killed.
  - Probes p1 and p2 confirmed it.
  - Reach: a laptop asleep past its key expiry. The hosted session's own clock pauses during sleep (R8), so the session process survives.
  - Required outcome: a session that has read ended stays over for good. If its Mac comes back, the renew doesn't readmit it, and the Mac is told to stop it with an answer the current OpenSwap worker already treats as "stop this session". Sessions interrupted while unseen whose key stays valid are unchanged (R8).
- Notes, not findings:
  - R10's reply-budget exemption applies to any assistant with sessions:reply. That matches the existing model, where MCP grants see every session item.
  - Unseen sessions have no runtime bound until the key expires. Consistent with R8, and bounded by the I1 fix.

##### SQL cold seat: two Important, one Minor, one premise
- I1 (Important, reachable; to the wave): 30 days after a session job is confirmed, the purge nulls `submission`, so the Tasks tab shows it as mode task with session_state null, while requests_get and jobs_list still say session. Outcome: a session reads as a session in every listing for as long as its row exists.
- I2 (Important, narrow; to the wave):
  - The state: a session interrupted while claimed or starting is readmitted as running, and the Mac's later `starting` event then moves it backwards.
  - What goes wrong: the Tasks tab flips from working to null.
  - Outcome: a readmitted session's state never goes backwards.
- Minor, no change: jobs_cancel has no phase check, so it re-sets cancel on a stopping or ended session. The flag is harmless, and it's the only cancel that reaches a session the server wrongly reads as ended. Keep it as a safety net.
- Premise (crashed worker): the hosted process's stdin is a FIFO the worker writes and its stdout is a file. A crashed worker closes the FIFO, so the session takes no new messages or permission answers, and at most its in-flight turn finishes (auto-allowed tools only). That is the same exposure a task's process has on a crash today. No change.

Rulings:
- Every Important and Minor above goes to OpenTag's single cleanup wave, in
  `opentag-cleanup-notes.md` (items 1 to 13).
- The changes ship as a new migration, not edits to the branch's own. Production was checked
  read-only and has migrations only through `20261207090000`, but the PRs may merge and deploy
  separately.
- No change to the consent copy. It stays the owner's open question.
- Pre-dispatch ruling check (Opus) running: the notes carry status and refusal decisions on the
  kill-switch and allow paths.

Cleanup wave, ledger so far:
- the OpenTag migration's comment at :682 overclaims;
- the Task 4 and Task 1 Minors already ledgered;
- Task 5 items 1–2 above.
- Task 2 fix-round findings 1–5 above.
- OpenSwap final review: `allow` only while the detail is served (OpenTag); the docs' sleep note; the unused `stop()`.

## Status

- 2026-12-08: mar3co/opentag#524 filed; owner: "start building it".
- 2026-12-08: R1–R4 recorded. Research for the spec dispatched: OpenSwap worker, OpenTag
  SQL and app, Claude Code multi-turn and permission relay (three agents, Opus, owner's choice).
- 2026-12-08: R2's and R4's open points settled by the owner.
- 2026-12-08: research back (three Opus reports). R5–R7 recorded. Spec drafted:
  `plans/030-assistant-steerable-sessions.md`. Next: a cold spec review, then the owner's approval.
- 2026-12-08: cold spec review; R8–R10 recorded; spec revised (five tasks). Next: the owner's
  approval of the spec, its decisions to confirm and its copy.
- 2026-12-08: owner: "Approve the spec". Spec ACCEPTED with its seven decisions to confirm (starting
  needs the three scopes and three switches; a one-time session live check per Mac; prompts denied
  at once with a switch off, whole-call rule; follow-ups 1,000 characters, named, no `/`; the
  endings table incl. the kill switch and error turns; queued tasks expiring behind a session;
  Claude Code only) and its copy.
- 2026-12-08: Task 1 (OpenTag, `claude/030-protocol-validator` then `claude/030-sessions-start`
  from main 27309b26; plugins `claude/030-sessions-start` from 4bbb641) and Task 4 (OpenSwap
  `claude/030-session-host` from main b9f8b896) dispatched to fresh Opus implementers (briefs
  `task1-brief.md`, `task4-brief.md` in the session scratchpad). Pre-dispatch ruling check skipped:
  the briefs transcribe the accepted spec and add no ruling.
- 2026-12-08: Task 1 implemented (`10d6a61b`, `19cce79f`, plugins `cca8e54`); its four review
  seats dispatched.
- 2026-12-08: R11 recorded (starting a session also needs `jobs:cancel`); spec decision 1 and
  the Starting table amended to cite it.
- 2026-12-08: Task 1 reviewed (four seats, no Critical); fix round 1 notes written; mar3co/opentag#525
  filed. Task 4 implemented (`b89c7103`); its five review seats dispatched.
- 2026-12-08: Task 4 reviewed (five seats, no Critical); mar3co/openswap#272 filed. Task 1 notes amended
  by the pre-dispatch check. Fix round 1 dispatched for Tasks 1 and 4.
- 2026-12-08: Task 4 fix round 1 done (`d6a38de1`); its two review seats dispatched.
- 2026-12-08: OpenTag lanes moved into the session's own worktree (sibling-worktree hook); Task 1
  fix round resumed there.
- 2026-12-08: Task 4 settled at `d6a38de1` and pushed (`claude/030-session-host`). Task 5 dispatched.
- 2026-12-08: Task 1 fix round 1 done (`36a5d51f`, plugins `b1c5bb5`); its two review seats dispatched.
- 2026-12-08: Task 1 settled at `36a5d51f` and pushed (validator `10d6a61b`, plugins `b1c5bb5`).
  mar3co/opentag#527 filed. K1–K6 carried into Task 2; its pre-dispatch check is running.
- 2026-12-08: Task 2 brief amended (A1–A11) after its pre-dispatch check; Task 2 dispatched.
- 2026-12-08: Task 5 implemented (`0841b033`); its five review seats dispatched.
- 2026-12-08: Task 5 reviewed (five seats, no Critical); mar3co/openswap#273 and #274 filed. The OpenTag
  fence fix folded into Task 2. Fix round 1 notes written; pre-dispatch check running.
- 2026-12-08: Task 2 implemented (`b613900a`); its three review seats dispatched.
- 2026-12-08: pre-dispatch check amended both notes; Task 2's folded items and Task 5's fix round 1 dispatched.
- 2026-12-08: Task 2 reviewed (three seats, no Critical); folded items in `230abeeb`; fix round 1 running. Task 5 fix round 1 done (`b3f3b0d4`); its two seats dispatched.
- 2026-12-08: Task 5 settled at `b3f3b0d4` and pushed; its two last findings go to the cleanup wave.
- 2026-12-08: Task 2 settled at `045237f8` and pushed. Task 3 dispatched; OpenSwap's whole-branch review dispatched.
- 2026-12-08: OpenSwap whole-branch review done (two seats, no Critical); OpenSwap cleanup wave dispatched.
- 2026-12-08: Task 3 committed (`1b0b7481`); its cold seat and OpenTag's final review (four seats) dispatched.
- 2026-12-08: OpenSwap cleanup wave committed (`dc313af2`, +176/−78; full suite 8,364 passed). Item 1: `reports_session(local_id)` replaces `sessions_acknowledged()`; item 2: `_session_claims_epoch` keeps `mode` claims parseable for a registration that once accepted `hosted_sessions`, and the adapter's refusal fails them unlaunched. Its final seats (cold and silent-failure, Opus) are dispatched; under the hard budget, any non-Critical finding they raise becomes a tracked issue.
- 2026-12-08: OpenTag final review done (four seats, no Critical); cleanup notes written; pre-dispatch check running.
- 2026-12-08: OpenSwap cleanup wave, silent-failure seat: no Critical. Under the hard budget its findings are filed, not fixed:
  - mar3co/openswap#275: the prompt gate ignores a 403 or `closes_only` hold, so the prompt waits instead of being denied. Low reach: the owner removed from the workspace mid-session.
  - mar3co/openswap#276: the docs overclaim that a re-offered claim never launches. It does launch on a Codex pin switch within seconds.
- 2026-12-08: OpenSwap cleanup wave, cold seat: no Critical. Two Important, filed under the hard budget:
  - mar3co/openswap#277: an item withheld while notices are off never gets its close if the session ends meanwhile, which contradicts the new doc sentence. On OpenTag it closes as `unknown`.
  - The Codex-pin launch, added to mar3co/openswap#276 (the same case the silent-failure seat found).
  OpenSwap is settled at `dc313af2` and pushed; ready for the PR ask.
- 2026-12-08: pre-dispatch ruling check (Opus) on `opentag-cleanup-notes.md`. Amendments:
  - **Ruling 1 (key-expiry revival) withdrawn.** Unreachable with today's worker, which re-registers on every key change except rotation, so the renew answers `stale_epoch` and stops the session. Filed as mar3co/opentag#531. This reverses the controller's "to the wave" adjudication.
  - **Ruling 2:** Allow is keyed on the detail being served, never on the reported details switch. Pre-030 Macs never send it, but they do send detail.
  - **Ruling 3:** the notices check uses the reopening report's own value. "No second wake" applies only while the earlier wake hasn't been claimed. A claimed one may be discarded by deduplication or given up.
  - **Ruling 4:** Grok's `event_id` falls back to the item id as well.
  - **Ruling 5:** the job purge's other answers (idempotent replay) are unchanged. `requests_get` and `jobs_list` never read `task`, because the approval's submission is never purged and the row is deleted at 30 days. The docs are corrected to match.
  - **Ruling 6:** narrowed. A Stop's working-to-null is unchanged.
  - **Ruling 7:** a disabled workspace keeps `workspace_disabled`, and a replay from a grant that isn't live is refused.
  - One re-pass is running, because ruling 2, on the allow path, changed.
- 2026-12-08: the re-pass (the one allowed) found:
  - Ruling 3: "never attempted" instead of "unclaimed", because a retry resets `claimed_at` to null.
  - Ruling 5: the approval row is deleted 30 days after creation, once its job has ended.
  - Ruling 7: a replay in a killed or suspended workspace now answers `workspace_disabled`. Today the replay returns the existing request before the kill-switch check. This changes only for that case, to match the rule for grants that aren't live.
  The notes are final.
- 2026-12-08: Task 3 fix round 1 committed (`1d4fa31e`, +135/−27; iOS scheme 309 unit tests and 24 walkthroughs, all passed). The implementer added sign-in renewal to the temporary failures that keep the detail on screen, and fixed the 5-second refresh not restarting after Try again recovers. The controller checked the new screenshots: the idle item's own last message, and exactly one Last message on a waiting session. The fix round's cold seat is dispatched. Under the convergence rule, findings in this round's own code go to issues, not another round.
- 2026-12-08: OpenTag cleanup wave dispatched to a fresh Opus implementer, with the final notes, on `claude/030-app-tasks` over `1d4fa31e`, plus the plugins repository.
- 2026-12-08: Task 3 fix round review (cold, Opus): no Critical. Convergence ruling: Task 3 settles at `1d4fa31e` (pushed). Both Important findings, plus the Minor, are filed together as mar3co/opentag#535, one piece of work:
  - a sign-out started by an automatic read can be cut short by the new task id. This is a regression in the round's own code, with narrow reach: a freshly renewed token refused, which usually means the grant was already revoked.
  - a re-read on return or reappearance still wipes the detail and draft on a passing failure. This predates the round.
  - the keep-or-show decision is untested (the Minor).
- 2026-12-08: OpenTag cleanup wave committed: OpenTag `33b09f35` (new migration `20261210090000_assistant_session_follow_ups.sql`), plugins `2c80130`.
  - Gates: pgTAP 59 files, 3,585 assertions from a fresh build; portal 732; core 1,209; typecheck clean; lint 0 errors; plugin checks pass.
  - Mechanisms:
    - Allow is keyed on an open item under 24 hours old that has a detail.
    - Wakes are judged by the report's own notices switch, which is saved before items close or reopen, plus answerability and "no unattempted wake to that destination".
    - The purge keeps `{"mode":"session"}`, and a replay matches on the hash.
    - A late `starting` leaves a readmitted job alone.
    - `sessions_start` checks `mcp_grant_live` before a replay.
  - Items 10 (fenced and suspension tests) and 11 (formatting) were already fixed in `b613900a`.
  - Implementer's call: the scheduled Grok routine prompt keeps "item IDs", because `sessions_list` carries no event ids; only the webhook prompt says event IDs.
  - Final seats (cold and silent-failure, Opus) are dispatched. Under the hard budget, any non-Critical finding they raise becomes an issue.
- 2026-12-08: OpenTag cleanup wave, final seats (cold and silent-failure, Opus): no Critical. Filed under the hard budget:
  - mar3co/opentag#536: a reopen wake lost to a concurrent claim (a millisecond race), and a wake queued before a Stop still sent (older, fails safe).
  - mar3co/opentag#537: the docs omit the reopen exceptions and the per-subscription rule (Minor).
  - mar3co/opentag#538: Allow keyed on any detail rather than the call's fields (Minor, unreachable with today's Mac).
- **Plan 030 implementation complete (2026-12-08).** Every branch is settled and pushed:
  - OpenTag: `claude/030-protocol-validator` `10d6a61b` → `claude/030-sessions-start` `36a5d51f` → `claude/030-app-operations` `045237f8` → `claude/030-app-tasks` `33b09f35` (Task 3 plus the cleanup wave). The stack has been verified on top of the current main.
  - Plugins: `claude/030-sessions-start` `2c80130`.
  - OpenSwap: `claude/030-session-host` `d6a38de1` → `claude/030-session-items` `dc313af2`, on top of the current main.
  Waiting on the owner: opening PRs, merging (the migrations need an ask), the deploy order, the OpenSwap release, the TestFlight build, and the two open copy and "/" questions.
- 2026-12-08: owner rulings R12 (drop the "/" refusal) and R13 (consent line), plus the go-ahead to open all PRs and link both stacks. Changes: OpenSwap `fddad773`, OpenTag `42f16996`.
  - Cold seat (Opus): removing the slash check is safe. There is one route to stdin, always behind the sender's note, as single-line JSON, with slash commands off.
  - One Important: the copy overclaimed. It was corrected using the seat's own text, and that one string wasn't re-reviewed.
  - A doc reflow (Minor) was fixed.
  - OpenSwap's full suite: 8,364 passed. OAuth tests: 21 passed. Typecheck clean.
- 2026-12-08: PRs opened with chained bases and linked as native stacks.
  - OpenTag stack #545: #541 (validator), #542 (migration 20261208), #543 (migration 20261209), #544 (migration 20261210, plus the app).
  - Plugins: opentag-plugins#6.
  - OpenSwap stack #281: #279 and #280.
  - Production read-only: the latest migration is 20261207090000, and no live grant holds `jobs:start`.

## Rollout (2026-12-08)

The owner approved the rollout in the order below. Each OpenTag migration was applied to production when its PR merged, and its portal deploy finished before the next merge. Production checks were read-only.

- OpenTag #541 (validator) was merged as `7152e4d` and the portal deployed.
- OpenTag #542 was merged as `816224b`. Migration 20261208090000 is applied, the portal deployed, and `mcp_assistant_call` carries `sessions_start`.
- opentag-plugins#6 was merged as `a415c90`. Plugin versions stay at 1.0.0, as they have since the first commit. Submitting to the assistant directories is the owner's step.
- OpenSwap #279 and #280 were merged as `b255743` and `077a4bc`.
- OpenSwap #283 (release 0.4.6) was merged as `d0c1ceb`, with the version-only lockfile change, as in 0.4.5. Tag `v0.4.6` produced the signed arm64 and x86_64 builds. The release is published as Latest and the Homebrew cask update succeeded.
- OpenTag #543 was merged as `cb87525`. Migration 20261209090000 is applied and the portal deployed.
- OpenTag #544 was merged as `76d6fb8`. Migration 20261210090000 is applied and the portal deployed.
  - After #543's squash, GitHub's stack rebase left #544 carrying #543's original commits, which conflicted with the squash.
  - Main's tree matched #543's tip exactly, so main was merged into #544 taking #544's side in the nine conflicted files (`b82114e`, a normal push).
  - The resulting PR diff was byte-identical to #544's own change. CI passed on it.
- TestFlight: 1.0.2 (22) was archived from main `76d6fb8` (Release: live service, no sample data) and uploaded. Build 21 was the highest found locally.
- This PR (#282): both Windows runs failed on timing tests in main's code from before 030, a different pair each run, and were logged on #143. It is docs only.
- All 030 branches and worktrees are deleted, in OpenTag, OpenSwap and the plugins repo.
