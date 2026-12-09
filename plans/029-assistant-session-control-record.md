# 029: Assistant session control (ChatGPT dot) — record

Goal: let the owner's own assistant (first target: their ChatGPT dot, connected
to `https://opentag.me/mcp`) watch the Claude Code and Codex sessions on their
paired Macs, answer them, and start new ones. Spans OpenSwap (Mac switches,
reply origin) and OpenTag (MCP scopes, tools, events, task auto-start).

## Rulings

### R1 (2026-12-01): assistants may do everything the Watch can

Owner ruling. An assistant connection may list open session items, read their
detail and full messages, and send every reply the Watch can: `allow`, `deny`,
`answer`, `message`.

Supersedes plan 025 § Safety, "Owner only, first-party app only" ("A
dynamically registered assistant (plan 018) can never get them"). The rest of
that section still holds: replies go only to a registered channel, hooks only
report, and replies are off until switched on at the Mac.

Accepted risk, stated to the owner before the ruling: session text can carry
instructions planted by a page or repository the session read; the assistant
reads that text and acts on its own, so a session could steer the assistant
into approving its own tool call, with the owner's shell and credentials.

### R2 (2026-12-01): assistants may start Mac tasks without per-task approval

Owner ruling. An assistant connection may start a task in an offered folder
without the owner approving each request.

Supersedes the plan 018 / OpenTag `docs/remote-workers.md` rule "An assistant
can only ask": `jobs_request` always creating an approval the owner must
decide.

### R3 (2026-12-01): a separate Mac switch for assistant replies

Owner ruling. Assistant replies need their own per-Mac switch, set on the Mac
only, apart from the Watch replies switch. A Mac can take Watch replies while
refusing assistant replies.

### R4 (2026-12-01): every assistant host, not only ChatGPT

Owner ruling. The design must serve any assistant: ChatGPT dots, Claude Duet,
Grok Bot and other MCP clients. Tools and scopes were already host-neutral;
this adds per-host wake paths (MCP Events, a Grok Bot session routine, a
scheduled `sessions_list` check for hosts without events such as Claude
Duet) and per-host setup guidance and review cases.

### R5 (2026-12-01): named support for the top hosts

Owner ruling, after approving the spec: clear support for the top
assistants, including Meta Muse and Grok Bot. The spec gains a host support
table (connect path, wake path, when each host asks the owner) for ChatGPT,
Claude Duet, Meta Muse and Grok Bot, a tool class table in Muse's Read /
Write / Sensitive write terms, and per-host docs and live tests.

Consequence stated to the owner: Muse confirms every sensitive write, every
time, and OpenTag classifies honestly, so in Muse each reply and each task
start still needs the owner's tap in Muse. R1 and R2 remove OpenTag's own
approval, not a host's.

Amendment to the approved spec (same day): starting without approval is a
separate tool, `jobs_start`, instead of `jobs_request` changing behavior
under `jobs:start`. A tool's class must not depend on the connection's
scopes for directory reviews (Muse classifies per tool), and asking stays a
plain write. Outcomes for an approved start are unchanged.

### R6 (2026-12-01): Claude and Meta plugins

Owner ruling: publish a Claude plugin and a Meta plugin beside the existing
ChatGPT plugin. Spec gains "Plugins and listings" and Task 6. Findings that
shaped it: Anthropic's directory needs a public GitHub repository and also a
separate connector listing for the endpoint; Muse (the app) takes connectors,
not plugins, so "Meta plugin" is a Muse Connector Platform listing plus a
Muse Code plugin package; Muse Code has no public catalog yet; and a root
Agent Plugins manifest leaves the MCP server inactive in Muse Code, so the
ChatGPT package stays separate. `mar3co/opentag` is private, so the spec
proposes a public `mar3co/opentag-plugins` repository (owner's decision and
step).

### R7 (2026-12-01): one public plugins repository, ChatGPT included

Owner ruling: create the public repository and move the ChatGPT package into
it too. Created `mar3co/opentag-plugins` (public, empty) the same day. It
holds every package and is the skill's source of truth;
`integrations/opentag` leaves OpenTag in Task 6. Supersedes R6's "ChatGPT
package stays in OpenTag" detail.

### R8 (2026-12-01): the Muse Code plugin carries the skill only

The Task 6 implementer found, and the controller confirmed in Muse Code's
docs (manifest reference; "Settings servers versus plugin servers"), that a
plugin's MCP entry carries no credentials and `muse mcp login` refuses plugin
servers. A plugin entry for OpenTag would list tools that all fail with 401.
Ruled (controller, under the spec's own fallback, which already kept the plugin
for the skill): `.muse-plugin/plugin.json` declares no `mcpServers`; Muse Code
users add the endpoint to `settings.json` and run `muse mcp login opentag`.
Supersedes the spec's Muse Code row (`capabilities.mcpServers`).

### Implementer model (2026-12-01)

Owner: Opus for every implementer dispatch in this effort.

## Spec review (2026-12-01)

One cold Opus seat on the spec, given the spec and both repos. Every finding
was checked against the code before it was ruled on. All Important findings
were adopted into [029-assistant-session-control.md](029-assistant-session-control.md):

| Finding | Disposition |
| --- | --- |
| Remote tasks are headless (`--permission-prompts none`), so they never produce items | Adopted: claim removed; listed under outside-this-plan |
| Event pipeline gated on `contacts:read` | Adopted: per-event liveness and scope checks |
| `refusedOrigins` holds only on a Mac with `origin` acknowledged | Adopted: `jobs:start` starts only on such a Mac, else awaits approval |
| Open cap never counts started tasks | Adopted: 5 queued or running per connection |
| Consent page ticks every optional scope | Adopted: per-scope defaults |
| Task 4 shares migrated functions with Tasks 1 and 3 | Adopted: OpenTag tasks sequential |
| Attention reads and replies scope owner-wide, not by connection workspace | Adopted: per-grant scoping in the shared core |
| Every reply gate tied to the Watch switch | Adopted: protocol actions independent of switch, per-origin gates and withdrawal |
| `replies_off` vs `action_not_offered` order | Adopted: `replies_off` first |
| Delivered reply survives disconnect | Adopted as a stated limit (one heartbeat, same as the app's sign-out today) |
| Reply idempotency keys shared across grants | Adopted: per-grant namespace |
| Codex and deny text unlabeled | Adopted: name the assistant on every path |
| Reply JSON has no source | Adopted: source in `attention_reply_json` |
| Replies ignore the workspace kill switch | Adopted in Task 3; pre-existing for the app, tracked as mar3co/opentag#497 |
| New report field refused by older OpenTag | Adopted: only after capability acknowledgement |
| Event keyed to push fires twice on reopen | Adopted: keyed to first insert |
| `live_session_message_reads` admits first-party only | Adopted: routed through the core |
| `jobs:start` without `jobs:request` | Adopted: `jobs:start` includes asking |
| Mac toggle copy implied it gates text sharing | Adopted: copy rewritten |
| Minor: notices-off and re-registration rows; offline read row; `account_email`; meta attribute order | Adopted |
| Minor: a rolled-back submission counts against no cap, so retries are unbounded | No change: each retry is a refusal that queues nothing, and the 30-a-day cap counts every created request |

## Second spec review (2026-12-01, Fable, at the owner's request)

One cold Fable seat, given the spec and both repos. No Critical. Key claims
(I1, I2, I3, I9, I12) checked against the code before ruling. All
Important findings adopted into the spec; it was rewritten together with R4.

| Finding | Disposition |
| --- | --- |
| I1 Six more Mac gates tied to the Watch switch (hooks, waiters, Codex polling) | Adopted: either switch sets up, the reply's own switch applies |
| I2 Channels started before the update call an assistant message the owner's | Adopted: worker refuses assistant messages to older channels |
| I3 Wake hook note and token are fixed to "phone or watch" | Adopted: per-origin note, token over what is written |
| I4 Unsanitized label in trusted framing | Adopted: safe-character label on the Mac, "an assistant" fallback |
| I5 Migration acknowledges before the portal validator accepts new fields | Adopted: validator deploy first, acknowledgement second |
| I6 `jobs:start` alone breaks the approval fallback | Adopted: `jobs:start` needs `jobs:request` |
| I7 30 seconds after registration; refusal on every reconnect | Adopted: `offline_worker` as today; refuse at a `capabilities` call without the feature |
| I8 Older app builds adopt an assistant's reply as their own | Accepted for older builds (owner is the only user); new builds fixed in Task 4 |
| I9 Per-grant key prefix violates the key check | Adopted as an outcome: keys unique per connection |
| I10 Kill switch only at reply creation | Adopted: also at hand-out (folds mar3co/opentag#497) |
| I11 `sessions:reply` without `sessions:read` | Adopted: needs pair |
| I12 Personal connections can't hold Mac scopes | Adopted: session scopes workspace-only, guidance says so |
| I13 Event delivery pipeline is message-shaped throughout; 60-second first attempt | Adopted: listed in Task 2, first attempt after the report |
| I14 No bound on replies (message loop) | Adopted: 30 replies an hour per connection |
| Unsettled: tasks might report items via user-settings hooks | Task 5 checks on a real Mac; worker drops them if so |
| M1–M6, M8 | Adopted |
| M7 rolled-back requests escape the daily count | No change (as in the first review) |
| Reuse: existing row-taking functions instead of a parallel core; `contacts_grant_live` as the general liveness check | Adopted |

Task split changed: Task 1 (reads) and Task 2 (wakes) separated by the
migration rule, since together they exceed one review's reach; the OpenTag
tasks stay sequential.

## Execution ledger

### Dependency graph (2026-12-01, before the first dispatch)

Edges (A → B: B uses what A creates or changes):

- Task 1 → Task 2: liveness and scoping functions, `mcp_assistant_call`, scope sets, consent code, `mcp-server.ts`.
- Task 1 → Task 4: `attention_item_json` scoping, `mcp_assistant_call`, scope sets, consent code.
- Task 1 → Task 5: `mcp_assistant_call`, `mcp_oauth_scopes_valid`, consent code.
- Task 1 → Task 6: `docs/assistant-connectors.md`; the skill documents Task 1's tools.
- Task 2 → Task 4: per-connection `actions` in event payloads; delivery code.
- Task 3 → Task 4: the `attention_origin` protocol text and Mac behavior.
- Task 4 → Task 5: `mcp_assistant_call`, scope sets, consent code (sequential migrations).
- Task 6 ← Tasks 2, 4, 5: each adds its tools to the skill and docs.
- Task 1 → Task 6 also: `integrations/opentag/plugin.json` review cases, which Task 6 moves.

Lanes: OpenTag tasks run one at a time (each has a migration, and they share
`mcp_assistant_call`, the scope sets and consent code): 1 → 6 → 2 → 4 → 5.
OpenSwap Task 3 touches no OpenTag file and runs as a parallel lane from the
start, in the OpenSwap worktree. Task 4 waits for Task 3's protocol text to
be review-settled.

Environment: OpenTag lane uses its worktree and the local Supabase stack
(`pnpm db:start`, Docker); OpenSwap lane uses `uv run pytest` in its
worktree. Different repositories, so no shared database, ports or files.

### Dispatches

- 2026-12-01: Task 1 (OpenTag) and Task 3 (OpenSwap) dispatched to fresh
  Opus implementers.
- Task 1: implementer committed `8ad3554d` (OpenTag). Seats: cold, silent-failure,
  API-surface (all Opus). No Critical. Dispositions:
  - Audit skipped for session reads (cold, silent, API) — Important, adopted: F1, audit all three.
  - Killed/suspended workspace doesn't stop assistant reads (silent) — Important, adopted: F2, `workspace_disabled`.
  - Assistant reads can queue ahead of the phone's (cold) — Important, adopted: F3, app reads first.
  - Pending-read cap not serialized across Macs (silent) — Important by scale, no meaningful reach (bounded by Mac count, 90 s expiry, F3): tracked as mar3co/opentag#498.
  - Consent copy understates `sessions:read` (it also exposes permission previews) (API) — copy the owner approved; asked the owner.
  - "Needs" pairs not enforced in SQL (API) — Minor today (no pairs yet); Tasks 4/5 enforce in SQL with the first pair.
  - Minors folded into fix round 1: tool description wording (7-day, 90-second, "never misses"), annotation doc wording, `AGENT_POWERS`, vacuous consent test, `p_offer_actions` without default, plugin description.
  - `sessions_message_read` `readOnlyHint` with a side effect (API) — no change: it changes nothing in the session; the queue effect is F3.
  - `t` taken before the grant lock (silent) — Minor, no change: a waiting disconnect is refused afterwards.
  - Pre-dispatch ruling check skipped for fix round 1: no money or entitlement ruling; F2 extends the spec's own kill-switch rule to reads.
  - Fix round 1 resumed the same implementer (measured 338k of 400k).
- Copy ruling (owner, 2026-12-01): keep the approved `sessions:read` consent wording.
- Task 1 fix round 1: `92e5e37d` (F1–F3, M1–M8). Cold seat (Opus): no Critical; two
  small items plus leftovers went to the one cleanup dispatch (W1 session-specific
  `workspace_disabled` wording, W2 the read's audit row names its Mac, W3 test name,
  W4 no vacuous consent test, W5 docs audit sentence): `5b15fe07`. Gates on the final
  tree: pgTAP 53 files / 2836 assertions, core 1198, agent 1524, portal 704, scripts 22,
  lint, typecheck, DB types.
- Task 1 final cold seat on `5b15fe07`: no Critical or Important; three Minors (docs
  reason for contact tools, a test name that claims more than it checks, the read's
  visibility rule written twice). Under the hard budget they are tracked as
  mar3co/opentag#499, picked up by the next task that edits those files. Task 1 review
  settled; branch pushed, PR waits for the owner.
- Task 3: implementer committed `1e067c3f` (OpenSwap). Seats: cold and silent-failure
  (Opus). Dispositions:
  - Assistant message text can pose as the owner (both seats) — Critical, adopted: C1.
  - Docs and CHANGELOG claimed an assistant can't pose as the owner; Codex question
    answers got the note prefixed (cold) — Important, adopted: I1.
  - Channels without `names_sender` offered `message` that could only be refused — Important, adopted: I2.
  - The `openswap claude` tip with only assistants on said replies arrive as the owner's — Important, adopted: I3.
  - Minors folded in: M1 hint visibility, M2 unnamed-assistant wording, M3 waiting on
    an unacknowledged feature, M4 test asserts the kept reply is delivered later.
  - Downgrade after an assistant-decided close keeps `answered_by_assistant` — tracked as mar3co/openswap#255.
  - Pre-dispatch ruling check (Opus) on fix round 1: the first C1 ruling (a blocklist of
    note look-alikes) was incomplete (curly apostrophes, Cf characters, line breaks,
    look-alike letters). Amended before dispatch: every line of an assistant's message is
    quoted with `> ` under its note on the hook and Codex follow-up paths; the channel
    carries `meta.from`; a Codex question answer is the text alone; any assistant message
    that holds a `channel`, `system-reminder` or `task-notification` tag after
    normalization (NFKC, Cf removed, casefold) is refused. Accepted cost: a genuine
    assistant message containing such a tag is refused.
  - Process slip: `1e067c3f` was pushed (no PR, so no auto-reviewers ran) before its
    review settled. Implementer commits are not pushed until their round settles.
- Task 3 fix round 1: `8001817e` (resumed the same implementer). Full suite 8122 passed,
  13 skipped. `meta.from` checked in the installed Claude Code's code (kept and rendered
  after `reply`), not yet live. Seats: cold and silent-failure (Opus). Dispositions:
  - The wrapper check is still a blocklist; dashes, combining or filler characters,
    look-alike letters and brackets get past it, and the channel path was unquoted, so a
    fake channel tag with no `from` could read as the owner (silent: Critical; cold:
    Important) — rated Critical as C1's residual; reopened the loop for one last round.
  - The check refused ordinary code (`Arc<Channel>`, `List<Channel>`) because it
    casefolded (cold) — Important, adopted.
  - A typed answer to a Codex question carries no sender (both) — ruling kept (R1: every
    Watch action; an answer carries no sender, like a multiple-choice pick); CHANGELOG fixed.
  - Minors adopted: tip wording, test split, startup `_tell_origin`, 404 clears the flag,
    blank lines quoted as `>`.
- Task 3 fix round 2 (the branch's last fix dispatch). Pre-dispatch ruling check (Opus) read
  Claude Code 2.1.330 and found it rewrites hook output and channel content itself (escapes `<`
  before `system-reminder`, `<\` before about twenty tags, `</channel` neutralized), so a
  woken turn's key stopped matching and the item never closed `answered_from_watch` — already
  true for the owner's own messages. Amended: every woken turn is recognized however Claude
  Code rewrites it; refusal only for the exact lowercase `system-reminder`/`task-notification`
  tags or `<channel` with `source`, only on Claude Code paths; a bare `<channel>` (RSS, CLI
  placeholders) delivered; CHANGELOG also lists Codex allow and deny. Resumed the same
  implementer (measured 258k of 400k): `e0eb8c2f`. Every assistant message is quoted on
  every path but a Codex question answer; `reply_key` hashes letters, digits and non-ASCII
  only, after decoding character references. Full suite 8233 passed, 13 skipped.
- Final cold seat (Opus) on `e0eb8c2f`: one Important (NFKC merges `>`/`=` with U+0338, and
  a combining mark after the name, hide an exact tag from the refusal) and one Minor
  (invisible characters in test literals). Not Critical: the text arrives quoted under the
  assistant's name and Claude Code 2.1.330 escapes these tags itself. Under the hard budget
  both are tracked as mar3co/openswap#256. Task 3 review settled.
- Codex on PR #257 found a real gap our seats missed (our review failed here): a channel's
  `names_sender` hello, read after registration, did not wake the reporter, so with only the
  assistants' switch on an open item's `message` action stayed unpublished until the next
  periodic pass and an assistant's message was refused `action_not_offered`. Fixed in the
  branch (set `store.changed` when the hello first arrives), pinned by the hello test (fails
  without the fix). No review seat on this two-line signal fix: mutation-checked, full suite run.
- Owner approved merging both PRs (2026-12-01). mar3co/opentag#500 merged (migration applied
  to production through the Supabase integration).

## Status

- 2026-12-01: rulings R1–R3 recorded.
- 2026-12-01: spec written and revised after its first review.
- 2026-12-01: R4 recorded; spec revised after the Fable review.
- 2026-12-01: owner approved the spec and its copy as written, including the
  30-replies-an-hour budget, workspace-only session scopes, and older app
  builds showing an assistant's reply as the owner's until updated.
- 2026-12-01: R5 recorded and the spec amended (host support, `jobs_start`).
- 2026-12-01: R6 recorded and the spec amended (Claude and Meta plugins,
  Task 6); implementers on Opus.
- 2026-12-01: R7 recorded; `mar3co/opentag-plugins` created.
- 2026-12-01: Task 1 review settled and pushed; Task 3 fix round 1 committed.
- 2026-12-01: Task 1 PR mar3co/opentag#500 opened; Task 3 review settled, branch pushed and PR opened.
- 2026-12-01: mar3co/openswap#257 merged (Task 3). No release yet: the Mac only uses
  `attention_origin` once OpenTag acknowledges it (Task 4); the release is asked for then.
- 2026-12-01: Task 6 dispatched (fresh Opus implementer): plugins repository
  `claude/initial-plugins` 9970ca3c, OpenTag `claude/opentag-plugins` d75046cc. R8 recorded
  and sent to the same implementer as a second commit (measured 201k of 400k).
- Task 6 review: one cold Opus seat on both branches (silent-failure seat skipped: manifests,
  docs and CI, no error-handling code). No Critical. Importants adopted into fix round 1 (same
  implementer, 215k of 400k): the CI artifact was a ZIP inside a ZIP; the skill sent personal
  connections to reconnect for workspace-only permissions; "a scheduled check misses nothing" was
  false for a 50-message inbox with 30-day expiry. Minors folded in. Author email on the public
  repository: already public through mar3co/openswap commits, no change.
- Task 6 fix round 1: plugins bf4eb4d (rebased onto an empty first `main` commit 8770fd9),
  OpenTag f433d36e. Final cold seat: one Important (the skill says ChatGPT events don't run
  outside Work chats, but they also run in dots) and three Minors, tracked under the hard budget as
  mar3co/opentag-plugins#1; Task 2 rewrites that section and picks it up.
- PRs opened: mar3co/opentag-plugins#2 and mar3co/opentag#501 (docs only; merge after #2).
- Codex on mar3co/opentag-plugins#2 found a real gap both seats missed (our review failed here):
  OpenAI's first MCP review takes exactly five positive and three negative cases, and the ChatGPT
  manifest had six positive. Confirmed in OpenAI's field reference and submission-error page.
  Dropped the narrow `jobs_list` case, added a CI check on both counts (fails on the old tree), and
  fixed the connector guide's count in #501. Owner approved merging #2 then #501.
- 2026-12-02: mar3co/opentag-plugins#2 and mar3co/opentag#501 merged; Task 6 done.
- Task 2 dispatched to a fresh Opus implementer (OpenTag `claude/session-attention-wake`, plugins
  `claude/session-attention-wake`). Brief corrects the spec's "never misses one" to Task 1's wording
  and folds in mar3co/opentag-plugins#1. mar3co/opentag#499 waits for Task 4, which edits the same
  `mcp_assistant_call` branch.
- Task 2 implementer: OpenTag 1ad4d07b (one migration, `20261202090000_session_attention_wakes.sql`),
  plugins 464e817 (folds in mar3co/opentag-plugins#1). Renames `contacts_grant_live` to
  `mcp_grant_live` and redefines its callers; the controller checked mechanically that the seven
  copied functions match their earlier text apart from the name and that no function or view in
  the migrated database still names the old one. **Task 4 note:** anything copied from Task 1's
  migration must use `mcp_grant_live`. Implementer choices, accepted: notices off means no wake
  (the spec's "notices off, no items"); a pending wake is canceled once its item closes; event data
  is recomputed at each claim (Task 4's per-connection `actions` needs it); a Grok session wake
  sends only `{event, item_id}`, as contact routines do.
- Task 2 review (about 1,400 lines, two entry-point families): two cold Opus seats (SQL; app,
  docs and skill), silent-failure, API-surface, and consumer-semantics (the delivery warnings now
  also fire from the attention report). **Critical, found by three seats:** the unchanged
  `contact_message_deliveries` trigger has no event filter, so once a `session.attention`
  subscription exists, contact message text goes to it, even on a connection without
  `contacts:read`, and the sender sees "assistant notified". Confirmed against the migrated database.
  Not pushed, so it never shipped.
- Rulings on the other findings:
  - Fix round 1: the status line blamed the connection when a session closed; the runbook's deploy
    note was untrue for the portal-first order and for a rollback; "no session text" was untrue,
    since the labels come from the session or the Mac; an inherited `?problem=` key crashed the page
    (also on the contact Grok page); and seven test and structure Minors.
  - Filed under the reach rule as mar3co/opentag#502 (two seats): a concurrent subscription or
    routine delete can fail a Mac's report (FK) in a millisecond window. Contact sends have the same
    pattern.
  - Ledgered, no change: no alert consumes `[messages] deliveries`, a human finds it through the
    runbook. It has no kind field, and Mac count drives volume.
- Pre-dispatch check (Opus) on the fix notes amended them before dispatch. The receipt outcome
  wrongly let pushes set "assistant notified". The mismatch test could pass through older cancel
  paths, so its grant must pass every other check. The status-line causes were incomplete
  (4xx/`invalid`, `refused`, `claim_lapsed`, the Mac no longer visible). Two docs lines needed the
  same label fix, and the runbook's rollback case missed session wakes and rows that gave up.
- The Wake on sessions page also accepts non-Grok connections (API seat, and a Minor from the cold
  seat). Limiting it to Grok Bot was dropped. Checking the gate showed the portal's Grok Bot test
  (`connectorIdForHost`: grok.com, grok.x.ai, x.ai) probably never matches a real Grok Bot
  connection. Its makers' forum and docs give `www.cursor.com`, loopback and `cursor://` callbacks,
  and production has never seen a Grok grant. That hides every Grok routine entry point today.
  Filed as mar3co/opentag#503. This undercuts the premise of the Grok rows in the spec's host table
  (R5): the routines work, but Grok Bot users can't find them until #503 is settled.
- Task 2 fix round 1 sent to the same implementer (measured 367k of 400k).
- Task 2 fix round 1: OpenTag 1b9ab25a, plugins da42545. C1 fixed: the message trigger filters on
  `message.received`, and the claim cancels a webhook row paired with the other event. The
  controller diffed the redefined trigger against its original: the event filter is the only change.
  The implementer mutation-checked both halves.
- Fix-round review (about 300 lines, privacy path): cold and silent-failure Opus seats. No
  Critical. Every Important is status-line text the round itself added (`invalid` said "Grok
  refused"; `refused` blamed the owner's URL; the cause given for 5xx and `network`; "wasn't sent"
  for a canceled row). Under the convergence rule the loop stops: filed as mar3co/opentag#504, with
  the contact page's matching text and the two test-polish Minors. Runbook Minor ("pushes included"
  was too broad) fixed by the controller as 6e5d23fb (docs only, text the seat
  supplied). The cold seat also noted that `postGrokWake` posts to the Cursor host, which
  strengthens mar3co/opentag#503; that evidence went into its body.
- Task 2 review settled. Pushing both branches and opening the PRs. Merging the OpenTag PR needs
  the owner's go-ahead, since it applies a migration.
- Task 2 merged on the owner's "Merge both": mar3co/opentag#505 (3dcc233a) and
  mar3co/opentag-plugins#3 (a0559ac, closes plugins#1). Migration applied in production
  (`mcp_grant_live` present, `contacts_grant_live` gone). Production portal deploy for 3dcc233a
  succeeded. In the six hours around the deploy, every production delivery (4 pushes, 4 message
  webhooks) was delivered and none gave up. No session wake has run live yet. Task 2 done.
- 2026-12-03: Task 4 dispatched to a fresh Opus implementer. OpenTag `claude/assistant-reply-validator`
  (first deploy: the portal validator alone), then `claude/assistant-session-replies` cut from it
  (the migration, portal, Apple app, docs); plugins `claude/assistant-session-replies`. The brief
  folds in mar3co/opentag#499 and #497 (I10), enforces the first "needs" pair
  (`sessions:reply` needs `sessions:read`) in `mcp_oauth_scopes_valid`, and says to copy from
  the latest function definitions (`mcp_grant_live`). pgTAP runs on the lane database
  (`opentag_t1`), never the shared stack. Pre-dispatch ruling check skipped: the brief adds no
  ruling beyond the spec and the record.
- Task 4 implementer: OpenTag `claude/assistant-reply-validator` 2d8419b0 (validator alone);
  `claude/assistant-session-replies` b7e6bc24 (migration `20261203090000_assistant_session_replies.sql`),
  6f3f841d (portal, core, docs), 2a69cf04 (Apple app); plugins 4b323de. Folds in #497 and all three
  items of #499. Gates on the final tree: pgTAP 55 files / 3025 assertions (lane database), core 1201,
  agent 1524, portal 717, scripts 22, lint, typecheck, Apple `xcodebuild test` (296 unit tests and UI).
  Implementer deviations to rule on: an assistant's replay while the workspace is killed answers
  `workspace_disabled`; the app is offered actions only while its own switch is on (as the spec says,
  a change from before); a ChatGPT review case replaced rather than added (CI holds exactly 5); the
  consent page drops `sessions:reply` without `sessions:read` rather than disabling the box. Copy the
  implementer wrote that the spec didn't: server instructions allowing standing instructions, error
  wordings, app strings, skill steps. Suggestions: none.
- Task 4 review (about 1,770 lines, three entry-point families): cold seats per family (SQL; portal,
  docs and plugins; Apple app), silent-failure seats (SQL; portal and Apple), API-surface (SQL and
  portal). All Opus.
- Task 4 review dispositions (no Critical from any seat):
  - F1 (Apple cold, portal+Apple silent) Important, adopted: a 403 `workspace_disabled` reply falls
    to `.server(403)`, reads "may not have been sent" and is resent for the whole send window.
  - F2 (Apple cold) Important, adopted: "Answered by <name>" shown for an assistant reply that
    expired or was refused, while the item still waits. Copy goes to the owner.
  - F3 (portal+Apple silent) Important, adopted: in the `baselineUnknown` path a notification tap
    that loses to an assistant's reply is dropped with no "did not land" notice.
  - F4 (portal+Apple silent) Important, adopted for new builds: the `remoteID` path never refreshes
    `answeredBy`, so state saved by an old build keeps an assistant's reply as the owner's. Old builds
    themselves: already accepted as I8.
  - F5 (Apple cold, silent) Important by scale, unreachable today (server sends only `app` and
    `assistant`): folded as a one-line change, any other `source.kind` is foreign.
  - F6 (SQL silent) Important by scale, display only: the three refusal sweeps this migration defines
    turn an already-expired reply into `refused`. Folded: guard on `expires_at`. The older sweeps
    (`attention_grant_ended`, `attention_item_closed`) share the shape and stay as they are.
  - F7 (portal cold) Important, adopted: closed items still list `actions`, which the tool text calls
    "the replies this connection can send now". Actions only while the item is open.
  - F8 (SQL cold) Important, adopted: `attention_reply` now refuses the app in a killed workspace, but
    `attention_grant_may_reply` still offers the app actions there (list, item, Live Activity).
  - F9 (API, portal cold) Important, adopted: the consent page offers `sessions:reply` and then drops
    it silently when `sessions:read` isn't granted.
  - F10 (portal cold) Important, adopted: reply text with NUL or a lone surrogate errors in Postgres
    and reads `service_unavailable` ("try again"). Reuse `message_send`'s text check.
  - F11 (portal cold, API) Important (docs misstate behavior an assistant relies on), adopted: "one
    reply per item" is one live reply; "pending until the Mac fetches it" is until it acknowledges it.
  - F12 (API, SQL cold M5) Important by scale, no wrong delivery: a retry after the Mac is removed or
    the workspace killed answers `not_found`/`workspace_disabled`, not the stored reply. Docs-only:
    narrow the comment and the description.
  - Minors folded: SQL M1 (killed test that never reaches the new check), M2 (audit test that can't
    fail), Apple silent #3 (closed notice prefers an applied or sent assistant reply), portal minors
    (missing `replies_off` reasons, `replies_enabled` doc for assistants).
  - Minors, no change: SQL M3 (privilege test re-checks an older grant; still pins it), M4 (malformed
    read audited without its Mac; the MCP layer validates first), SQL silent M2 and M3 (no effect),
    a self-chosen assistant name (documented).
  - Apple cold #4 ("<name> answered first" when the tap came first after an expiry): inherited
    imprecision, narrow. To be filed as an issue.
  - API Minor 3 (scope pair as a table constraint): only service_role writes; no change.
  - Pre-dispatch ruling check skipped for fix round 1: no money or entitlement ruling; F7 and F8 make
    `actions` match what the reply core already refuses.
- Owner rulings on Task 4 copy (2026-12-03):
  - Standing instructions allowed: an assistant may answer when the owner asks about that item or
    a standing instruction the owner gave it covers the item.
  - An assistant's reply that expired, was refused or found the item closed reads "<name>'s reply:
    <outcome>"; "Answered by <name>" only while pending, sent or applied.
  - Consent page: "Answer sessions" isn't shown unless the client asked for "See which sessions", and is
    disabled while See is unticked, with "Needs the permission above".
  - Store text and the connect-assistant guide updated in Task 4 to say assistants can also answer.
  - The rest of the implementer's copy (error wordings, app strings, skill steps) rides with these;
    the owner sees it on the PR.
- Apple cold #4 filed as mar3co/opentag#506.
- Task 4 fix round 1 (F1–F12, Minors) sent to the same implementer (measured 130k of 400k), notes file
  `task4-fix-round-1.md` in the session scratchpad.
- Task 4 fix round 1: OpenTag 51231c13, bc808a21, 40872fe2, 994cd3a1 (SQL edits in the same
  unreleased migration); plugins 9ece5af. Gates on the final tree: pgTAP 55 files / 3043, core 1204,
  agent 1524, portal 717, scripts 22, lint, typecheck, Apple `xcodebuild test` (302 unit tests and UI),
  plugin validate --strict. Accepted: reusing `message_send`'s text check also turns CRLF into LF and
  refuses blank-only reply text. Filed: Live Activity still offers buttons in a switched-off workspace
  (`session_live_request` reads the columns directly) as mar3co/opentag#507; a flaky Apple UI test as
  mar3co/opentag#508. Consent page checked by the controller in a local render: Answer unticked by
  default, unticking See unticks and disables it with "Needs the permission above", hidden when See
  wasn't requested. Final cold seat (Opus) dispatched on the fix-round diff.
- Task 4 final cold seat (Opus) on the fix round: no Critical. Five Important findings, four in code the
  round added and one the older-trigger shape already ruled no-change; under the convergence rule the
  loop stops. Tracked: mar3co/opentag#506 (body extended: lost-state cases with an unknown baseline and
  for an expired assistant reply), #509 (older triggers relabel an expired reply), #510 (consent state
  across the personal/workspace switch), #511 (`answers` validation; text rules narrower than SQL),
  #512 (two doc sentences).
- Task 4 review settled. Branches pushed; PRs opened on the owner's "let me know when the PRs are
  open": mar3co/opentag#513 (validator, deploys first), mar3co/opentag#514 (replies, migration,
  based on #513; not linked as a native stack yet), mar3co/opentag-plugins#4 (merge after #514
  deploys). Merging needs the owner's go-ahead.
- Owner (2026-12-03): "merge #513", then "start merging all of them".
- Codex on #513 (P1): the old `worker_attention_report` rejects the two new fields, so deploying the
  validator alone wouldn't help upgraded Macs. Refuted with evidence, no change: OpenSwap sends
  `assistant_replies_enabled` and `answered_by_assistant` only after OpenTag acknowledges
  `attention_origin` (`attention.py` `report()`), which only #514's migration does. Replied and resolved.
- mar3co/opentag#513 squash-merged as bf17bb14 (branch deleted). #514 retargeted to main first, then
  rebased onto bf17bb14 with `--onto 2d8419b0`; the rebased tree is identical to the reviewed one, so no
  gate re-run. #514 waits for #513's production portal deploy before its migration applies.
- #513's production portal deploy (bf17bb14) succeeded before #514 merged. #514's CI re-ran green on
  the rebased branch; no review comments. mar3co/opentag#514 squash-merged as 3b020b28: migration
  `20261203090000` applied in production (`supabase migration list --linked`), production portal and
  agent deploys succeeded; #497 and #499 closed. mar3co/opentag-plugins#4 squash-merged as 7e0a017 after
  that deploy. Branches deleted locally and remotely; Task 4 worktrees and test simulator removed.
  Task 4 done. Next: the OpenSwap release that ships Task 3 (Macs then send `attention_origin`), the
  owner's live check per host, and Task 5.
- Owner (2026-12-03): "cut release". OpenSwap 0.4.5: mar3co/openswap#259 (version bump and the dated
  changelog; release-note and packaging tests 24 passed; CI green; Codex no findings) merged as
  a3e2c489, tagged `v0.4.5`. It ships Task 3 (replies from assistants) and the organization suggestions
  (#258). No review seat on the release diff: a three-line version and date change.
- Owner (2026-12-03): "upload build". OpenTag Apple app 1.0.2 (21) archived from main 3b020b28
  (includes Task 4's app changes) and uploaded to App Store Connect (TestFlight); versions set on
  the command line as for builds 16-20, `project.yml` unchanged.
- OpenSwap 0.4.5 built (arm64 and x86_64, signed), draft release published, Homebrew tap updated
  (mar3co/homebrew-openswap 59b5a474). The owner's Mac upgraded to 0.4.5 and its worker restarted
  (no task running); service online. Ready for the owner's live check per host.
- 2026-12-04: the owner turned on Replies from assistants on their Mac (Settings › Remote). They
  found the Sessions help text too long; a trimmed draft was proposed for the next release, not yet
  approved. Owner: "start Task 5".
- Task 5 real-Mac question (do started tasks produce session items?), answered from code on
  OpenSwap main a3e2c489: a task runs with `CLAUDE_CONFIG_DIR` set to the account's session profile
  (`<backup>/sessions/<slot>-<email>`), which `attention.config_homes` includes, so the session hooks
  are in its `settings.json` and run under `--setting-sources user`. But the task's Seatbelt profile
  denies every outbound Unix socket except mDNSResponder (`claude_exec.py` ~301), and the hook reaches
  the worker only over its AF_UNIX socket (`attention.py` ~676, ~739), so nothing gets through. No
  OpenSwap change. The owner's live check confirms it by starting one task and seeing no session item.
- Task 5 dispatched to a fresh Opus implementer (brief `task5-brief.md`). OpenTag
  `claude/assistant-jobs-start` from main 3b020b28; plugins `claude/assistant-jobs-start` from
  7e0a017. Folds in mar3co/opentag#510 (same consent code). #406 (live-tasks-off copy) left out: it
  needs its own trace of unclaimed jobs. Pre-dispatch ruling check skipped: the brief adds no ruling
  beyond the spec and the record.
- Owner (2026-12-04): "trim the settings text too". OpenSwap `claude/trim-sessions-help` 77c239da:
  the Sessions help shortened to the draft shown to the owner (assistant help, away note, one
  replies note per switch); "Codex is set up." no longer shown; the Codex replies tip only on a Mac
  with Codex. Full suite 8277 passed. No review seat: a 40-line copy diff whose one behavior change
  (when the two Codex rows show) is pinned by a new parametrized test. PR waits for the owner's OK.
- Task 5 implementer: OpenTag `claude/assistant-jobs-start` 886e2c7b (migration
  `20261204090000_assistant_jobs_start.sql`, pgTAP, DB types), 83cb536e (portal, core, docs, #510);
  plugins `claude/assistant-jobs-start` a6bb19a. Gates on the final tree: pgTAP 56 files / 3098
  (lane database), core 1206, agent 1524, portal 723, scripts 22, lint (the old `<img>` warning only),
  typecheck, plugins checks. Every row of the "Starting tasks" table pinned except the started task's
  session items (the controller's code check above; the live check confirms). Suggestions: none.
  Deviations, ruled:
  - A second column, `assistant_start`, marks a `jobs_start` request that fell back to waiting, so the
    cross-tool `idempotency_conflict` can be decided. Adopted: the spec's outcome needs it.
  - The 30-second-window check is repeated (three lines) in `mcp_assistant_call` rather than shared
    with `worker_dispatch_call`, which would mean replacing that ~200-line function in this
    migration. Adopted.
  - The running cap counts only tasks the connection started itself (queued through
    cancel_requested). Adopted: the spec says "the connection's started tasks".
  - The `jobs_start` server guidance goes only to connections holding `jobs:start`. Adopted.
  - Copy not in the spec: the server guidance lets an assistant start a task the owner asked for
    "directly or in a standing instruction they gave you", mirroring the Task 4 reply ruling. Asked
    the owner.
- Task 5 review: about 680 changed lines over two families, so per-family cold seats (SQL;
  portal, core, docs and plugins), a silent-failure seat and an API-surface lens, all Opus, diff only.
- Owner rulings (2026-12-04), recorded for Task 5:
  - **R7. Standing instructions cover task starts.** An assistant may start a task the owner asked
    for directly, or one a standing instruction they gave it covers (as the Task 4 reply ruling).
  - **R8. Disconnecting cancels waiting started tasks.** Disconnecting a connection cancels the
    tasks it started with `jobs_start` that no Mac has claimed yet; claimed or running ones finish;
    owner-approved tasks are untouched. Supersedes the Disconnect dialog's "Tasks it already started
    will keep running" for those tasks.
- Task 5 review dispositions (four seats, no Critical):
  - Cap counts jobs that can't run (queued past deadline, removed or unmaintained Mac) — SQL cold,
    portal cold, silent: Important, reachable (a Mac sleeps with started tasks queued). Adopted: F1.
  - Cap leaves out unconfirmed `interrupted` jobs that may still run — SQL cold, API: Important,
    reachable (a heartbeat gap). Adopted: F1.
  - `dispatch.approve` / `dispatch.jobs_submit` audit rows read as the owner's — API, portal cold,
    silent (Minor there): Important, adopted (the docs say tool calls audit as `assistant.*`): F2.
  - The owner can't tell a started task from one awaiting approval; `requests_get`/`jobs_list`
    return an `approval_url` to an "Approve this task" page — SQL cold, portal cold, API: Important,
    adopted: F3.
  - `service_unavailable` after a lost response says "try again shortly", inviting a duplicate start
    under a new key — silent: Important, adopted: F4.
  - A suspended workspace can still start tasks — silent: Important, adopted for consistency with
    `sessions_reply` (Task 4 F8): F5.
  - Disconnect doesn't cancel queued started tasks — silent (note): asked the owner, R8: F6.
  - Minors folded: `jobs:request` label, two weak pgTAP assertions, runbook deploy order, plugins
    release notes, `requests_get` and conflict wording, a docs sentence, the held `next_step` text
    (M1–M9).
- Fix round 1 notes: `task5-fix-round-1.md`. Pre-dispatch ruling check (Opus) running: the round
  changes status decisions (F4, F5) and adds a cancellation (F6).
- Pre-dispatch ruling check (Opus) on Task 5 fix round 1. Amended before dispatch:
  - R8 keys on `decided_by_grant_id`, never `assistant_start`, so a held request the owner approved is
    untouched. The dialog line shows only for `jobs:start` connections and says owner-approved tasks
    still run.
  - F1 table: queued counts while within `expires_at` on any Mac not removed; active states count on a
    Mac seen in 15 s, else as interrupted; `expires_at` applies only to queued. Ruled: a Mac that slept
    mid-run can outlive claimed + runtime limit, so the cap can undercount by the sleep; accepted as a
    flood bound.
  - F2 covers all three step rows (two `dispatch.*` plus protocol `submit`) and only connection
    decisions; maintenance rows unchanged.
  - F3 survives the grant purge (which nulls `decided_by_grant_id`).
  - F4 "may have started" only for an unknown result; SQL refusals keep their own text; `queue_full`
    gets its own (it fell through to "temporarily unavailable").
  - F5 only on a new request; a replay returns the existing request, as the kill switch does.
  - F6 required for `revoked`, `revoked_by_client`, `refresh_replayed` and `code_replayed`; a disconnect
    racing a Mac's poll ends canceled-and-never-handed-over or claimed-and-running, never both; one
    audit row per canceled job.
  - M9 names no version: `origin` shipped in OpenSwap 0.2.0. (Correction: the owner was told 0.4.5.)
- Implementer resumed for fix round 1 (last context 323,506 tokens, under 400k).
- Task 5 fix round 1: OpenTag b5518b74 (migration edited in place, pgTAP, types), 4579e88e (portal,
  core, docs); plugins 6a1a28c. Gates on the final tree: pgTAP 56 files / 3153, core 1207, agent 1524,
  portal 727, scripts 22, lint, typecheck, plugin checks. New tests fail on the old tree. Deviations,
  ruled:
  - `decided_by_grant_id` has no foreign key, so a grant purge doesn't null it; "started by a
    connection" reads it directly, name from `assistant_name`, and a purge test pins that. Adopted:
    the ruling-check premise was wrong; the outcome holds.
  - jobs_start overrides `service_unavailable` as a whole, so a SQL-returned one would also say "may
    have started"; no jobs_start path returns it and the same-key retry is safe. Adopted.
  - `queue_full` already had its own jobs_start wording and test. Adopted.
  - F6 race: `mcp_oauth_end_grant` locks the affected Macs in id order before canceling, the lock a
    poll claims under. Not testable in pgTAP (one session); the cold seat checks lock order.
  - The cancel applies to every way a grant ends, `expired` and `member_left` included (all go
    through `mcp_oauth_end_grant`). Adopted.
- This fix round is Task 5's one fix dispatch; one cold seat (Opus) on it. Per the convergence rule,
  any non-Critical finding becomes a tracked issue, not another round.
- Cold seat on fix round 1 (Opus), no Critical. Findings:
  - Important: `end_grant` locks Macs by id, while every other multi-Mac path uses `created_at, id`.
    A disconnect racing a listing deadlocks, and on `refresh_replayed` the theft-detection end can
    roll back.
  - Important: `end_grant` takes the Mac locks after the revoke trigger locks reply rows; a heartbeat
    takes them in the reverse order.
  - Important: marking the protocol `submit` audit row scans `remote_worker_audit`, which has no
    `job_id` index and holds 90 days of heartbeats, while holding the Mac, grant and advisory locks.
    Verified: only the owner and retention indexes exist.
  - Three Minors: "queued or running" wording, a test that can't isolate its reason, and two tests
    that only copy literals.
- The convergence rule says to file these and ship. The controller told the owner, with the
  trade-off (an unreleased migration: about 20 lines now, a second migration later). Owner
  (2026-12-04): "One small fix, then PR". Fix round 2 (`task5-fix-round-2.md`) sent to the same
  implementer (last context 230,681 tokens). Pre-dispatch ruling check skipped: no ruling, only lock
  order, a query plan and wording. One cold seat follows; after that, findings are filed as issues.
- Task 5 fix round 2: OpenTag ed123713 (G1 lock order grant → Macs in `created_at,id` → reply rows,
  checked against `worker_owner_call` list, `tasks_list`, `attention_pending_replies`,
  `mcp_assistant_call`, `worker_dispatch_call`, account deletion; G2 audit update narrowed by owner and
  `created_at=now()`, EXPLAIN shows an index scan on `remote_worker_audit_retention` at 300k rows;
  N2), e79e5013 (N1, N3). Gates: pgTAP 56 / 3153, core 1207, agent 1524, portal 726 (one literal test
  dropped), scripts 22, lint, typecheck, plugins unchanged. One cold seat (Opus) on it; after it,
  findings are filed as issues.
- Cold seat on fix round 2 (Opus): no findings. Two notes outside the diff, below the reach bar, filed
  as mar3co/opentag#515: batched grant ends (member removal, the purge's expiry loop) lock Macs per
  grant, not globally; token refresh and end_grant lock token and grant in opposite orders
  (pre-existing). Task 5 review settled. OpenTag and plugins branches pushed. PRs wait for the
  owner's OK.
- Owner: "open both". Opened mar3co/opentag#516 (Task 5) and mar3co/opentag-plugins#5 (merge after
  #516 deploys). Owner (2026-12-04): "Merge them if codex finds no issues" — standing for these two PRs,
  conditional on Codex reporting no findings (and CI green); the plugins PR merges after #516's
  production deploy.
- Codex on #516 (P2): batched grant ends lock Macs per grant, the same race as #515. The merge
  condition wasn't met, so nothing merged. Owner (2026-12-05): "Fix it in this PR first". Fix round 3
  (`task5-fix-round-3.md`, covering all of #515: batched ends and refresh against end_grant) sent to
  the same implementer (last context 252,969 tokens). Pre-dispatch check skipped: lock order only, no
  ruling. One cold seat follows, then a push, then a Codex re-review; merge only if Codex is clean.
- Task 5 fix round 3: OpenTag 4f8eeb89 ("Fixes #515"). A helper, `mcp_oauth_lock_started_macs`,
  locks every ending grant's Macs in one `created_at,id` order before any grant ends. It is applied
  in `mcp_oauth_member_removed`, `mcp_oauth_workspace_deleting` and `mcp_oauth_purge` expiry. Refresh
  and authenticate now lock the grant before tokens. `mcp_oauth_authenticate` is beyond the notes'
  list: adopted, because grant-first refresh would otherwise deadlock against it. Gates: pgTAP 56 /
  3159, core 1207, agent 1524, portal 726, scripts 22, lint, typecheck. It touches auth paths, so it
  gets a cold seat and a silent-failure seat (Opus).
- Seats on fix round 3. Silent-failure seat: clean; one older lock inversion (code replay against
  purge) filed as mar3co/opentag#517. Cold seat: no accidental changes, and #515's cycles are gone.
  Its findings:
  - Important: the batch enders' grant `for update` blocks foreign-key KEY SHARE, so member removal
    can deadlock with the phone's `task_watch`. Millisecond window; introduced on this branch.
  - Minor: the test comment claims it pins lock order.
  - Minor: no explicit service_role grant on the helper.
  Under the convergence rule these were in code the previous round added, so they'd be filed. But all
  three are one-line changes in the same unreleased migration, inside the #515 fix the owner approved,
  so the controller made them directly: `for no key update` in member removal and purge (as
  end_grant), the explicit grant plus a privilege assertion, and the comment reworded. pgTAP 56 / 3160.
  No other gate is affected (SQL only, no signature change). No further seat; Codex re-reviews the
  push. OpenTag 4f8eeb89 and 079ab614 pushed.
- Codex re-review on 079ab614: no findings (👍); CI green. Codex's thread replied to and resolved.
  Per the owner's conditional merge, mar3co/opentag#516 squash-merged as ec89cea9 (closes #510 and
  #515). Waiting for the production deploy before merging mar3co/opentag-plugins#5.
- #516's production deploy (ec89cea9) succeeded; migration `20261204090000` applied in production
  (`supabase migration list --linked`). Codex had no findings on mar3co/opentag-plugins#5 (👍) and its
  CI was green; squash-merged as 4bbb641 per the owner's conditional merge. #510 and #515 closed.
  Branches deleted locally and remotely; Task 5 worktrees removed. Task 5 done. Open: #517 (older
  code-replay inversion); the owner's live check (reconnect Dot with Start tasks ticked, start one
  task, confirm no session notice); store listing resubmission.
- 2026-12-08: #517 closed. Production check (read-only): no OAuth grant holds `sessions:read`,
  `sessions:reply` or `jobs:start`, and no assistant request since the Task 5 deploy, so the owner's
  live check per host has not run yet. The spec's deferred item "interactive sessions started by an
  assistant" filed as mar3co/opentag#524; owner (2026-12-08): "start building it", as its own effort.
