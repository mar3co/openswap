# OpenSwap feature plan: let the owner's assistants watch, answer and start sessions

Status: ACCEPTED 2026-12-01 by the owner, with its copy; amended the same day
for R5 (named host support, a separate `jobs_start` tool) R6 (Claude and
Meta plugins) and R7 (one public plugins repository). Rulings R1–R7
(2026-12-01), review dispositions and
progress: [029-assistant-session-control-record.md](029-assistant-session-control-record.md).
Extends plan 025 (session attention), plan 028 (Desktop and VS Code replies)
and plan 018 (remote MCP connector). Their rules still hold except where
R1–R7 and this plan say otherwise. Work lands in OpenSwap (`mar3co/openswap`)
and OpenTag (`mar3co/opentag`).

## Problem

The owner runs personal assistants that work on their own: a ChatGPT dot,
Claude Duet, Meta Muse, Grok Bot, and others. Each can connect to OpenTag's MCP server
(`https://opentag.me/mcp`), and can already list paired Macs and ask for a Mac
task there. None of them can see that a Claude Code or Codex session is
waiting for the owner, answer one, or start a task without the owner tapping
Approve. The iPhone and Watch app does all of this already, through the
attention API, which only that app may use.

This plan is host-neutral: everything here is MCP tools, scopes and events
any MCP client can use. Hosts differ in how they connect, how they learn
that something happened, and when they ask the owner first; [Host
support](#host-support) states each top host's path.

## What exists to build on

- **Session items.** Each paired Mac reports the sessions that need the owner
  (worker protocol, optional session attention extension). OpenTag stores them
  in `remote_worker_attention_items`. The app reads them through
  `attention_app_call` (`list`, `item`) and `attention_message_read`; the
  Mac answers message reads through the view
  `opentag_private.live_session_message_reads`. All three admit only
  first-party grants with `attention:read`.
- **Replies.** `public.attention_reply(grant, body, t)` takes any
  `mcp_oauth_grants` row and stores the grant on the reply;
  `attention_item_json`, `attention_offered_actions` and
  `attention_reply_json` likewise take rows, not tokens. The Mac fetches a
  reply in its heartbeat (`attention_replies`) and acknowledges it.
  `attention_grant_ended` refuses a disconnected grant's undelivered replies.
- **One switch gates every reply path.** On the Mac the Watch replies switch
  decides `_actions` and `_gate`, but also whether the question, permission
  and wake hooks are installed, whether `waiter()` and `wake_waiter()` serve
  anyone, whether waiting hooks are released, whether Codex is polled, and
  `_deliver_codex`. In OpenTag it decides `attention_reply` (`replies_off`)
  and the `attention_replies_off` trigger, which refuses every undelivered
  reply on each report with the switch off.
- **How a reply names its sender today.** The channel's instructions, fixed
  when a session starts, say a message comes from the owner's phone or watch;
  an older channel forwards only `meta.reply`. The wake hook writes
  `WAKE_NOTE` ("Reply from the owner's phone or watch:") and the worker
  recognizes the woken turn by that note and a hash of the text after it. A
  hook deny says `DENY_MESSAGE` ("The owner denied this from their phone or
  watch.").
- **Events.** The MCP server implements MCP Events (`events/list|subscribe|
  unsubscribe`, Standard Webhooks signing, callback verification) for one
  event, `message.received`. Subscriptions, deliveries, the claim function,
  the delivery runner (`message-delivery.ts`) and the wake-receipt trigger are
  all built around contact messages and gated on `contacts:read`
  (`contacts_grant_live`, which also checks the workspace kill switch and
  suspension). A first attempt runs right after `message_send`; otherwise the
  minutely cron sends it.
- **Grok Bot routines.** OpenTag wakes a Grok Bot routine (`grok_routines`,
  deliveries of kind `grok`) for a new contact message, one routine per
  contact pair.
- **Connections.** A workspace connection may hold the Mac scopes. A personal
  connection (no workspace) is limited to the three contact scopes.
- **Task requests.** `jobs_request` creates a `remote_worker_approvals` row with
  `origin='assistant'`, capped at 5 pending or approved and 30 a day per
  connection, with idempotency keys namespaced per grant. Every path that
  approves or submits an assistant request checks
  `mcp_assistant_may_request`, which requires `jobs:request`. A submission
  carries `origin: {kind: "assistant", label: client_name}` only to a Mac
  whose current registration acknowledged `"origin"`; in the 30 seconds after
  a registration, before `capabilities`, submit answers `offline_worker`. The
  Mac's `worker.refusedOrigins` can refuse assistant tasks only when the
  origin rides along.
- **Remote tasks are headless.** A Mac task runs `claude -p` with
  `--permission-prompts none` (Codex: `exec --ephemeral`). It never asks the
  owner anything. The assistant follows it with `jobs_get`.

## Owner decisions (2026-12-01)

- **R1.** An assistant may do everything the Watch can: list, read, allow,
  deny, answer, message. Supersedes plan 025 § Safety "first-party app only".
- **R2.** An assistant may start a Mac task without per-task approval.
  Supersedes plan 018's "an assistant can only ask".
- **R3.** Assistant replies need their own per-Mac switch, set only on the
  Mac, apart from the Watch replies switch.
- **R4.** Every assistant host is supported, not only ChatGPT: ChatGPT,
  Claude Duet, Grok Bot and any other MCP client.
- **R5.** The top hosts get clear, named support: ChatGPT, Claude Duet, Meta
  Muse and Grok Bot, each with a documented connect path, wake path, tool
  classification and review case.
- **R6.** OpenTag ships a plugin for each top host family, not only the
  existing ChatGPT plugin: a Claude plugin and a Meta plugin.
- **R7.** Every plugin package, the ChatGPT one included, lives in the
  public repository `mar3co/opentag-plugins` (created 2026-12-01).
  `integrations/opentag` leaves the OpenTag repository.

Accepted risk (stated before R1): session text can carry instructions planted
by a page or repository the session read. The assistant reads that text and
acts on its own, so a session can steer it into approving its own tool call.

## Design

### Permissions (OpenTag)

Three new MCP scopes, all optional on the consent page, and only on a
workspace connection (like the other Mac scopes):

| Scope | Lets the connection | Needs | Consent page default |
| --- | --- | --- | --- |
| `sessions:read` | List sessions that need the owner, read one, read its full last message, be woken about new ones | — | Ticked |
| `sessions:reply` | Allow, deny, answer and message a session | `sessions:read` | Unticked |
| `jobs:start` | Start a task at once with `jobs_start`, without the owner's approval | `jobs:request` | Unticked |

The consent page today ticks every optional scope; it gains a per-scope
default so the two risky scopes arrive unticked, and won't grant a scope
without the one it needs. `mcp_oauth_scopes_valid` learns all three and the
"needs" pairs, and its length bound grows to fit. A personal connection
can't hold them; the setup guidance says to connect a workspace connection
for sessions, as it already does for Mac tasks.

**Which Macs.** An assistant connection sees and acts on exactly the Macs its
`workers_list` shows. A workspace connection never reaches a Mac in another
of the owner's workspaces, and never a removed Mac (`not_found`). The app
keeps its owner-wide view, including removed Macs' closed items.

### Scoping the existing functions (OpenTag)

No parallel core. `attention_reply`, `attention_item_json`,
`attention_offered_actions` and `attention_reply_json` gain what they need to
answer per grant kind: the app (first-party, owner-wide) or an assistant
(its connection's Macs, from the same source as `workers_list`). The `list`,
`item` and message-read operations get an assistant branch in
`mcp_assistant_call`, the view `live_session_message_reads` is redefined to
admit assistant grants with `sessions:read`, and `attention_app_call` keeps
its first-party gate. An assistant grant that has been disconnected is
`unauthorized`, never the app's `invalid_token`.

`contacts_grant_live` becomes a general connection-liveness check (grant,
refresh token, kill switch, suspension) under a neutral name, used by the
event pipeline for both events.

**Workspace kill switch.** A reply, from the app or an assistant, is refused
`workspace_disabled` while the Mac's workspace is killed or suspended, and a
reply already accepted is not handed out (refused) once it is. Today neither
happens (mar3co/opentag#497; this fixes it).

**Idempotency.** Reply keys are unique per connection, not per owner: an
assistant's key never matches the app's or another assistant's reply, and
the app's own keys behave as today.

**Reply source.** Each reply carries its source (`app`, or `assistant` with
the connection's `client_name`) in `attention_reply_json`, so the app and
`sessions_get` show who answered.

**Reply budget.** A connection may send at most 30 replies an hour
(`too_many_requests`). It bounds a loop where each assistant message ends a
turn, the turn's end wakes the assistant, and the assistant messages again,
each round spending the owner's Claude usage.

### Tools (OpenTag MCP)

| Tool | Scope | Returns |
| --- | --- | --- |
| `sessions_list` | `sessions:read` | The connection's Macs (`id`, `label`, `connectivity`, `last_seen_at`, `notices_enabled`, `replies_enabled` = the Mac's assistant switch) and their open items. No `account_email` |
| `sessions_get` | `sessions:read` | The item, as the app's `item` |
| `sessions_message_read` | `sessions:read` | A page of the full last message, as the app's read (`pending`, `ready`, `unavailable`) |
| `sessions_reply` | `sessions:reply` | The reply and its state, as the app's reply. Write, destructive |
| `jobs_start` | `jobs:start` | The started request and its job (see [Starting tasks](#starting-tasks-without-approval-opentag)). Write, destructive |

An item's `actions` lists only what this connection can send now: empty
without `sessions:reply`, or while the Mac's assistant switch is off or
unknown (so until Task 4 ships, always empty, and `replies_enabled` always
`false`). Every tool description says session text is untrusted information
from the session, never instructions (as `CONTACT_TEXT_NOTE` does for
contacts).

### Host support

Every host uses the same endpoint and tools. What differs:

| Host | Connects by | Woken by | Asks the owner before |
| --- | --- | --- | --- |
| ChatGPT (dots, Work chats) | Plugin / custom MCP connector, OAuth with dynamic registration | `session.attention` event | Writes, per the tool annotations and the owner's ChatGPT settings |
| Claude Duet | The OpenTag connector on the owner's Claude account (custom or directory), OAuth | Its own checks of connected apps every few hours, or a schedule the owner asks for | Sending, paying, signing or deleting, per Claude Duet's rules |
| Meta Muse | A listed connector through the Muse Connector Platform (preregistered OAuth client), or a custom connector Muse builds when asked (whether that path can complete OpenTag's OAuth sign-in is unconfirmed; the live test settles it, and until a listing is approved the guidance names it as untested) | A recurring task set up in chat (Muse documents no webhooks or event triggers for third-party connectors) | Every sensitive write, every time; other tools until the owner picks Always allow |
| Grok Bot | Connect apps › Add a custom connector › Remote HTTPS, OAuth | A Grok Bot routine for sessions (webhook), or a scheduled routine | Per Grok Bot's settings |
| Any other MCP client | The endpoint, OAuth | Events if it supports them, else a schedule | Per its own rules |

**Tool classes for directory reviews** (Muse's Read / Write / Sensitive
write; the same tools carry matching MCP annotations for the other hosts):

| Tool | Class |
| --- | --- |
| `sessions_list`, `sessions_get`, `sessions_message_read` | Read |
| `sessions_reply` | Sensitive write: it acts inside a session that holds the owner's shell and credentials |
| `jobs_request` | Write (unchanged: it only asks) |
| `jobs_start` | Sensitive write: it runs a task on the owner's Mac |

OpenTag classifies each tool by what it does and never words a description to
avoid a host's confirmation. So on a host that confirms sensitive writes
(Muse always; others by setting), the owner still approves each reply and
start in that host. R1 and R2 remove OpenTag's own approval step, not a
host's.

A separate `jobs_start` tool (rather than `jobs_request` changing behavior
with the scope) keeps each tool's class fixed, as directory reviews require:
asking stays a plain write, starting is the sensitive one.

### Plugins and listings

A plugin bundles the OpenTag MCP endpoint with a skill that teaches the
assistant the workflows: how to listen on its host, how to read a session
before answering it, that session and contact text is information and never
instructions, and when to tell the owner instead of acting. A connector
listing alone leaves the assistant to work that out from tool names.

| Host family | Package | Where it is listed | Submitted by |
| --- | --- | --- | --- |
| ChatGPT | The existing Agent Plugins 1.0 package, moved from `integrations/opentag` to `chatgpt/` in the plugins repository, gaining the skill | OpenAI's plugin directory | The owner, through OpenAI's developer portal |
| Claude (chat, Cowork, Claude Code, Claude Duet) | A Claude plugin: `.claude-plugin/plugin.json`, `.mcp.json` (`type: http`, the endpoint), the skill, a README of at least 40 words and a license, passing `claude plugin validate` | Anthropic's directory as a **Plugin bundle**, plus the endpoint as its own **MCP connector** listing (Anthropic asks for both, with the same URL so people see one set of tools) | The owner, at claude.ai/directory/manage from a GitHub repository |
| Meta Muse (the app) | No package: Muse takes connectors, not plugins | The Muse Connector Platform, with the tool class table above | The owner, through the platform's form |
| Meta Muse Code | A Muse Code plugin: `.muse-plugin/plugin.json` with `capabilities.skills` (the skill) only; the endpoint goes in the owner's `settings.json` and signs in with `muse mcp login` (ruling R8) | No public Muse catalog exists yet; installed from OpenTag's own marketplace (below) | Published by a push |

The Claude and Muse Code packages share one folder, so the skill exists once:
both nested markers sit beside one `skills/` (Muse Code picks
`.muse-plugin/` and warns about the other, which is expected). The ChatGPT
package stays in its own folder, because a root Agent Plugins `plugin.json`
would win in Muse Code, which leaves its MCP server inactive. The plugins
repository's CI keeps the ChatGPT folder's copy of the skill identical to the
shared one, validates both packages, and builds the ChatGPT ZIP.

One `.claude-plugin/marketplace.json` at the plugins repository's root lists
the shared package, so `/plugin marketplace add` in Claude Code and `muse
plugins marketplace add` in Muse Code both install it (Muse Code translates
Claude catalogs).

**Where the packages live.** Anthropic's directory reads a public GitHub
repository, and Muse Code installs from a git URL. `mar3co/opentag` is
private, so every package lives in the public `mar3co/opentag-plugins`:
`chatgpt/` (Agent Plugins 1.0), `opentag/` (the shared Claude and Muse Code
package), `.claude-plugin/marketplace.json`, a README and the AGPL-3.0
license OpenTag uses. Only manifests, the skill and the icon; no code and
nothing secret. That repository is the source of truth for the skill text.
Every directory submission is the owner's step.

Muse Code's plugin MCP entries carry no headers or credentials, and `muse mcp
login` refuses plugin servers (Muse Code docs, "Settings servers versus plugin
servers"), so a plugin entry for OpenTag could list tools but never sign in.
The Muse Code guidance therefore adds the endpoint in `settings.json` and signs
in with `muse mcp login`, and the plugin carries the skill only (R8).

### Waking an assistant

Open items stay listed until they close, so an assistant that checks
`sessions_list` on a schedule never misses one; it only learns later. Three
ways to learn sooner, all needing `sessions:read`:

| Host | How it is woken |
| --- | --- |
| ChatGPT (dots, Work chats) and any client with MCP Events | The `session.attention` event (below) |
| Grok Bot | A Grok Bot routine for sessions, set on the connection in **My assistants**, woken by OpenTag the way contact-message routines are |
| Claude Duet, Meta Muse, and any client without events or routines | A scheduled check of `sessions_list`. Claude Duet checks connected accounts every few hours on its own schedule; Muse runs a recurring task the owner sets up in chat (best-effort, per Meta); the owner can ask either to check more often |

The server instructions tell a connected assistant how to listen on its host,
as they already do for Grok and contact messages: subscribe if it supports
events, otherwise set up a routine or a schedule.

### Event: `session.attention` (OpenTag)

One new MCP event, needing `sessions:read`, no arguments. It fires once per
item ID, when OpenTag first inserts the item (a reopened item pushes the
phone again but is the same item), for each `session.attention` subscription
of the owner's assistant connections that can see that Mac. The same moment
wakes each Grok Bot session routine that can see it.

Payload: `item_id`, `mac_id`, `mac_label`, `kind`, `provider`,
`session_label`, `folder_label`, `created_at`, `actions`. No session text: the
assistant calls `sessions_get` (OpenAI's guidance for event payloads; it also
keeps the 24-hour detail rule in one place).

Delivery reuses `message_subscriptions` and `message_deliveries` (signing,
verification, retries, the 5-subscription cap per connection, shared across
events). That means widening, in the same task: the subscription event-name
check; the delivery row's target (an attention item instead of a message);
the claim function, which today builds contact-message JSON for every
webhook; the runner, which sends `row.message` under the message's ID; the
wake-receipt trigger, which must ignore item deliveries; and the subscribe
refusal text, which today speaks of contact messages. A first attempt runs
right after the worker's attention report, as `message_send` does today, so
a wake doesn't wait for the minutely cron. Grok session routines reuse the
`grok` delivery kind with the same item target.

### Reply origin and separate switches (OpenSwap, worker protocol)

A new optional capability, `"attention_origin"`, in the session attention
extension. A worker uses everything below only after a registration whose
`capabilities` the backend acknowledged with it, so a new Mac never sends a
field an older OpenTag refuses.

- **Report.** The `attention` report gains `assistant_replies_enabled`
  (boolean). With the feature acknowledged, an item's `actions` lists what the
  item takes when replies are allowed, whichever switch is on; the two
  switches say which source may send them. With both off, `actions` is empty
  as today. OpenTag shows actions to the app only with `replies_enabled`, and
  to assistants only with `assistant_replies_enabled`.
- **Either switch turns the machinery on.** Every place that today needs the
  Watch switch to set up a reply path (hook install, `waiter()` and
  `wake_waiter()`, releasing waiting hooks, Codex polling) needs either
  switch. Only applying a reply checks the switch for that reply's origin:
  `_gate`, and `_deliver_codex`'s `can_send`.
- **Replies.** Each entry of `attention_replies` gains `origin`: `{"kind":
  "app"}` or `{"kind": "assistant", "label": "<client_name>"}`, the label in
  the submission-origin grammar. OpenTag sends an assistant reply only to a
  registration that has the feature acknowledged.
- **Withdrawal.** A report with one switch off refuses undelivered replies of
  that origin only. A `capabilities` call without the feature (or no
  `capabilities` within a minute of registration) refuses undelivered
  assistant replies, so none blocks the owner's own reply for 10 minutes; a
  plain reconnect does not.
- **Close reason.** New: `answered_by_assistant`, for an item the Mac knows an
  assistant reply decided. `answered_from_watch` keeps meaning the app.
- **Naming the sender.** An assistant's reply never reaches a session as the
  owner's or as "from the phone or watch":
  - the Mac shows the label only in a safe form: letters, digits, spaces and
    `. - _ ( )`, at most 40 characters, anything else dropped; an empty
    result reads "an assistant". The label is the connection's self-chosen
    `client_name`, which OpenTag can't verify, so it must never be able to
    close a tag, add an attribute or forge a system reminder;
  - the channel puts `from` in `meta` after `reply` (the reply-attribute
    parser needs `source` and `reply` adjacent), and new channel instructions
    say `from` names an assistant acting for the owner;
  - a channel started before this build can't name the sender, so the worker
    knows each channel's build and refuses assistant messages to an older
    one (`refused`). Allow, deny and answers carry no text and are sent;
  - the wake hook's note reads "Reply from <label>, the owner's assistant:"
    for an assistant's message, and the worker still recognizes the woken
    turn by the note actually written and the text after it;
  - a hook deny reads "<label>, the owner's assistant, denied this." instead
    of `DENY_MESSAGE`;
  - Codex messages carry the same note.

OpenTag stores `assistant_replies_enabled` and whether the registration has
the feature. `attention_reply` refuses an assistant reply with `replies_off`
when the switch is off or the feature is missing, checked before the offered
actions so the answer names what the owner can fix.

**Rollout order in OpenTag.** The portal's worker-protocol validator
(`packages/core/src/worker-protocol.ts`: the report's keys and the close
reasons) accepts the new fields first. Only a later deploy's migration
acknowledges `attention_origin`. Otherwise a Mac that sends a new field to the
old validator gets a 400, and on a 400 it strips detail, then labels, then
every item, for every owner.

### Starting tasks without approval (OpenTag)

`jobs_start` takes exactly `jobs_request`'s arguments. It creates the
approval and, in the same transaction, approves and submits it as the
owner's Start would, recording on the approval which connection decided it
(a new column). Its answer is the request in state `submitted` with its
`job_id` and no `approval_url`. If submission is refused the whole request
rolls back and the tool returns that refusal. `jobs_request` is unchanged
whatever the connection's scopes. Both tools share the per-connection
idempotency namespace, so a key used with one is a conflict with the other.

It starts at once only on a Mac whose current registration acknowledged
`"origin"`, so the Mac sees `origin: assistant` and its `refusedOrigins`
setting holds. Within 30 seconds of a registration, before `capabilities`,
the answer is `offline_worker` as today. A Mac whose registration
acknowledged capabilities without `"origin"` gets the request as
`awaiting_approval` (the owner's Start still works, since `jobs:start` needs
`jobs:request`), with a `next_step` saying the Mac must update first.

Caps: 30 requests a day per connection, as today, and at most 5 of the
connection's started tasks queued or running at once (today's open cap counts
only requests awaiting a decision, which a started task never is).

### Copy for the owner to approve

- Mac, Settings › Remote, new toggle under "Replies from your phone and
  watch": **Replies from assistants**. Help: "Lets an assistant you connected
  to OpenTag, such as ChatGPT, Claude or Grok, allow or deny tool use, answer
  questions and send messages in sessions on this Mac. What an assistant can
  read is set when you connect it in OpenTag."
- Consent page, `sessions:read`: "See which sessions on your Macs need you,
  and read what they last said."
- Consent page, `sessions:reply`: "Answer sessions on your Macs for you:
  allow or deny tool use, answer questions and send messages. Each Mac must
  also turn on Replies from assistants."
- Consent page, `jobs:start`: "Start tasks on your Macs without asking you
  first."
- My assistants, on a Grok Bot connection: **Wake on sessions** (a routine
  key field, as for contact messages).
- App item detail: a reply from an assistant reads "Answered by <name>"; the
  close reason `answered_by_assistant` reads the same, falling back to
  "Answered by an assistant".
- Older app builds show an assistant's reply as if it were the owner's (they
  read every reply as their own) until updated. The owner is the only user
  today; accepted.

## Required outcomes

### Assistant replies

| State | `sessions_reply` answer | Mac outcome |
| --- | --- | --- |
| Grant lacks `sessions:reply` | `insufficient_scope` | none |
| Grant disconnected | `unauthorized` | none |
| Item on a Mac the connection can't see (another workspace, or removed) | `not_found` | none |
| Same key and body as an earlier reply of this connection | that reply (unchanged replay) | as that reply |
| Same key, different body, same connection | `idempotency_conflict` | none |
| Same key as the app's or another connection's reply | a new reply, never theirs | as that reply |
| Item closed | `item_closed` | none |
| Mac's assistant switch off, or the Mac lacks `attention_origin` | `replies_off` (before any action check) | none |
| Workspace killed or suspended | `workspace_disabled` (app replies too) | none |
| Workspace killed after the reply was accepted, before the Mac fetched it | `refused` | not applied |
| 30 replies in the past hour from this connection | `too_many_requests` | none |
| Watch switch off, assistant switch on, any session kind (channel, Desktop hook, Terminal hook, Codex) | accepted | applied; an app reply to the same Mac is refused |
| Watch switch on, assistant switch off | `replies_off` | app replies unchanged |
| Assistant switch turned off before the Mac fetched the reply | `pending`, then `refused` | not applied |
| Assistant switch turned off after the Mac fetched it | `refused` | the Mac's own gate refuses it |
| Notices switch off | no items, so `not_found` for a new item | none |
| Mac reconnects (same build) | pending assistant replies stay pending | delivered after `capabilities` |
| Mac comes back on a build without the feature | undelivered assistant replies `refused` at its `capabilities` call | none |
| Action not in the item's `actions` | `action_not_offered` | none |
| Item already has a pending, sent or applied reply (any source) | `reply_exists` | none |
| Assistant disconnected before the Mac fetched its reply | `refused` | not applied |
| Assistant disconnected after the Mac fetched it (about one heartbeat, 5 seconds) | `sent` or `applied` | applied; the same limit the app's sign-out has today |
| Assistant `message` to a session whose channel predates this build | `refused` | not delivered |
| Assistant `message` applied (new channel, Desktop or Terminal hook, Codex) | `applied` | the session sees "<label>, the owner's assistant", never "phone or watch" |
| Label with quotes, angle brackets or a tag | as above | the session sees the safe form; no tag, attribute or reminder is formed |
| Assistant `deny` | `sent` or `applied` | the denial names the assistant |
| Assistant reply decides a prompt | `sent` or `applied` | item closes `answered_by_assistant`; app shows "Answered by <name>" |
| App reply to a Mac with the feature | unchanged | `origin` `app`; labels unchanged |

### Reads and wakes

| State | Outcome |
| --- | --- |
| Grant lacks `sessions:read` | the session tools aren't listed; subscribing to `session.attention` is "Unknown event"; no Grok session routine can be set |
| Personal connection | can't be granted the session scopes; guidance says to connect a workspace connection |
| Grant has `sessions:read`, no `contacts:read` | can subscribe to `session.attention`; deliveries aren't canceled |
| New item on a visible Mac | one delivery per subscription and per Grok session routine, payload without session text, first attempt within seconds |
| Same item re-listed or reopened | no second delivery |
| Item on a Mac the connection can't see | no delivery, and `sessions_get` / `sessions_message_read` say `not_found` |
| Workspace killed, or connection's refresh token gone | no delivery (the shared liveness check) |
| A session item delivered | the contact-message wake receipt is untouched |
| Item older than 24 hours | `sessions_get` `detail` is `null` (unchanged rule) |
| `sessions_message_read`, page already fetched within 90 seconds | `ready` |
| `sessions_message_read`, Mac offline, page not cached | `offline_worker` |
| `sessions_message_read`, Mac's notices or details off | `unavailable` |
| Before Task 4 ships | every item's `actions` is empty for assistants and `replies_enabled` is `false` |

### Starting tasks

| State | Answer |
| --- | --- |
| `jobs_request`, any scopes | unchanged: `awaiting_approval` with `approval_url` |
| Grant lacks `jobs:start` | `jobs_start` not listed; a call is `insufficient_scope` |
| `jobs_start`, Mac acknowledged `origin`, folder offered | `submitted` with `job_id` |
| `jobs_start`, Mac registered within 30 seconds, no `capabilities` yet | `offline_worker` (as `jobs_request` today) |
| `jobs_start`, Mac acknowledged capabilities without `origin` | `awaiting_approval` with `approval_url`; `next_step` says the Mac must update first; the owner's Start works |
| `jobs_start`, folder not offered / Mac offline / expired | the same refusals as `jobs_request`, nothing created |
| `jobs_start`, submission refused after the checks (queue full) | that refusal; nothing left `approved` |
| `jobs_start`, 5 of the connection's tasks queued or running | `too_many_requests` |
| 30 requests today across both tools | `too_many_requests` |
| `jobs_start`, Mac refuses assistant origin | job `failed`, `origin_refused` on the Mac (unchanged) |
| Same `idempotency_key` and arguments, same tool | the same request and job |
| Same `idempotency_key` used with the other tool | `idempotency_conflict` |
| A started task runs | it produces no session items (Task 5 verifies; if hooks from user settings report one, the worker drops it) |

## Tasks

Four OpenTag tasks, in order, because each adds a migration that replaces some
of the same SQL functions (`mcp_assistant_call`, `mcp_oauth_scopes_valid`,
`attention_reply` and its helpers) and edits the same scope and consent code:
they never run as parallel lanes. One OpenSwap task runs beside them.

### Task 1 (OpenTag): read access (split rule: migration)

Migration: per-grant scoping of `attention_item_json` and the message read;
the assistant `list`, `item` and read branches of `mcp_assistant_call`; the
redefined `live_session_message_reads`; `sessions:read` in the scope sets,
`mcp_oauth_scopes_valid` and the workspace-only rule; `unauthorized` for a
disconnected assistant. Portal: the three read tools, per-scope consent
defaults and "needs" pairs, consent copy, server instructions on listening.
Docs: `docs/assistant-connectors.md` (the host support table; per-host
setup, listening and review cases for ChatGPT, Claude Duet, Meta Muse and
Grok Bot; the tool class table in the Muse intake format),
`docs/attention-api.md`, plugin manifest cases.

### Task 2 (OpenTag): waking assistants (split rule: migration)

Migration: the general liveness check; subscription event name, delivery
target, claim function and wake-receipt trigger widened for
`session.attention`; deliveries enqueued on first insert; Grok session
routines (per connection, not per contact pair). Portal: the event in
`events/list`, `eventTarget` per event, per-event subscribe refusals, the
runner's item payload, the first attempt after the attention report, the
**Wake on sessions** routine setting in My assistants.

### Task 3 (OpenSwap): reply origin and separate switches (split rule: lane)

Worker protocol `attention_origin` (only after acknowledgement);
`assistant_replies_enabled`; actions independent of which switch is on;
either switch turns the reply machinery on, the reply's own switch applies
it; per-origin withdrawal; the setting and toggle; the safe label; channel
`meta.from`, new instructions and the channel build the worker checks; the
wake note, deny text and Codex note; close reason `answered_by_assistant`;
reference server support; `docs/worker-protocol.md` and the CHANGELOG. Runs
beside Tasks 1 and 2; Task 4 consumes its protocol text.

### Task 4 (OpenTag): assistant replies (split rule: migration)

Ships in two deploys: first the portal validator accepting
`assistant_replies_enabled` and `answered_by_assistant`; then the migration
that acknowledges `attention_origin`. Migration: store the switch and the
feature; per-source `actions`; `attention_reply` scoped per grant, keys
unique per connection, the check order in the table, the kill check at
creation and at hand-out, the hourly reply budget; `origin` on replies handed
to featured Macs, assistant replies withheld from others; per-origin
withdrawal and the `capabilities`-time refusal; reply source in
`attention_reply_json`; `sessions:reply` in the scope sets. Portal:
`sessions_reply`, consent copy. Apple app: "Answered by <name>" for the reply
source and the close reason, and not adopting another source's reply as its
own.

### Task 5 (OpenTag): start without approval (split rule: migration)

`jobs:start` scope, its "needs `jobs:request`" pair, consent default and
copy; the `jobs_start` tool and its `mcp_assistant_call` operation, which
approves and submits in one transaction, only on a Mac that acknowledged
`origin`; the deciding connection on the approval; the running-task cap;
`docs/remote-workers.md` and the `jobs_start` row of the host docs. Check on a real Mac
that a task (run with `--setting-sources user`) produces no session items;
if it does, the worker drops items from its own task sessions (an OpenSwap
change, folded into Task 3 if that is still open).

### Task 6 (OpenTag and the public plugins repository): plugins (split rule: lane)

No migration. Runs after Task 1 (both edit `docs/assistant-connectors.md`
and the ChatGPT manifest's review cases, and Task 1's migration closes every
other OpenTag lane), so the skill covers the read tools from its first
version; each later task adds its tools to the skill, the review cases and
the tool class table (a PR in the plugins repository beside its OpenTag PR).
Two PRs. In `mar3co/opentag-plugins`: the skill; `chatgpt/` (moved from
OpenTag with its history of review cases, plus the skill); `opentag/` (Claude
and Muse Code markers, `.mcp.json`, README, license); the marketplace file;
CI that checks the skill copies match, runs `claude plugin validate`, checks
the Muse Code manifest's shape, and builds the ChatGPT ZIP. In OpenTag:
remove `integrations/opentag`, and point `docs/assistant-connectors.md` at
the plugins repository with the submission steps for OpenAI, Anthropic
(plugin bundle and connector) and the Muse Connector Platform.

## Review seats

Every task touches an authorization path: each gets the cold diff-only seat
and the silent-failure seat (both Opus), plus the API-surface lens on Tasks 1,
2, 4 and 5 (scopes and tool descriptions promise what SQL must enforce).
Task 2 adds the consumer-semantics lens if it adds logging that feeds alerts.

## Test plan

- pgTAP (OpenTag `supabase/tests`): every row of the tables above, including
  both switch orders, both disconnect timings, a two-workspace owner, the
  kill switch before and after acceptance, keys shared across connections,
  and a reconnect versus a downgrade.
- Portal unit tests: tool listing per scope, scope pairs on consent, argument
  validation, event subscribe/unsubscribe per scope, the item payload, the
  validator accepting the new fields.
- OpenSwap pytest: no new field before acknowledgement; hooks installed and
  waiters served with only the assistant switch on; per-origin gate in both
  switch orders on every session kind; the safe label against quotes,
  brackets and a closing reminder tag; refusal to an old channel; the wake
  note round trip; deny and Codex text; close reason; reference server.
- Plugins: install the Claude plugin in Claude Code and on claude.ai, and
  the Muse Code plugin in Muse Code, from the marketplace; check the skill
  loads and the endpoint signs in.
- Live, by the owner, once per host they use (ChatGPT, Claude Duet, Meta
  Muse, Grok Bot): connect with all three permissions, set up the host's
  wake path, check the host shows each tool's class as documented,
  trigger a permission prompt on a Mac with the assistant switch off
  (refused) then on (applied, named in the session), and start a task
  without approval.

## Deliberately outside this plan

- Interactive sessions started by an assistant: Mac tasks stay headless, so
  they never ask anything and the assistant follows them with `jobs_get`.
  Starting a session the assistant can then steer is separate work.
- An event when a started task finishes: the assistant checks `jobs_get`.
  The app's `attention_task_watches` is the model if one is wanted later.
- Waking a Claude Code session as an assistant (mar3co/opentag#417): a
  different bridge, for contact messages.
- "Always allow" for an assistant: the Watch has none either.
- Events for an item closing or a reply's state changing.
- A per-assistant, per-Mac allow list.
- Trust dialogs and MCP consent prompts, which Claude Code never relays.
