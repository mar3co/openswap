# OpenSwap feature plan: sessions an assistant starts and steers

Status: ACCEPTED 2026-12-08 by the owner, with its decisions to confirm and
its copy. Rulings R1–R10, review dispositions and progress:
[030-assistant-steerable-sessions-record.md](030-assistant-steerable-sessions-record.md).
Tracking issue: mar3co/opentag#524. Extends plan 029 (assistant session
control) and plan 017 (remote tasks); their rules hold except where R1–R10
and this plan say otherwise. Work lands in OpenSwap (`mar3co/openswap`),
OpenTag (`mar3co/opentag`) and the public plugins repository
(`mar3co/opentag-plugins`).

## Problem

An assistant connected to OpenTag can start a task on the owner's Mac
without approval (`jobs_start`, plan 029 Task 5). A task is one headless
`claude -p` run: it gets one prompt, every permission prompt is denied, and
the assistant sees only its final `result.md`. The assistant can't answer a
question the session asks, allow a command the account's settings would ask
about, or send a follow-up. Plan 029 left a session the assistant can keep
steering out on purpose.

## What exists to build on

- **Remote tasks** (OpenSwap `src/openswap/worker/`). A claimed job runs as
  its own launchd job under Seatbelt (`claude_exec.py` `claude_argv`,
  `containment.py` `LaunchdContainment`), on a leased account's session
  profile (`CLAUDE_CONFIG_DIR`), with the task written once to `stdin.txt`
  (the wrapper's `< "$d/stdin.txt"`) and the stream-json output tailed from
  `stdout.jsonl`. One job runs per Mac at a time
  (`remote_worker_one_admission`; the provider lease guard), and while it
  runs the Claude lease blocks switching the live Claude login, auto-switch,
  adding accounts and slot moves. A queued job must start within 2 hours.
  A task ends at its `runtime_limit_s` (60 s to 4 h), on cancel, `cancelled`
  (`worker_disabled`) when OpenSwap quits or updates, and `interrupted` when
  the worker dies. OpenTag marks a job `interrupted` provisionally when its
  Mac is unseen for 15 seconds; the Mac keeps running it and reconciles the
  real outcome later. Live mode needs evidence that passed every gate in
  `REQUIRED_GATES` (`live.py`), shared by Codex and Claude.
- **Session control for assistants** (plan 029). Session items
  (`permission`, `question`, `idle`) with `detail.last_message` and full
  message reads; `sessions_list`, `sessions_get`, `sessions_message_read`,
  `sessions_reply`; the `session.attention` wake; the Mac's **Replies from
  assistants** switch; an assistant's message reaches a session named as
  "<label>, the owner's assistant", and text starting with `/` was refused (withdrawn, R12);
  the 30-replies-an-hour budget per connection. A reply is bound to an open
  item that offers the action; `allow` is offered only when **Send details**
  is on and the preview shows the whole call (`attention.py` `_actions`). One
  invalid item refuses the whole attention report. The report carries the
  notices and both replies switches, not **Send details**.
- **Claude Code as a hosted process.** `claude -p --input-format
  stream-json --output-format stream-json` keeps reading user messages from
  stdin across turns and ends each turn with a `result` line. With
  `--permission-prompt-tool stdio`, every decision that would otherwise ask
  arrives on stdout as a `control_request` (`can_use_tool`), several at once
  for parallel calls and subagents, each waiting for its `control_response`
  (allow, with the input, or deny). `AskUserQuestion` and `ExitPlanMode`
  arrive the same way. The CLI can withdraw a request
  (`control_cancel_request`). A host sends `initialize` first and can ask
  for `session_state_changed` frames (`idle`, `running`,
  `requires_action`); a finished background command or agent can start a
  turn with no user message. Decisions that settings already make (allow,
  deny and ask rules, the permission mode, hooks) are made first; only "ask"
  reaches the host. This is how the Agent SDK runs Claude Code (Agent SDK
  0.2.178, `_internal/query.py`, `_internal/transport/subprocess_cli.py`;
  CLI 2.1.332).
- **The app's Tasks tab** lists each Mac's recent tasks, assistant-started
  ones labeled with the assistant's name, and opens a task's prompt and
  result (`tasks_list`, `task_detail`). It has no Stop.

## Owner decisions (2026-12-08)

- **R1.** The session runs in the background like a task: in the worker,
  sandboxed, no window, unattended.
- **R2.** The session's permission prompts go to the assistant, which may
  allow or deny them. Answering needs `sessions:reply` and the Mac's
  **Replies from assistants** switch; without either, prompts are denied as
  a task's are.
- **R3.** `jobs:start` ("Start tasks") lets an assistant start one. No new
  scope or consent checkbox.
- **R4.** No notice to the owner's iPhone or Watch for these sessions. The
  owner follows them in the OpenTag app, can stop one there, and can answer
  its prompts in the assistant's place.
- **R5.** A session ends on its own after 30 minutes waiting for a reply.
  The task runtime limit still holds.
- **R6.** Every assistant connected to that workspace sees these sessions
  and, with permission, answers them, as with the owner's own sessions.
- **R7.** In the app, they appear in the Tasks tab, not the Sessions list.
- **R8.** A Mac that drops off the network keeps its session going; the
  assistant picks it back up when the Mac reconnects.
- **R9.** Disconnecting the assistant that started a session (or its removal
  from the workspace) ends the session.
- **R10.** Only follow-up messages count toward an assistant's 30 replies an
  hour; allowing, denying or answering these sessions' prompts doesn't.

Consequences stated to the owner: while a session is open, its Mac runs no
other task and OpenSwap can't switch Claude logins; OpenSwap quitting,
updating or crashing ends it; the stdio control protocol is not documented
for hosts other than Anthropic's SDKs.

## Decisions in this spec for the owner to confirm

These follow from R1–R10 but change what a refusal means or what the owner
sees:

1. **Starting needs what steering needs.** `sessions_start` needs
   `jobs:start`, `jobs:cancel` (R11), `sessions:read` and `sessions:reply`, and a Mac with **Tell
   me when a session needs me**, **Send details** and **Replies from
   assistants** on. A session nobody could steer isn't started; `jobs_start`
   stays the way to run a one-shot task. **Only when I'm away from this Mac**
   doesn't hold these sessions back.
2. **A Mac checks sessions once.** A Mac runs sessions only after the owner
   runs the live check on its pinned Claude Code with OpenSwap's new
   version, which adds a session round trip. Tasks keep running on today's
   evidence meanwhile; until then `sessions_start` answers
   `mac_needs_update`.
3. **Prompts.** A prompt reaches the assistants only while those three
   switches are on when it arrives; otherwise it is denied at once. `allow`
   is offered only when the preview shows the whole call, as for every
   session today, so a call too long to show (a long command, a large file
   write) can only be denied unless the account's settings already allow
   it. The owner's answer from the app follows **Allow replies from my phone
   and watch**, as today. Stop always works.
4. **Follow-ups.** A follow-up message is at most 1,000 characters and
   counts toward the 30 an hour (R10). It reaches the session named as from
   the assistant ("Reply from <label>, the owner's assistant:"), or as the
   owner's from the app, and text starting with `/` was refused (withdrawn, R12), as for every
   session today. The first message is the start's `task` (up to 32,000
   characters).
5. **How a session ends.**

   | Cause | Job ends | Result |
   | --- | --- | --- |
   | 30 minutes waiting with no reply (R5) | `succeeded` | the last finished turn's answer as `result.md`; waiting prompts are denied and nothing runs after the deadline |
   | Stop in the app, or `jobs_cancel` | `cancelled` | — |
   | Its starting assistant disconnected or removed (R9); workspace killed or suspended | `cancelled` | — |
   | The start's `runtime_limit_s` (at most 4 hours) | `failed` (`runtime_limit_reached`) | — |
   | A turn ends in an error (the account's usage limit, an API error, output over the stream cap) | `failed`, with that turn's diagnostic | — |
   | OpenSwap quits or updates | `cancelled` (`worker_disabled`) | — |
   | The worker crashes | `interrupted` | — |

6. **Tasks wait behind a session.** A task submitted to a Mac with an open
   session waits; if the session holds the Mac past the task's 2-hour start
   window, the task ends `expired`.
7. **Claude Code only.** A Mac whose account for the session is a Codex
   account fails it without running anything. Codex sessions are later work.

## Design

### Starting (OpenTag)

A new MCP tool, `sessions_start`, takes exactly `jobs_start`'s arguments
(`task` is the first message). It is a separate tool, not a mode of
`jobs_start`, so each tool keeps one meaning and one class for directory
reviews (Sensitive write, as `jobs_start`). It shares `jobs_start`'s caps (at
most 5 of the connection's started tasks or sessions that can still run; 30
requests a day across `jobs_request`, `jobs_start` and `sessions_start`) and
its idempotency namespace.

It starts at once only on a Mac whose current registration acknowledged
`origin`, `attention_origin` and `hosted_sessions` (below), with decision 1's
switches on as last reported. It never falls back to an approval. Its answer
is the request, submitted, with its `job_id`.

### Worker protocol (OpenSwap and OpenTag)

A new optional worker feature, `"hosted_sessions"`, negotiated like
`attention_origin`: a worker offers it only when its live evidence includes
the session gate for the pinned binary (decision 2), and uses what follows
only after a registration whose `capabilities` the backend acknowledged with
it.

- **Submission.** Optional `mode`: `"session"`; absent means a task. `poll`
  offers a `mode: "session"` job only to a registration that acknowledged
  `hosted_sessions` (as it does for `origin`).
- **Report.** The `attention` report gains `details_enabled` (boolean). An
  item of a hosted session carries `job_id`. OpenTag accepts `job_id` for a
  session job of the same Mac in any state (a report racing a Stop is never
  refused); naming another Mac's job or a task is invalid, as any malformed
  item is. A worker never reports a hosted session's item without its
  `job_id`: without the acknowledgement it withholds the item.
- **Renew.** A session job that OpenTag marked `interrupted` only because its
  Mac went unseen returns to `running` when its Mac renews it (R8). Tasks
  keep today's rule.
- **Replies.** Unchanged: `attention_replies` entries bound to the session's
  items, with `origin`. A reply that reaches the Mac after its session ended
  is acknowledged `item_closed` and never extends the session.
- **Close reasons.** Unchanged set: `answered_by_assistant` and
  `answered_from_watch` when a reply decides an item; `superseded` when
  Claude Code withdraws a prompt or a turn starts without a message;
  `session_ended` when the job ends.

**Rollout order** (as plan 029): the portal's validator
(`packages/core/src/worker-protocol.ts`) accepts `mode`, `details_enabled`
and the item's `job_id` first; a later deploy's migration acknowledges
`hosted_sessions`; then the OpenSwap release that offers it.

### Hosting the session (OpenSwap)

The worker runs a session job like a task (same claim, lease, account,
sandbox, folder, runtime limit and launchd containment), except:

- Claude Code gets `--input-format stream-json` and
  `--permission-prompt-tool stdio` instead of `--permission-prompts none`;
  the worker sends `initialize`, asks for session state frames, and keeps a
  writable stdin for the session's whole life (a change to
  `LaunchdContainment`'s wrapper and its launch proofs).
  `--no-session-persistence`, the write-protected profile files,
  `--strict-mcp-config` and the per-Mac limits stay.
- **What the worker writes.** Only frames it builds itself with a JSON
  encoder: a user message (the first task, a follow-up), a
  `control_response` to a request it holds, an interrupt. Reply text is
  only ever a string value inside such a frame, so it can never become a
  frame (no forged allow, no `set_permission_mode`).
- **Allow** answers with the tool's original input (or the
  `AskUserQuestion` answers), and never with `updatedPermissions`: an answer
  never adds a lasting rule to the account's settings.
- **Waiting** is any time Claude Code reports `idle`, or `requires_action`
  with no turn running. The 30-minute clock runs only then. At the deadline
  the worker denies every waiting prompt, interrupts, and ends the session
  as decision 5 says; nothing runs after it.
- The control protocol lives in one module. The live check gains a session
  gate on the pinned binary (one relayed prompt allowed, one follow-up
  answered), kept apart from the gates live mode needs, so a Claude Code
  update that changes the protocol fails that gate at re-pin and turns
  sessions off, never tasks.
- The minimum Claude Code version rises to the first release with every flag
  jobs and sessions pass (at least 2.1.259, the first with
  `--permission-prompts`). Today's floor (2.1.7) admits pins where every job
  would fail on an unknown option.
- While the Mac can't reach OpenTag the session keeps running (R8); replies
  wait until it reconnects, and the 30-minute clock keeps running.

### Session items (OpenSwap)

The worker opens, reports and closes items for a session it hosts, without
hooks:

| Moment | Item | Actions it can offer |
| --- | --- | --- |
| Claude Code reports `idle` after a turn | `idle`, `detail.last_message`, a message ref for the full answer | `message` |
| A turn starts without a message (background work finished) | the `idle` item closes `superseded` | — |
| Each `can_use_tool` for `AskUserQuestion` | `question`, the questions and options | `answer`, `deny` |
| Each other `can_use_tool` (`ExitPlanMode` included) | `permission`, tool name and preview | `allow` (whole call shown, details on), `deny` |
| `control_cancel_request` | that item closes `superseded` | — |

Several prompts can be open at once, one item each. Actions follow the
switches per origin, as for every session kind; with notices, details or
assistant replies off when a prompt arrives, the worker denies it at once
and opens no item (decision 3). Items are reported at once (the away switch
doesn't hold them). A reply is applied by writing its frame to the
session's stdin. Messages carry the sender note plan 029 defined. The
hosted session never shows up as one of the owner's own sessions (no hook
reaches the worker from the sandbox, and the worker doesn't count its own
process as an interactive session on that profile).

### Visibility, notices and the app (OpenTag)

- **Assistants (R6).** Items with a `job_id` are listed, read, answered and
  woken for exactly as other items are: every assistant connection that can
  see the Mac. `attention_item_json` gains `job_id`, so an assistant finds
  its session's items.
- **No notices (R4).** Items with a `job_id` never push the owner's phone or
  watch, open or close (`attention_claim_pushes`, the close-push kinds),
  never start or update a Live Activity (`session_live_request`), and are
  left out of the app's Sessions list (`attention_app_call` `list`), which
  also keeps them out of the badge and the watch's count on builds already
  installed.
- **Open items close with their session.** OpenTag closes a session's open
  items (`unknown`) when its job reaches a confirmed end, when its Mac is
  removed, or after its Mac has been unseen for 30 minutes; reported again
  by the Mac, they reopen (today's rule for `unknown`).
- **Reply budget (R10).** `allow`, `deny` and `answer` on an item with a
  `job_id` don't count toward the 30 an hour; `message` does.
- **Grant end and the kill switch (R9).** Ending a grant (disconnect,
  removal from the workspace, expiry) cancels the running sessions it
  started, as it already cancels its queued tasks. Killing or suspending the
  workspace cancels its running sessions.
- **Tasks tab (R7).** `tasks_list` marks a session task. `task_detail` adds,
  for a session: its state (working, waiting for a reply, needs an answer,
  ended), the last answer (with its message ref), and its open items with
  the actions the app may send now. The app answers through its existing
  `reply` operation with an item's ID, which accepts an item with a
  `job_id`.
- **Stop.** A new app operation, `task_stop`, under the app's existing
  `attention:approvals` scope (the authority that already starts tasks from
  the app), cancels the job as `jobs_cancel` does. No new app scope, so no
  new sign-in.

### Copy for the owner to approve

- Consent page, `jobs:start`: "Start tasks and sessions on your Macs without
  asking you first." (today: "Start tasks on your Macs without asking you
  first.")
- Disconnecting an assistant in OpenTag, where the copy now says its running
  tasks still run: "Its running tasks still finish. Sessions it started
  stop."
- App Tasks tab, a session row: "Session · <assistant>"; its state:
  "Working", "Waiting for <assistant>", "Needs an answer", "Ended".
- App task detail, a session: **Stop**; confirmation "Stop this session?
  <assistant> can't continue it."
- `mac_needs_update` next step: "This Mac can't run sessions yet: it needs a
  newer OpenSwap, and the owner runs the live check on it once. Use
  jobs_start for a one-shot task."
- Older app builds show a session as a task with no session state and no
  Stop, until updated.

## Required outcomes

### Starting

| State | `sessions_start` answer |
| --- | --- |
| Grant lacks `jobs:start`, `jobs:cancel`, `sessions:read` or `sessions:reply` (R11) | not listed; a call is `insufficient_scope` |
| Mac acknowledged `origin`, `attention_origin` and `hosted_sessions`; folder offered; switches on | `submitted` with `job_id` |
| Mac lacks `hosted_sessions` (older OpenSwap, or no session gate for its pin) | `mac_needs_update`, nothing created |
| Mac registered within 30 seconds, no `capabilities` yet | `offline_worker` (as `jobs_start`) |
| **Replies from assistants** off | `replies_off`, nothing created |
| **Tell me when a session needs me** or **Send details** off | `unavailable`, `next_step` names the switch, nothing created |
| Folder not offered, Mac offline, workspace killed or suspended | the same refusals as `jobs_start` |
| 5 of the connection's started tasks or sessions can still run | `too_many_requests` |
| 30 requests today across the three tools | `too_many_requests` |
| Same `idempotency_key` and arguments | the same request and job |
| Same key used with `jobs_request` or `jobs_start` | `idempotency_conflict` |
| `jobs_request` and `jobs_start` | unchanged |

### Running

| State | Outcome |
| --- | --- |
| Session claimed on a Claude account | runs; first turn is `task`; job `running` |
| Account for it is a Codex account | job `failed`, nothing runs |
| Pinned Claude Code below the new floor | refused at pin and at launch |
| A turn ends, Claude Code `idle` | an `idle` item with `job_id` and the answer; one `session.attention` wake per subscribed assistant that can see the Mac; no push, no Live Activity |
| Assistant `message` on that item | `applied`; the next turn runs with it, named as from the assistant; item closes `answered_by_assistant`; counts toward 30 an hour |
| Message text starts with `/` | applied as plain text (R12; was `refused`) |
| Background work starts a turn with no message | the `idle` item closes `superseded`; no message can be sent until the next `idle` |
| Settings already allow or deny a tool | decided by settings; no item |
| A tool would ask; notices, details and assistant replies on | a `permission` item; that call waits |
| A tool would ask; any of those three off | denied at once; no item |
| Two calls ask at once (parallel tools, a subagent) | two items, each answered on its own |
| Whole call shown | `allow` and `deny` offered |
| Call too long to show | only `deny` offered |
| Assistant `allow` | the tool runs with its original input; no rule is saved; doesn't count toward 30 an hour |
| Assistant `deny` | the tool is refused; Claude carries on |
| `AskUserQuestion` | a `question` item; `answer` gives Claude the chosen options |
| Claude Code withdraws a prompt | the item closes `superseded` |
| Assistant replies switch turned off while a prompt waits | pending assistant replies refused (plan 029 rule); the prompt waits for the owner, or the session ends at 30 minutes |
| Owner answers from the app, phone-and-watch replies on | applied; item closes `answered_from_watch` |
| Owner answers, phone-and-watch replies off | `replies_off` |
| Reply accepted at 29:58, reaches the Mac after the session ended | acknowledged `item_closed`; the session stays ended |
| 30 minutes waiting with no reply | waiting prompts denied; `succeeded`; `result.md` is the last finished turn's answer; open items close `session_ended` |
| A turn ends in an error | `failed` with that turn's diagnostic; open items close `session_ended` |
| Owner taps Stop, or `jobs_cancel` | `cancelled`; open items close `session_ended` |
| Starting assistant disconnected or removed; workspace killed or suspended | `cancelled`; open items close `session_ended` |
| `runtime_limit_s` reached | `failed` `runtime_limit_reached` |
| OpenSwap quits or updates | `cancelled` `worker_disabled`; open items close `session_ended` |
| Worker crashes | `interrupted`; open items close when OpenTag learns the end, or after 30 minutes unseen |
| Mac unseen 15 seconds, then back | the job reads `interrupted` meanwhile, then `running` again on renew; items stay open and answerable; replies are delivered after reconnect |
| Mac unseen 30 minutes | OpenTag closes the open items `unknown`; they reopen if the Mac reports them again |
| Another task submitted meanwhile | waits; `expired` if not started within its 2-hour window |

### Seeing it

| Viewer | Outcome |
| --- | --- |
| Any assistant that can see the Mac, `sessions:read` | lists and reads the items, with `job_id` |
| Assistant without `sessions:reply` | can read, can't answer (`insufficient_scope`) |
| A connection in another workspace | `not_found` |
| App, Sessions list, badge, watch count | never includes these items (installed builds too) |
| Owner's phone and watch | no push when items open or close, no Live Activity |
| App, Tasks tab | "Session · <assistant>", its state, last answer, open prompts, Stop |
| Older app build, Tasks tab | a task, no session state, no Stop |

## Tasks

Each task names the split rule its boundary relies on.

### Task 1 (OpenTag): protocol and start (split rule: migration)

Two PRs, two deploys, as plan 029 Task 4: first the portal validator
accepting `mode`, `details_enabled` and the item's `job_id`; then the
migration and the portal code that uses it: `hosted_sessions` in the
capability list; `mode` on submissions and the `poll` gate; storing
`details_enabled`; `job_id` on items (validated as above) and in item JSON;
re-admission on renew (R8); `sessions_start` in `mcp_assistant_call` with
its scopes, switch checks and caps; grant end and the kill switch cancelling
running sessions (R9); the `sessions_start` MCP tool, the consent and
disconnect copy; `docs/remote-workers.md`, `docs/assistant-connectors.md`. A
third PR in the plugins repository adds `sessions_start` to the skill, the
review cases and the tool class table.

### Task 2 (OpenTag): notices, the app's operations and closing (split rule: migration)

Migration and portal: items with a `job_id` excluded from pushes (open and
close), the Live Activity and the Sessions list; closing a session's items
with its job, its Mac's removal or 30 minutes unseen; the reply budget
exemption (R10) and the `reply` operation accepting a session item;
`tasks_list` and `task_detail` session fields; `task_stop`;
`docs/attention-api.md`. After Task 1 (it reads `job_id`).

### Task 3 (OpenTag Apple app): the Tasks tab (split rule: seats)

The session row and state, last answer with Read more, the open prompts with
the existing reply controls, Stop with its confirmation. Against Task 2's
operations as this spec names them; runs beside Tasks 4 and 5.

### Task 4 (OpenSwap): hosting the session (split rule: size)

`hosted_sessions` and `mode` in the protocol and the reference server; the
launchd wrapper's writable stdin; the control-protocol module (initialize,
state frames, the frames-only writer, prompt relay, allow without
`updatedPermissions`, interrupt); follow-ups; the 30-minute end and the
deadline; error turns; staying up while offline; the version floor; the
live check's separate session gate and offering `hosted_sessions` only with
it; `docs/worker-protocol.md` and the CHANGELOG. Exposes to Task 5 one
interface: the session's events (idle, turn started without a message,
prompt asked, prompt withdrawn, ended) and inputs (message, verdict,
answers, stop). Runs beside Task 1.

### Task 5 (OpenSwap): session items (split rule: size)

Items for hosted sessions through Task 4's interface: opening one per
prompt, `job_id` in the report only after acknowledgement and never an item
without it, `details_enabled` in the report, actions per origin and the
whole-call rule, the deny-at-once rule, the away bypass, the sender note and
the `/` refusal, applying replies, late replies, closing; the worker never
counting its own session as the owner's. After Task 4.

## Review seats

Tasks 1, 2, 4 and 5 touch authorization and lifecycle paths: the cold
diff-only seat and the silent-failure seat (both Opus) on each, plus the
API-surface lens on Tasks 1 and 2 (scopes, tool descriptions and visibility
rules SQL must enforce). Task 4's silent-failure seat covers the launchd
containment change, and it gets a concurrency read of the stdin writer, the
stdout tail and cancel racing. Task 3: the cold seat and screenshots.

## Test plan

- pgTAP: every row of the Starting and Seeing tables; `job_id` refused from
  an unacknowledged registration, for another Mac's job and for a task, and
  accepted for a cancelled session job; re-admission on renew for sessions
  only; grant end and kill switch cancelling sessions; push, close-push,
  Live Activity and list exclusions; item closing at 30 minutes unseen and
  reopening; `task_stop` per scope; `reply` on a session item from the app
  and from assistants per switch; the budget exemption.
- Portal: tool listing per scope, the validator accepting the new fields,
  `sessions_start` argument validation, item JSON with `job_id`.
- OpenSwap pytest, with a fake Claude Code that speaks the stream-json
  control protocol: every row of the Running table; the writer never emits
  a frame built from reply text; no `updatedPermissions` ever sent; no new
  field before acknowledgement; no hosted item without `job_id`; the floor;
  the session gate kept apart from live mode's gates.
- Apple: the Tasks tab states and Stop in UI tests; screenshots for review.
- Live, by the owner: update, re-pin and live-check; from a connected
  assistant, start a session, allow one prompt, send one follow-up, watch it
  in the Tasks tab, stop it there; confirm no notice reached the phone or
  watch.

## Deliberately outside this plan

- Codex sessions (the app-server could host one).
- A session the owner sees or takes over on the Mac (a window or Claude
  Desktop): blocked by the channel confirmation at every start (R1).
- Sessions that survive OpenSwap quitting, updating or crashing.
- Running other tasks on the Mac while a session is open.
- A clean "end" tool distinct from `jobs_cancel`.
- Follow-up messages longer than 1,000 characters.
- Allowing a call too long to preview.
