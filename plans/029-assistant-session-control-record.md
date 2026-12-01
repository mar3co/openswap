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

## Status

- 2026-12-01: rulings R1–R3 recorded. Design outline proposed; spec and plan
  not yet written.
