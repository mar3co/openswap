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

Open, for the spec's approval: whether answering these prompts also needs
`sessions:reply` and the Mac's **Replies from assistants** switch, as every
other assistant reply does (plan 029 R3), with prompts denied when either is
missing.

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

Open, for the spec's approval: what the owner can do from the app besides
watching (stop the session; answer a prompt in the assistant's place).

## Status

- 2026-12-08: mar3co/opentag#524 filed; owner: "start building it".
- 2026-12-08: R1–R4 recorded. Next: the spec.
