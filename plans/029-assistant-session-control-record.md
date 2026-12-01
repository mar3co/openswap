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

## Status

- 2026-12-01: rulings R1–R3 recorded.
- 2026-12-01: spec written and revised after its review; awaiting the owner's
  approval of the spec and its copy.
