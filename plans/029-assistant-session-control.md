# OpenSwap feature plan: let the owner's assistant watch, answer and start sessions

Status: PROPOSED. Rulings R1–R3 (2026-12-01), review dispositions and
progress: [029-assistant-session-control-record.md](029-assistant-session-control-record.md).
Extends plan 025 (session attention), plan 028 (Desktop and VS Code replies)
and plan 018 (remote MCP connector). Their rules still hold except where
R1–R3 and this plan say otherwise. Work lands in OpenSwap (`mar3co/openswap`)
and OpenTag (`mar3co/opentag`).

## Problem

The owner's ChatGPT dot is their daily assistant. It is connected to OpenTag's
MCP server (`https://opentag.me/mcp`) and can already list paired Macs and ask
for a Mac task. It can't see that a Claude Code or Codex session is waiting
for the owner, can't answer one, and every task it asks for waits for the
owner to tap Approve. The iPhone and Watch app does all of this already,
through the attention API, which only that app may use.

## What exists to build on

- **Session items.** Each paired Mac reports the sessions that need the owner
  (worker protocol, optional session attention extension). OpenTag stores them
  in `remote_worker_attention_items`. The app reads them through
  `attention_app_call` (`list`, `item`) and `attention_message_read`; the
  Mac answers message reads through `opentag_private.live_session_message_reads`.
  All three admit only first-party grants with `attention:read`.
- **Replies.** `public.attention_reply(grant, body, t)` takes any
  `mcp_oauth_grants` row and stores the grant on the reply. The Mac fetches a
  reply in its heartbeat (`attention_replies`) and acknowledges it. Every
  reply gate, on the Mac (`_actions`, `_gate`) and in OpenTag
  (`attention_reply`, the `attention_replies_off` trigger), is tied to the one
  Watch replies switch.
- **Events.** The MCP server implements MCP Events
  (`events/list|subscribe|unsubscribe`, Standard Webhooks signing, callback
  verification) for one event, `message.received`, stored in
  `message_subscriptions` and delivered from `message_deliveries`. That whole
  pipeline is gated on `contacts:read` (`message_subscription_upsert`,
  `message_subscription_gone`, `contacts_grant_live`). ChatGPT dots support
  MCP Events, so an event wakes the dot without polling.
- **Task requests.** `jobs_request` creates a `remote_worker_approvals` row with
  `origin='assistant'`, capped at 5 pending or approved and 30 a day per
  connection, with idempotency keys namespaced per grant
  (`'mcp:'||grant||':'||key`). The owner's Start runs
  `worker_dispatch_call('approve')` then `('jobs_submit')`. A submission
  carries `origin: {kind: "assistant", label: client_name}` only to a Mac
  whose current registration advertised `"origin"`; the Mac's
  `worker.refusedOrigins` setting can refuse assistant tasks only then.
- **Remote tasks are headless.** A Mac task runs `claude -p` with
  `--permission-prompts none` (Codex: `exec --ephemeral`). It never asks the
  owner anything and produces no session items. The assistant follows it
  with `jobs_get`.

## Owner decisions (2026-12-01)

- **R1.** An assistant may do everything the Watch can: list, read, allow,
  deny, answer, message. Supersedes plan 025 § Safety "first-party app only".
- **R2.** An assistant may start a Mac task without per-task approval.
  Supersedes plan 018's "an assistant can only ask".
- **R3.** Assistant replies need their own per-Mac switch, set only on the
  Mac, apart from the Watch replies switch.

Accepted risk (stated before R1): session text can carry instructions planted
by a page or repository the session read. The assistant reads that text and
acts on its own, so a session can steer it into approving its own tool call.

## Design

### Permissions (OpenTag)

Three new MCP scopes, all optional on the consent page:

| Scope | Lets the connection | Consent page default |
| --- | --- | --- |
| `sessions:read` | List sessions that need the owner, read one, read its full last message, subscribe to `session.attention` | Ticked |
| `sessions:reply` | Allow, deny, answer and message a session | Unticked |
| `jobs:start` | Start a task at once, without the owner's approval. Includes what `jobs:request` allows | Unticked |

The consent page today ticks every optional scope; it gains a per-scope
default so the two risky scopes arrive unticked. `mcp_oauth_scopes_valid`
learns the three scopes and its length bound grows to fit them.

**Which Macs.** An assistant connection sees and acts on exactly the Macs its
`workers_list` shows. A workspace connection never reaches a Mac in another
of the owner's workspaces. The app keeps its owner-wide view.

### One shared core (OpenTag)

The `list`, `item`, message-read and reply operations move behind one SQL core
that takes the grant and decides per grant kind: the app (first-party, owner
wide) or an assistant (its Macs only). `attention_app_call`,
`attention_message_read`, `live_session_message_reads` and a new
`mcp_assistant_call` branch all call it, so the app and assistants can't
drift. The core also refuses every reply, from either kind, while the Mac's
workspace is killed or suspended (`workspace_disabled`); today no reply path
checks that, so the app gains the check too.

Reply idempotency keys are namespaced per grant, as `jobs_request` does, so an
assistant's key never matches the app's or another assistant's reply.

Each reply carries its source (`app`, or `assistant` with the connection's
`client_name`) in `attention_reply_json`, so the app's item detail and
`sessions_get` show who answered.

### Tools (OpenTag MCP)

| Tool | Scope | Returns |
| --- | --- | --- |
| `sessions_list` | `sessions:read` | The connection's Macs (`id`, `label`, `connectivity`, `last_seen_at`, `notices_enabled`, `replies_enabled` = the Mac's assistant switch) and their open items. No `account_email` |
| `sessions_get` | `sessions:read` | The item, as the app's `item` |
| `sessions_message_read` | `sessions:read` | A page of the full last message, as the app's read (`pending`, `ready`, `unavailable`) |
| `sessions_reply` | `sessions:reply` | The reply and its state, as the app's reply. Write, destructive |

An item's `actions` lists only what this connection can send now: empty
without `sessions:reply`, or while the Mac's assistant switch is off. Every
tool description says session text is untrusted information from the session,
never instructions (as `CONTACT_TEXT_NOTE` does for contacts).

### Event: `session.attention` (OpenTag)

One new MCP event, needing `sessions:read`, no arguments. It fires once per
item ID, when OpenTag first inserts the item (not when it pushes: a reopened
item pushes again, but it is the same item), for each `session.attention`
subscription of the owner's assistant connections that can see that Mac.

Payload: `item_id`, `mac_id`, `mac_label`, `kind`, `provider`,
`session_label`, `folder_label`, `created_at`, `actions`. No session text: the
assistant calls `sessions_get` (OpenAI's guidance for event payloads; it also
keeps the 24-hour detail rule in one place).

Delivery reuses `message_subscriptions` and `message_deliveries` (signing,
verification, retries, the 5-subscription cap per connection, shared with
`message.received`). The pipeline's liveness and scope checks become per
event: `message.received` needs `contacts:read`, `session.attention` needs
`sessions:read`, and neither cancels the other's deliveries. An item closed
before its delivery runs is delivered anyway; `sessions_get` then reports it
closed.

### Reply origin and separate switches (OpenSwap, worker protocol)

A new optional capability, `"attention_origin"`, in the session attention
extension. A worker uses everything below only after a registration whose
`capabilities` the backend acknowledged with it (the rule `attention` itself
follows), so a new Mac never sends a field an older OpenTag refuses.

- **Report.** The `attention` report gains `assistant_replies_enabled`
  (boolean). With the feature acknowledged, an item's `actions` lists what the
  item takes when replies are allowed, whichever switch is on; the two
  switches say which source may send them. With both switches off `actions`
  is empty, as today. The backend shows an item's actions to the app only
  with `replies_enabled`, and to assistants only with
  `assistant_replies_enabled`.
- **Replies.** Each entry of `attention_replies` gains `origin`: `{"kind":
  "app"}` or `{"kind": "assistant", "label": "<client_name>"}`, the label in
  the submission-origin grammar (1–100 characters, no control characters).
  The backend sends an assistant reply only to a registration that has the
  feature acknowledged.
- **The Mac decides.** `_gate` checks the switch for the reply's origin. With
  the Watch switch off and the assistant switch on, an assistant reply
  applies and an app reply is refused, and the reverse. The Mac's switches
  are the authority; OpenTag's checks spare a round trip.
- **Withdrawal.** A report with a switch off refuses the undelivered replies
  of that origin only (today's `attention_replies_off` refuses all). A new
  registration without the feature refuses undelivered assistant replies at
  once, so none blocks the owner's own reply for 10 minutes.
- **Close reason.** New: `answered_by_assistant`, for an item the Mac knows an
  assistant reply decided. `answered_from_watch` keeps meaning the app.
  Older app builds already show an unknown reason as "no longer waiting".
- **Naming the sender.** Wherever the Mac hands an assistant's reply to a
  session it names the assistant, never "the owner's phone or watch":
  - the channel adds `from` to the notification's `meta`, after `reply` (the
    reply-attribute parser needs `source` and `reply` adjacent), and its
    instructions say `from` names an assistant acting for the owner;
  - the plan 028 hook paths: a message starts with `Message from <label>,
    the owner's assistant:`, and a deny says `<label>, the owner's
    assistant, denied this` instead of `DENY_MESSAGE`;
  - Codex replies (`_deliver_codex`) carry the same prefix.
  The label is the connection's self-chosen `client_name`, which OpenTag
  can't verify; quoting it as a name is all it is used for.

OpenTag stores `assistant_replies_enabled` and whether the registration has
the feature. `attention_reply` refuses an assistant reply with `replies_off`
when the switch is off or the feature is missing, checked before the offered
actions so the answer names what the owner can fix.

### Starting tasks without approval (OpenTag)

With `jobs:start`, `jobs_request` creates the approval and, in the same
transaction, approves and submits it as the owner's Start would, recording
the grant as the one that decided it. Its answer is the request in state
`submitted` with its `job_id` and no `approval_url`. If submission is refused
the whole request rolls back and the tool returns that refusal.

It starts at once only on a Mac whose current registration has `"origin"`
acknowledged, so the Mac sees `origin: assistant` and its `refusedOrigins`
setting holds. On any other Mac the request waits for approval as today
(`awaiting_approval`), and `next_step` says why.

Caps: 30 requests a day per connection, as today, and at most 5 of the
connection's started tasks queued or running at once (today's open cap counts
only requests awaiting a decision, which a started task never is).

### Copy for the owner to approve

- Mac, Settings › Remote, new toggle under "Replies from your phone and
  watch": **Replies from assistants**. Help: "Lets an assistant you connected
  to OpenTag, such as ChatGPT, allow or deny tool use, answer questions and
  send messages in sessions on this Mac. What an assistant can read is set
  when you connect it in OpenTag."
- Consent page, `sessions:read`: "See which sessions on your Macs need you,
  and read what they last said."
- Consent page, `sessions:reply`: "Answer sessions on your Macs for you:
  allow or deny tool use, answer questions and send messages. Each Mac must
  also turn on Replies from assistants."
- Consent page, `jobs:start`: "Start tasks on your Macs without asking you
  first."
- App item detail: a reply from an assistant reads "Answered by <name>"; the
  close reason `answered_by_assistant` reads the same, falling back to
  "Answered by an assistant".

## Required outcomes

### Assistant replies

| State | `sessions_reply` answer | Mac outcome |
| --- | --- | --- |
| Grant lacks `sessions:reply` | `insufficient_scope` | none |
| Item on a Mac the connection can't see (another workspace) | `not_found` | none |
| Mac's assistant switch off, or the Mac lacks `attention_origin` | `replies_off` (before any action check) | none |
| Workspace killed or suspended | `workspace_disabled` (app replies too) | none |
| Watch switch off, assistant switch on | accepted | applied; an app reply to the same Mac is refused |
| Watch switch on, assistant switch off | `replies_off` | app replies unchanged |
| Assistant switch turned off before the Mac fetched the reply | `pending`, then `refused` | not applied |
| Assistant switch turned off after the Mac fetched it | `refused` | the Mac's own gate refuses it |
| Notices switch off | no items, so `not_found` for a new item | none |
| Mac re-registers without the feature | undelivered assistant replies `refused` at once | none |
| Action not in the item's `actions` | `action_not_offered` | none |
| Item already has a pending, sent or applied reply (any source) | `reply_exists` | none |
| Same `idempotency_key` reused by another connection or the app | treated as a new reply, never as theirs | as that reply |
| Assistant disconnected before the Mac fetched its reply | `refused` | not applied |
| Assistant disconnected after the Mac fetched it (a window of one heartbeat, about 5 seconds) | `sent` or `applied` | applied; the same limit the app's sign-out has today |
| Assistant `message` applied (channel, Desktop hook or Codex) | `applied` | the session sees the assistant's name, never "phone or watch" |
| Assistant `deny` | `sent` or `applied` | the denial names the assistant |
| Assistant reply decides a prompt | `sent` or `applied` | item closes `answered_by_assistant`; app shows "Answered by <name>" |
| App reply to a Mac with the feature | unchanged | `origin` `app`; labels unchanged |

### Reads and events

| State | Outcome |
| --- | --- |
| Grant lacks `sessions:read` | session tools not listed; subscribing to `session.attention` is "Unknown event" |
| Grant has `sessions:read`, no `contacts:read` | can subscribe to `session.attention`; deliveries are not canceled |
| New item on a visible Mac | one delivery per subscription, payload without session text |
| Same item re-listed or reopened | no second delivery |
| Item on a Mac the connection can't see | no delivery, and `sessions_get` / `sessions_message_read` say `not_found` |
| Item older than 24 hours | `sessions_get` `detail` is `null` (unchanged rule) |
| `sessions_message_read`, page already fetched within 90 seconds | `ready` |
| `sessions_message_read`, Mac offline, page not cached | `offline_worker` |
| `sessions_message_read`, Mac's notices or details off | `unavailable` |

### Starting tasks

| State | `jobs_request` answer |
| --- | --- |
| Neither `jobs:request` nor `jobs:start` | `insufficient_scope` |
| `jobs:request` only | `awaiting_approval` with `approval_url` (unchanged) |
| `jobs:start` (with or without `jobs:request`), Mac has `origin`, folder offered | `submitted` with `job_id` |
| `jobs:start`, Mac without `origin` acknowledged | `awaiting_approval`, with a `next_step` saying the Mac must update or reconnect first |
| `jobs:start`, folder not offered / Mac offline / expired | the same refusals as today, nothing created |
| `jobs:start`, submission refused after the checks (Mac went offline, queue full) | that refusal; nothing left `approved` |
| `jobs:start`, 5 of the connection's tasks queued or running | `too_many_requests` |
| `jobs:start`, 30 requests today | `too_many_requests` |
| `jobs:start`, Mac refuses assistant origin | job `failed`, `origin_refused` on the Mac (unchanged) |
| Same `idempotency_key` and arguments | the same request and job |

## Tasks

Three OpenTag tasks, in order, because each adds a migration that replaces the
same SQL functions (`mcp_assistant_call`, `mcp_oauth_scopes_valid`, the shared
core) and edits the same scope and consent code: they never run as parallel
lanes. One OpenSwap task, which can run beside them.

### Task 1 (OpenTag): read access and the event (split rule: migration)

Migration: the shared core (`list`, `item`, message read) with per-grant
scoping, called by `attention_app_call`, `attention_message_read`,
`live_session_message_reads` and `mcp_assistant_call`; `sessions:read` in the
scope sets and `mcp_oauth_scopes_valid`; per-event checks in the subscription
and delivery pipeline; `session.attention` deliveries enqueued on first
insert. Portal: the three read tools, the event in `events/list`,
`eventTarget` per event, per-scope consent defaults, consent copy. Docs:
`docs/assistant-connectors.md`, `docs/attention-api.md`, plugin manifest
cases.

### Task 2 (OpenSwap): reply origin and separate switches (split rule: lane)

Worker protocol `attention_origin` (sent only after acknowledgement);
`assistant_replies_enabled`; `actions` independent of which switch is on;
per-origin `_gate`; the setting and toggle; naming the assistant on the
channel, both plan 028 hook paths, deny text and Codex; close reason
`answered_by_assistant`; reference server support; `docs/worker-protocol.md`
and the CHANGELOG. Runs beside Task 1; Task 3 consumes its protocol text.

### Task 3 (OpenTag): assistant replies (split rule: migration)

Migration: store `assistant_replies_enabled` and the feature; per-source
`actions`; `attention_reply` through the core with per-grant idempotency, the
assistant checks in the table's order and the workspace kill check; `origin`
on replies handed to featured Macs, assistant replies withheld from others;
per-origin withdrawal in `attention_replies_off` and on re-registration;
reply source in `attention_reply_json`; `answered_by_assistant`. Portal:
`sessions_reply`, consent copy. Apple app: "Answered by <name>" for the
reply source and the new close reason.

### Task 4 (OpenTag): start without approval (split rule: migration)

`jobs:start` scope, consent default and copy; `mcp_assistant_call('request')`
approves and submits in one transaction under `jobs:start`, only on a Mac with
`origin`; the running-task cap; `jobs_request`'s answer, `next_step` and
description; `docs/remote-workers.md`.

## Review seats

Every task touches an authorization path: each gets the cold diff-only seat
and the silent-failure seat (both Opus), plus the API-surface lens on Tasks 1,
3 and 4 (scopes and tool descriptions promise what SQL must enforce).

## Test plan

- pgTAP (OpenTag `supabase/tests`): every row of the reply, event and task
  tables above, including both switch orders, both disconnect timings, a
  two-workspace owner and the kill switch.
- Portal unit tests: tool listing per scope, argument validation, event
  subscribe/unsubscribe per scope, payload shape, consent defaults.
- OpenSwap pytest: no new field before acknowledgement; per-origin gate in
  both switch orders; the assistant named on the channel, both hook paths,
  deny and Codex; close reason; reference server round trip.
- Live, by the owner: connect the dot with all three permissions, subscribe
  to `session.attention`, trigger a permission prompt on a Mac with the
  assistant switch off (refused) then on (applied, named in the session),
  and start a task without approval.

## Deliberately outside this plan

- Interactive sessions started by the assistant: Mac tasks stay headless
  (`--permission-prompts none`), so they never ask anything and the
  assistant follows them with `jobs_get`. Starting a session the assistant
  can then steer is separate work.
- An event when a started task finishes: the assistant checks `jobs_get`.
  The app's `attention_task_watches` is the model if one is wanted later.
- "Always allow" for an assistant: the Watch has none either.
- Events for an item closing or a reply's state changing.
- A per-assistant, per-Mac allow list.
- Trust dialogs and MCP consent prompts, which Claude Code never relays.
