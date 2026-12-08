# OpenSwap feature plan: sessions an assistant starts and steers

Status: DRAFT 2026-12-08, for the owner's approval. Rulings R1–R7, review
dispositions and progress: [030-assistant-steerable-sessions-record.md](030-assistant-steerable-sessions-record.md).
Tracking issue: mar3co/opentag#524. Extends plan 029 (assistant session
control) and plan 017 (remote tasks); their rules hold except where R1–R7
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
  `containment.py`), on a leased account's session profile
  (`CLAUDE_CONFIG_DIR`), with the task written once to `stdin.txt` and the
  stream-json output tailed from `stdout.jsonl`. One job runs per Mac at a
  time (`remote_worker_one_admission`; the provider lease guard), and while
  it runs the Claude lease blocks switching the live Claude login,
  auto-switch, adding accounts and slot moves. A task ends at its runtime
  limit (at most 4 hours), on cancel, or `interrupted` when the worker
  restarts or the Mac goes unseen for 15 seconds.
- **Session control for assistants** (plan 029). Session items
  (`permission`, `question`, `idle`) with `detail.last_message` and full
  message reads; `sessions_list`, `sessions_get`, `sessions_message_read`,
  `sessions_reply`; the `session.attention` wake; the Mac's **Replies from
  assistants** switch; reply origin, so a session sees which assistant
  answered; the 30-replies-an-hour budget per connection. A reply is bound to
  an open item that offers the action.
- **Claude Code as a hosted process.** `claude -p --input-format
  stream-json --output-format stream-json` keeps reading user messages from
  stdin across turns and ends each turn with a `result` line. With
  `--permission-prompt-tool stdio`, every decision that would otherwise ask
  arrives on stdout as a `control_request` (`can_use_tool`) and waits for a
  `control_response` (allow, with the input, or deny). `AskUserQuestion` and
  `ExitPlanMode` arrive the same way. The CLI can withdraw a request
  (`control_cancel_request`). This is how the Agent SDK runs Claude Code
  (Agent SDK 0.2.178, `_internal/query.py`; CLI 2.1.332). Decisions that
  settings already make (allow, deny and ask rules, the permission mode,
  hooks) are made first; only "ask" reaches the host.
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
  The 4-hour task limit still holds.
- **R6.** Every assistant connected to that workspace sees these sessions
  and, with permission, answers them, as with the owner's own sessions.
- **R7.** In the app, they appear in the Tasks tab, not the Sessions list.

Consequences stated to the owner before R5–R7: while a session is open, its
Mac runs no other task and OpenSwap can't switch Claude logins; a worker
restart ends it; the stdio control protocol is not documented for hosts
other than Anthropic's SDKs.

## Decisions in this spec for the owner to confirm

These follow from R1–R7 but change what a refusal means or what the owner
sees:

1. **Starting needs the permissions to steer.** `sessions_start` needs
   `jobs:start`, `sessions:read` and `sessions:reply`, and a Mac with
   **Replies from assistants** on. A session nobody can steer isn't started;
   `jobs_start` stays the way to run a one-shot task.
2. **The Mac's session switches apply.** Starting one needs **Tell me when a
   session needs me** and **Send details** on, since the assistant reads
   each turn's answer through them. **Only when I'm away from this Mac**
   doesn't hold these sessions' items back.
3. **Prompts follow R2 at the moment they arrive.** A prompt is relayed only
   while **Replies from assistants** is on; otherwise it is denied at once.
   The owner's answer from the app follows **Allow replies from my phone and
   watch**, as today. Stop always works.
4. **Follow-ups are replies.** A follow-up message is at most 1,000
   characters, and each one counts toward the connection's 30 replies an
   hour, as every assistant reply does. The first message is the start's
   `task` (up to 32,000 characters).
5. **How a session ends.** 30 minutes waiting with no reply: `succeeded`,
   with its last answer as `result.md`. Stop (app) or `jobs_cancel`:
   `cancelled`. 4 hours: `failed` (`runtime_limit_reached`). Worker restart
   or OpenSwap update: `interrupted`.
6. **Claude Code only.** A Mac whose account for the session is a Codex
   account fails it without running anything. Codex sessions are later work.

## Design

### Starting (OpenTag)

A new MCP tool, `sessions_start`, takes exactly `jobs_start`'s arguments
(`task` is the first message). It is a separate tool, not a mode of
`jobs_start`, so each tool keeps one meaning and one class for directory
reviews (Sensitive write, as `jobs_start`). It shares `jobs_start`'s caps
(at most 5 of the connection's started tasks or sessions that can still run;
30 requests a day across `jobs_request`, `jobs_start` and `sessions_start`)
and its idempotency namespace (a key used with one tool is
`idempotency_conflict` with another).

It starts at once only on a Mac whose current registration acknowledged
`origin`, `attention_origin` and the new `hosted_sessions` (below), with the
switches that decisions 1 and 2 name turned on. It never falls back to an
approval: a Mac
that hasn't acknowledged `hosted_sessions` answers `mac_needs_update`, with a
`next_step` saying the Mac must update OpenSwap. Its answer is the request,
submitted, with its `job_id`.

### Worker protocol (OpenSwap and OpenTag)

A new optional worker feature, `"hosted_sessions"`, negotiated like
`attention_origin`: a worker uses what follows only after a registration
whose `capabilities` the backend acknowledged with it.

- **Submission.** Optional `mode`: `"session"`; absent means a task. `poll`
  offers a `mode: "session"` job only to a registration that acknowledged
  `hosted_sessions` (as it does for `origin`).
- **Report.** An item of a hosted session carries `job_id` (that job's
  opaque ID). OpenTag accepts it only from a registration that acknowledged
  the feature, and only for a session job on the same Mac; it stores it on
  the item.
- **Replies.** Unchanged: `attention_replies` entries bound to the session's
  items, with `origin`.
- **Close reasons.** Unchanged set. An item closes `answered_by_assistant` or
  `answered_from_watch` when a reply decides it, `superseded` when Claude
  Code withdraws the prompt, and `session_ended` when the job ends.

**Rollout order** (as plan 029): the portal's validator
(`packages/core/src/worker-protocol.ts`) accepts `mode` and the item's
`job_id` first; a later deploy's migration acknowledges `hosted_sessions`;
then the OpenSwap release that sends them.

### Hosting the session (OpenSwap)

The worker runs a session job like a task (same claim, lease, account,
sandbox, folder, runtime limit and containment), except:

- Claude Code gets `--input-format stream-json` and
  `--permission-prompt-tool stdio` instead of `--permission-prompts none`,
  and stays open: the worker writes user messages and control responses to
  its stdin for the session's whole life. `--no-session-persistence`, the
  write-protected profile files, `--strict-mcp-config` and the per-Mac
  limits stay.
- The worker keeps the job `running` across turns and ends it as decision 5
  says. "Waiting for a reply" is any time with no turn running: after a
  turn's `result` with no message queued, or while a relayed prompt is
  unanswered.
- An allow answers with the tool's original input (or the answers to an
  `AskUserQuestion`), and never with `updatedPermissions`: an answer can
  never add a lasting rule to the account's settings.
- The control protocol is isolated in one module, and the live check
  (`openswap worker live-check`) runs a session round trip on the pinned
  binary: one relayed prompt allowed, one follow-up message answered. A
  Claude Code update that changes the protocol then fails the live check at
  re-pin, never a session.
- The minimum Claude Code version rises to the first release with every flag
  jobs and sessions pass (at least 2.1.259, the first with
  `--permission-prompts`). Today's floor (2.1.7) admits pins where every job
  would fail on an unknown option.

### Session items (OpenSwap)

The worker opens, reports and closes items for a session it hosts, without
hooks:

| Moment | Item | Actions offered |
| --- | --- | --- |
| A turn ends (its `result`), nothing queued | `idle`, `detail.last_message` and a message ref for the full answer | `message` |
| `can_use_tool` for `AskUserQuestion` | `question`, the questions and options | `answer`, `deny` |
| Any other `can_use_tool` (`ExitPlanMode` included) | `permission`, tool name and preview | `allow`, `deny` |

Offered actions follow the switches per origin, as for every session kind;
the item is reported at once (the away switch doesn't hold it); a reply is
applied by writing to the session's stdin (a message becomes the next turn,
a verdict or answer the `control_response`); the item closes as the table in
[Protocol](#worker-protocol-openswap-and-opentag) says. The hosted session
never shows up as one of the owner's own sessions (no hook reaches the
worker from the sandbox, and the worker doesn't count its own process as an
interactive session on that profile).

### Visibility, notices and the app (OpenTag)

- **Assistants (R6).** Items with a `job_id` are listed, read, answered and
  woken for exactly as other items are: every assistant connection that can
  see the Mac. `attention_item_json` gains `job_id`, so an assistant finds
  its session's items.
- **No notices (R4).** Items with a `job_id` never push the owner's phone or
  watch (`attention_claim_pushes`), never start or update a Live Activity
  (`session_live_request`), and are left out of the app's Sessions list
  (`attention_app_call` `list`), which also keeps them out of the badge and
  the watch's count on builds already installed.
- **Tasks tab (R7).** `tasks_list` marks a session task. `task_detail` adds,
  for a session: its state (working, waiting for a reply, needs an answer,
  ended), the last answer (with its message ref), and the open item with the
  actions the app may send now. The app answers through its existing `reply`
  operation with that item's ID, which accepts an item with a `job_id`.
- **Stop.** A new app operation, `task_stop`, under the app's existing
  `attention:approvals` scope (the authority that already starts tasks from
  the app), cancels the job as `jobs_cancel` does. No new app scope, so no
  new sign-in.

### Copy for the owner to approve

- Consent page, `jobs:start`: "Start tasks and sessions on your Macs without
  asking you first." (today: "Start tasks on your Macs without asking you
  first.")
- App Tasks tab, a session row: "Session · <assistant>"; its state:
  "Working", "Waiting for <assistant>", "Needs an answer", "Ended".
- App task detail, a session: **Stop**; confirmation "Stop this session?
  <assistant> can't continue it."
- `mac_needs_update` next step: "This Mac needs a newer OpenSwap to run
  sessions. Ask the owner to update it, or use jobs_start for a one-shot
  task."
- Older app builds show a session as a task with no session state and no
  Stop, until updated.

## Required outcomes

### Starting

| State | `sessions_start` answer |
| --- | --- |
| Grant lacks `jobs:start`, `sessions:read` or `sessions:reply` | not listed; a call is `insufficient_scope` |
| Mac acknowledged `origin`, `attention_origin` and `hosted_sessions`; folder offered; switches on | `submitted` with `job_id` |
| Mac lacks `hosted_sessions` | `mac_needs_update`, nothing created |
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
| Pinned Claude Code below the new floor | refused at pin and at launch, as today for 2.1.7 |
| First turn ends | an `idle` item with `job_id`, last answer in `detail`, full answer readable; one `session.attention` wake per subscribed assistant that can see the Mac; no push, no Live Activity |
| Assistant `message` on that item | `applied`; next turn runs with it; item closes `answered_by_assistant` |
| Settings already allow or deny a tool | decided by settings; no item |
| A tool would ask, **Replies from assistants** on | a `permission` item; Claude waits |
| A tool would ask, **Replies from assistants** off | denied at once; no item |
| Assistant `allow` | the tool runs with its original input; no rule is saved |
| Assistant `deny` | the tool is refused; Claude carries on |
| `AskUserQuestion` | a `question` item; `answer` gives Claude the chosen options |
| Claude Code withdraws a prompt | the item closes `superseded` |
| Switch turned off while a prompt waits | pending assistant replies refused (plan 029 rule); the prompt waits for the owner or ends with the session |
| Owner answers from the app, phone-and-watch replies on | applied; item closes `answered_from_watch` |
| Owner answers, phone-and-watch replies off | `replies_off` |
| 30 minutes waiting with no reply | session ends `succeeded`; `result.md` is the last answer; open item closes `session_ended` |
| Owner taps Stop, or `jobs_cancel` | `cancelled`; open item closes `session_ended` |
| 4 hours | `failed` `runtime_limit_reached` |
| Worker restart, OpenSwap update, Mac unseen 15 seconds | `interrupted`; open item closes `session_ended` |
| Another task submitted to the Mac meanwhile | queued until the session ends (one job per Mac) |

### Seeing it

| Viewer | Outcome |
| --- | --- |
| Any assistant that can see the Mac, `sessions:read` | lists and reads the items, with `job_id` |
| Assistant without `sessions:reply`, or another workspace's connection | can't answer (`insufficient_scope`), can't see it (`not_found`) |
| App, Sessions list, badge, watch count | never includes these items (installed builds too) |
| App, Tasks tab | "Session · <assistant>", its state, last answer, open prompt, Stop |
| Older app build, Tasks tab | a task, no session state, no Stop |

## Tasks

Each task names the split rule its boundary relies on.

### Task 1 (OpenTag): start, link, visibility and the app operations (split rule: migration)

Two PRs, two deploys, as plan 029 Task 4: first the portal validator
accepting `mode` and the item's `job_id`; then the migration and the portal
code that uses it: `hosted_sessions` in the capability list; `mode` on
submissions and the `poll` gate; `job_id` on items (validated) and in item
JSON; `sessions_start` in `mcp_assistant_call`; the push, Live Activity and
Sessions-list exclusions; `tasks_list` and `task_detail` session fields;
`task_stop`; the `reply` operation accepting a session item; the
`sessions_start` MCP tool and consent copy; `docs/remote-workers.md`,
`docs/attention-api.md` and `docs/assistant-connectors.md`. A third PR in the
plugins repository adds `sessions_start` to the skill, the review cases and
the tool class table.

### Task 2 (OpenTag Apple app): the Tasks tab (split rule: seats)

The session row and state, last answer with Read more, the open prompt with
the existing reply controls, Stop with its confirmation. Against Task 1's
operations as this spec names them; runs beside Tasks 3 and 4.

### Task 3 (OpenSwap): hosting the session (split rule: size)

`hosted_sessions` and `mode` in the protocol and the reference server; the
session launch (stdin kept open, the control-protocol module, prompt relay
and its deny-at-once rule, follow-ups, interrupt and end, the 30-minute end,
the result); the version floor; the live check's session round trip;
`docs/worker-protocol.md` and the CHANGELOG. Exposes to Task 4 one interface:
the session's events (turn ended, prompt asked, prompt withdrawn, ended) and
its inputs (message, verdict, answers, stop). Runs beside Task 1.

### Task 4 (OpenSwap): session items (split rule: size)

Items for hosted sessions through Task 3's interface: opening, `job_id` in
the report (only after acknowledgement), actions per origin, the away bypass,
applying replies, closing; the worker never counting its own session as the
owner's. After Task 3.

## Review seats

Tasks 1, 3 and 4 touch authorization and lifecycle paths: the cold diff-only
seat and the silent-failure seat (both Opus) on each, plus the API-surface
lens on Task 1 (scopes, tool descriptions and visibility rules SQL must
enforce). Task 2: the cold seat and screenshots. Task 3 also gets a
concurrency read of the stdin writer, the stdout tail and cancel racing.

## Test plan

- pgTAP: every row of the Starting and Seeing tables; `job_id` refused from
  an unacknowledged registration and for another Mac's job; push, Live
  Activity and list exclusions; `task_stop` per scope; `reply` on a session
  item from the app and from assistants per switch.
- Portal: tool listing per scope, the validator accepting the new fields,
  `sessions_start` argument validation, item JSON with `job_id`.
- OpenSwap pytest, with a fake Claude Code that speaks the stream-json
  control protocol: every row of the Running table; no `updatedPermissions`
  ever sent; no new field before acknowledgement; the floor.
- Apple: the Tasks tab states and Stop in UI tests; screenshots for review.
- Live, by the owner: re-pin and live-check; from a connected assistant,
  start a session, allow one prompt, send one follow-up, watch it in the
  Tasks tab, stop it there; confirm no notice reached the phone or watch.

## Deliberately outside this plan

- Codex sessions (the app-server could host one).
- A session the owner sees or takes over on the Mac (a window or Claude
  Desktop): blocked by the channel confirmation at every start (R1).
- Sessions that survive a worker restart.
- Running other tasks on the Mac while a session is open.
- A clean "end" tool distinct from `jobs_cancel`.
- Follow-up messages longer than 1,000 characters.
