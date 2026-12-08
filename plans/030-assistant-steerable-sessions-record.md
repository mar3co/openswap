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
prompts in the assistant's place. Read as covering both; to be confirmed with
the owner in the spec's approval.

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

## Status

- 2026-12-08: mar3co/opentag#524 filed; owner: "start building it".
- 2026-12-08: R1–R4 recorded. Research for the spec dispatched: OpenSwap worker, OpenTag
  SQL and app, Claude Code multi-turn and permission relay (three agents, Opus, owner's choice).
- 2026-12-08: R2's and R4's open points settled by the owner.
- 2026-12-08: research back (three Opus reports). R5–R7 recorded. Spec drafted:
  `plans/030-assistant-steerable-sessions.md`. Next: a cold spec review, then the owner's approval.
