# OpenSwap worker protocol v1

This MIT protocol describes a single-owner research pilot. A compatible server
needs only this specification. The worker makes outbound requests; the Mac has
no inbound network listener. Provider authentication stays local. A Mac runs
provider jobs only on Apple silicon, after its owner passes `openswap worker
live-check` on each account jobs may use and opts in, separately for Codex and
Claude Code; Plan 017's live-evidence exit gates are still open.

## Transport, identity, and limits

Use HTTPS with certificate verification against the operating system trust
store. HTTP is allowed only for literal loopback IPs or `localhost`. Redirects
are forbidden. The service URL is an origin, without credentials, path, query,
or fragment; scheme and host are canonicalized to lowercase. All operations below are `POST /v1/<operation>`, with UTF-8 JSON
objects, `Content-Type: application/json` and an exact `Content-Length`;
`Transfer-Encoding: chunked` is rejected. Every field listed is required
unless described as optional. Reject unknown fields, duplicate JSON keys,
non-finite numbers, unsupported versions, and oversized bodies. Responses are
JSON objects, status 200 on success, with `Cache-Control: no-store`. Maximum
encoded request/response size is 1,500,000 bytes; event pages contain at most
200 events. Requests have bounded timeouts (reference client: 5 seconds for each connect,
send or read).
The reference client sends heartbeats from a thread of their own, on a fixed
cadence, so probes, event pages and artifact uploads (each bounded, but not a
whole pass) can never delay liveness past the 15-second deadline; that thread
also renews the lease of an admitted claim that is still waiting for its
launch fence.

Except `pair`, every request uses `Authorization: Bearer <device_key>`. Keys
are random 256-bit-or-stronger opaque secrets, stored hashed by the server and
in the Mac's login Keychain under service `openswap`. Keys expire 30 days after
enrollment. To renew, the operator issues a renewal code for the existing
worker ID; pairing with it (after a local unpair) rotates that worker's key and
expiry in place and keeps its ID, so its jobs, events and artifacts stay
reachable, and the old key stops working. A revoked worker cannot be renewed.
A backend implementing the optional key rotation extension (below) lets a
worker renew its own live key without any of this. Never log keys, codes, prompts, or request bodies.
The backend derives owner identity from authentication. The reference server
has one owner: its operator. A key is scoped to its enrolled worker and that
worker's jobs, events and artifacts; it cannot select another worker. A more
capable implementation must preserve owner-only access and may use separate
scoped requester credentials. Workspace membership alone conveys no access.

The operator issues a random one-use code, valid for 10 minutes. The owner
approves pairing on the Mac by invoking `openswap worker pair <url> <code>`;
no network caller can approve it. The server atomically consumes the code and
returns a key. Unknown, consumed and expired codes all return `invalid_code`.
Enrollment does not enable local execution or select an account/workspace.

## Wire operations

| Operation | Request fields | Success response |
| --- | --- | --- |
| `pair` | `code` (string, at most 200 characters); optional `code_verifier` (see [Connect to OpenTag](#connect-to-opentag-optional)) | `worker_id`, `device_key`, `expires_at` |
| `register` | none (`{}`) | `worker_id`, `worker_epoch` (positive integer), `heartbeat_seconds` (5), `lease_seconds` (20) |
| `heartbeat` | `worker_epoch`; optional `attention_acks` (see [Replies](#replies)) | `last_seen_at`, `cancel_job_ids` (array of IDs); `attention_replies` for a worker that advertised `"attention"`; `chat_wakes` for one that advertised `"chat_wakes"` |
| `submit` | submission object below | `job_id`, `state` |
| `poll` | `worker_epoch` | `claim` (claim object below, or null) |
| `renew` | `worker_epoch`, `job_id`, `epoch` | `lease_until`, `state`, `cancel_requested` (boolean) |
| `job` | `job_id` | `job_id`, `state`, `epoch`, `event_cursor`, `expires_at`, `cancel_requested` (boolean) |
| `cancel` | `job_id` | `job_id`, `state` |
| `events` | `job_id`, `after_cursor` (integer >= 0); optional `worker_epoch`, `epoch`, `events` | `events` (array), `next_cursor` |
| `upload` | `worker_epoch`, `job_id`, `epoch`, `artifact` (below) | `name`, `size`, `sha256` |
| `artifacts` | `job_id`; optional `name` | `artifacts` (metadata array), or `artifact` (content object when name supplied) |
| `reconcile` | `worker_epoch`, `job_id`, `epoch`, `state`, `execution_stopped` (boolean), `unlaunched` (boolean) | `job_id`, `state` |

IDs are opaque strings of 1–200 characters; no string field may contain a
control character (below U+0020) other than the newline, carriage return and
tab permitted in `task`. Epochs and cursors are JSON integers (never
booleans), bounded at 2^53-1. Timestamps are strict RFC 3339 date-times,
`YYYY-MM-DDThh:mm:ss[.fraction](Z|±hh:mm)`, with `T`/`Z` accepted in either
case and at most six fractional digits; a space separator, basic format, week
dates, hour `24`, leap seconds (`:60`), longer fractions and offsets with
seconds are refused. The server returns UTC with the `Z` designator. Server
time determines deadlines.

Submission is a closed object containing exactly:

```json
{
  "idempotency_key": "unique-request-id",
  "worker_id": "paired-worker-id",
  "provider": "codex",
  "task": "Research the described problem and write a cited result.",
  "capability_profile": "research",
  "workspace_id": "research",
  "expires_at": "2026-10-01T00:00:00Z",
  "runtime_limit_s": 600
}
```

Task is 1–32,000 characters and may span lines; idempotency key/workspace ID
are 1–200; profile is at most 80. v1 accepts only `codex`/`research`. Runtime
is a finite JSON number greater than zero and at most 14,400 seconds. Expiry
must be in the future and no more than 24 hours away at first admission. A
submission names **no account, model, path, environment, executable or
argv**. The Mac resolves the opaque workspace ID and pins the locally approved
account. A backend implementing the optional account choice extension (below)
may add an `account_ref` the worker itself advertised, and one implementing the
optional submission origin extension an `origin` for a worker that advertised
it; nothing else changes. `worker_id` must be the authenticated key's own worker; any other
value returns `forbidden`. Reusing an idempotency key with the identical
normalized payload returns the same job even if the worker later goes
offline; changing its payload returns `idempotency_conflict`. Normalization
renders `runtime_limit_s` as an integer when it is integral (`600` and
`600.0` are the same payload) and as a float otherwise, and `expires_at` as
UTC with `Z`; every other field compares verbatim. A new submission to a
worker without a heartbeat in the last 15 seconds is refused with
`offline_worker`.

A claim contains `job_id`, `epoch` (monotonically increasing fencing generation),
`lease_until`, and `submission` (the original closed object). The worker first
registers; registration increments its durable worker epoch and interrupts any
prior claimed/active job, without requeueing it, and does not by itself mark
the worker live: it clears the previous incarnation's liveness, so only a
heartbeat carrying the new epoch makes the worker live again. Every worker mutation carries
that epoch. Poll atomically grants one job and a 20-second lease, and repeated
polls replay the same unexpired claim. At most one nonterminal claim per worker
is permitted. Renew before expiry; an expired lease cannot be revived: `renew`
after `lease_until`, or on a terminal job, returns `lease_lost`, and `poll`
returns `lease_lost` while the worker's active claim has an expired lease
rather than granting another job. Only `heartbeat` counts as liveness; `poll`
from a worker without a heartbeat in the last 15 seconds returns
`offline_worker`. All uploads carry the original job epoch; old worker/job
epochs return `stale_epoch`. A later registration of the same worker still
reports `events`, `upload` and `reconcile` for a job an earlier registration
claimed, with its own worker epoch and the job's epoch. `renew` of such a job
answers `lease_lost` for a task; for a [hosted
session](#optional-hosted-sessions-v1-extension) it answers `stale_epoch` until
the worker reconciled the job, and after that either (OpenTag keeps
`stale_epoch`, the reference service `lease_lost`). A worker whose `heartbeat` or `poll` returns
`stale_epoch` has been superseded by a newer registration; it must report
`offline` and register again before any further mutation. Leases govern
admission, **not termination of a running job**.

`renew` and `job` responses carry `cancel_requested` as a JSON boolean and
`state` as one of the canonical states below. A worker treats any other value
(for example the string `"false"`) as a malformed response: it neither cancels
nor launches local work on it, and retries as it would after a transport
failure.

## State, loss of connectivity, and cancellation

Canonical states are `queued`, `claimed`, `starting`, `running`,
`waiting_for_approval`, `cancel_requested`, `succeeded`, `failed`, `cancelled`,
`interrupted`, `expired`. Connectivity is separate: `disabled`, `online`,
`offline`, `revoked`, `expired` (the enrollment's 30-day key lifetime ended,
locally or as reported by the service; re-pair to continue), with a remote
last-seen timestamp. `waiting_for_approval` is reserved; v1 provides no
approval/resume operation and fails closed.

Queued expiry becomes `expired`; queued cancel becomes `cancelled`. Claim
moves `queued` to `claimed`. Uploaded events are the worker's replayable
journal and may record any state, but a service applies a `state_changed`
event to the job only for `starting`/`running`/`cancel_requested`; a terminal
state in an event is stored, never applied. Final outcomes change job state
only through `reconcile` with stopped or unlaunched proof. Cancel
of claimed/starting/running sets `cancel_requested`, propagated by heartbeat
and renew/job reads. The separate `cancel_requested` flag persists even when
heartbeat loss changes the state to `interrupted`; reconnect must enforce it.
A worker-uploaded `state_changed` event to `cancel_requested` sets the same
flag. `heartbeat` lists only jobs whose flag still needs enforcement (claimed,
starting, running, cancel_requested or unconfirmed interrupted), never
finished ones or confirmed interruptions, and returns at most 100 IDs: jobs
that are still live first, then the newest unconfirmed interruptions.
Repeated cancellation is idempotent. A terminal outcome
is not overwritten by a late cancel; an `interrupted` job confirmed with
proof counts as terminal here too. A cancel request is never stop proof.

After three missed five-second heartbeats the service reports the worker
`offline` and active jobs `interrupted`. It evaluates this deadline on every
request; no stale status is served. Queued jobs retain their own deadlines.
The worker continues any already running local job within its runtime limit,
journals events locally, and stops claiming new work on lease loss. It never
releases a local account lease merely because a remote claim expires.

On reconnect, authenticate again, heartbeat, read every outstanding job, relay
cancel requests, and renew before admitting work. Recheck expiry, cancellation,
authorization, locally pinned account readiness and local policy immediately
before launching. A previously launched or interrupted job is never relaunched.
Reconcile the journal's true outcome even when the server already marked it
interrupted: a terminal `state` with `execution_stopped: true` establishes a
confirmed stopped result, while `unlaunched: true` establishes pre-launch
failure/cancellation/expiry. `reconcile` accepts only a terminal `state`;
`succeeded` always requires stopped proof, so `succeeded` with
`unlaunched: true` (or without `execution_stopped: true`) returns
`invalid_state`, as does any other terminal state carrying neither proof, except
`interrupted` with both proof flags false. That exception explicitly reports an
uncertain provisional outcome (including the cursor-conflict path below), releases
the service-side admission slot without requeueing or proving local termination,
and remains eligible for later reconciliation with the true stopped outcome. Reconciliation and event/result uploads
are allowed after lease loss for the same worker/job epoch, but never after
revocation or device expiry. Confirmed terminal reconciliation is idempotent;
conflicting terminal outcomes return `invalid_state`. This includes
`interrupted` confirmed with `execution_stopped: true` or `unlaunched: true`:
it is terminal like the other confirmed outcomes, a later different terminal
`state` returns `invalid_state`, and `heartbeat` no longer lists the job in
`cancel_job_ids`.

Revoking a device denies **all** subsequent data access, submissions and claims
immediately, interrupts its service-side active jobs, and causes the Mac to
show `revoked`. It does not kill an already running provider: it finishes or
hits its runtime limit unless the owner cancels locally. Unpair removes the
local key and URL; server revocation is a separate operator action.
`openswap uninstall --zap` deletes the key the same way and tells the owner the
server still lists the Mac. Removing it from the Mac would need an optional
request, not in this version: an authenticated `unenroll` (`{}` body) that
revokes the calling worker exactly as an operator revocation does, is
idempotent for a worker already revoked, and is refused for a worker with an
admitted claim that is still running (`invalid_state`), so an uninstall cannot
strand a job. Like key rotation, the worker would advertise it as the
`"unenroll"` feature of `capabilities` and use it only after a registration
whose `capabilities` the backend acknowledged with that feature. The worker has
stopped by the time an uninstall runs, so it would keep that acknowledgment
with its enrollment and call `unenroll` best-effort, with the usual 5-second
timeout, before deleting the key.

## Events and explicit artifacts

Each uploaded event has exactly `job_id`, `cursor` (positive, contiguous per
job), `timestamp`, `kind`, `state` (or null), `diagnostic_code` (or null),
`execution_stopped` (boolean). Kinds: `state_changed`, `provider_started`,
`provider_finished`, `stop_requested`, `diagnostic`. Stopped proof is only
allowed on `provider_finished`. Diagnostics: `live_adapter_disabled`,
`provider_unavailable`, `job_expired`, `cancel_requested`, `execution_uncertain`,
`lease_conflict`, `worker_restarted`, `invalid_transition`, `worker_disabled`,
`runtime_limit_reached`, `provider_auth_unavailable`, `provider_rate_limited`,
`artifact_rejected` (a `diagnostic` event: one explicit artifact was refused by
the size, hash, limit, conflict or export-safety checks and was skipped; the
job outcome stands), `remote_sync_conflict` (local only: the service refused
this job's event history with `cursor_conflict`, so the worker stopped
syncing it; see below), `workspace_refused` (local only: the job's workspace
breaks the folder rules at launch; it is uploaded as `provider_unavailable`,
because the service's diagnostic list is closed), `origin_refused` (local
only, uploaded as `provider_unavailable` likewise: this Mac refuses the job's
[submission origin](#optional-submission-origin-v1-extension)).
No free-form provider payloads, local paths or account/session identifiers are
accepted. Upload with `events`, `worker_epoch`, `epoch` together; read by
omitting all three. Upload at most 200 events; identical cursor replay is
idempotent, differing replay or gaps return `cursor_conflict`. Responses return
up to 200 events strictly after `after_cursor`; `next_cursor` is the last
returned cursor (or the supplied cursor). Persist acknowledgements locally;
a lost response may replay already stored events. `cursor_conflict` is
permanent for that job: no replay can repair a diverged history, and the
service keeps re-offering an unreconciled active job on every `poll`. The
worker therefore reports the outcome as uncertain (`reconcile` with
`interrupted`, `execution_stopped: false`, `unlaunched: false`), records a
local `remote_sync_conflict` diagnostic and ends the claim, so later claims
are not blocked by an endless "offline" retry. Only an unreachable service
defers that to the next tick. Local execution and the local journal are
unaffected; the job's later local events and results are not uploaded.

Artifact contains exactly `name`, `size`, `sha256` (lowercase hex digest),
`content_base64` (RFC 4648 padded base64). Name is a basename of 1–100 ASCII
letters/digits/underscore/dot/hyphen, beginning with a letter or digit. Maximum
size is 1 MiB each, at most eight artifacts per job. Validate decoded size and
SHA-256 before atomic storage. Same name/content replay is idempotent; a
changed artifact returns `artifact_conflict`. Upload only for successful jobs:
`upload` for a job whose state is not `succeeded` returns `invalid_state`, and
decoded content above 1 MiB returns `artifact_too_large` before any hash check.
The worker exports an explicit list (pilot default: `result.md`) from that
job's approved output directory. Never glob, traverse symlinks, upload source
checkouts, logs, auth/session files, or recursively archive directories. An
artifact refused by these checks (`artifact_too_large`, `artifact_limit`,
`artifact_conflict`, `hash_mismatch`, or a local export-safety failure) is
skipped and reported with an `artifact_rejected` diagnostic event; the job's
reconciled outcome is unaffected and the claim completes without it. Only
transport, lease and authorization failures defer the upload for retry.
Operator and owner must ensure selected results contain no provider secrets.
The service supplies metadata lists and bounded authenticated downloads.

## Connect to OpenTag (optional)

Plan 022 adds a way to pair without copying a code: the owner starts Connect on
the Mac (`openswap worker connect`, or Settings → Remote → **Connect to
OpenTag…** in the menu bar), approves the Mac in the browser, and the browser
hands a pair code back to the Mac on a loopback address. The flow borrows the
shape of RFC 8252 (an authorization code with PKCE, returned to a loopback
redirect) but is not OAuth: the code is an ordinary pair code, redeemed through
`pair`. A backend without it keeps working with the pasted command, which
also stays the way to pair over SSH and with the reference server.

**Discovery.** The Mac reads `GET <origin>/.well-known/openswap-worker`, with
the same timeout, proxy, redirect and URL rules as every other request. The
document is a closed object:

```json
{"protocol": "v1", "connect_endpoint": "https://<origin>/workers/connect"}
```

`protocol` is exactly `"v1"`. `connect_endpoint` is an absolute URL on the
same origin as the service URL, with a path and no query or fragment; one on
another origin is refused (`connect_endpoint_refused`). A 404, a redirect, an
unknown field or any other malformed document means the backend has no Connect
page (`connect_unsupported`), and the Mac points the owner to
`openswap worker pair <url> <code>`.

**The connect page.** The Mac opens `connect_endpoint` in the owner's browser
with these query parameters:

| Parameter | Value |
| --- | --- |
| `redirect_uri` | `http://127.0.0.1:<port>/openswap/callback`, the Mac's one-shot listener (the OS picks the port) |
| `state` | 16 random bytes, base64url (22 characters), echoed back unchanged |
| `code_challenge` | `BASE64URL(SHA256(code_verifier))` without padding (RFC 7636 S256) |
| `code_challenge_method` | `S256` |
| `label` | the Mac's Computer Name (`scutil --get ComputerName`), at most 64 printable characters; self-asserted |
| `worker_id` | only for a reconnect: the worker this Mac is already enrolled as |

The `code_verifier` is 32 random bytes, base64url (43 characters). It never
leaves the Mac except in the `pair` request, and it is never logged or written
to disk. On approval the page redirects to
`<redirect_uri>?code=<pair code>&state=<state>`. When the owner cancels it
redirects to `<redirect_uri>?error=access_denied&state=<state>`. The page never
redirects anywhere but the loopback address, and it refuses a `redirect_uri`
whose host is not `127.0.0.1` or `[::1]`, whose path is not
`/openswap/callback` or whose port is outside 1024–65535.

**The listener.** It binds `127.0.0.1` only and accepts only
`GET /openswap/callback`; any other path or method gets an error page and the
listener keeps waiting. A request whose `state` is missing or wrong gets an
error page and the listener keeps waiting, so another web page cannot hand the
Mac a code from its own account. The first request with the right `state`
closes the listener. Its browser tab gets a result page only after the code has
been redeemed, so it never says "paired" when the Mac is not. The wait ends
after 10 minutes (a pair code's lifetime) or when the owner cancels on the Mac.

**`pair` with a verifier.** The request may carry an optional
`code_verifier` (43–128 characters):

```json
{"code": "pair_…", "code_verifier": "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"}
```

- A code issued by the connect page stores the challenge. Redeeming it needs a
  verifier whose S256 matches; a missing or wrong verifier returns
  `invalid_code` and consumes nothing. A code without a challenge (the pasted
  flow) refuses a verifier.
- Only when the request carried a verifier may the response add
  `workspace_label` and `owner_label` (each 1–200 characters with no control
  characters, or null), so the Mac can say where it was paired; it saves them
  in `settings.json` (`controlServiceWorkspaceLabel`, `controlServiceOwnerLabel`,
  display only, replaced by a reconnect that returns either, cleared by `unpair`). Without a
  verifier the response keeps the exact closed shape, and a worker refuses
  either field as `invalid_request`.
- A renewal code issued for a reconnect (`worker_id` set) keeps the worker ID.
  Redeemed with a verifier, the new key stays pending on the server until it is
  first used, so the old key keeps working if the Mac fails to save the new
  one.

**On the Mac.** Connect takes `<backup root>/.worker-connect.lock` without
waiting before discovery and holds it until redemption ends or the flow is
canceled; a second Connect (the app and a terminal, or two terminals) is
refused at once with `connect_in_progress`, before it opens a listener or a
page. This lock is separate from the pairing lock, so a waiting Connect never
blocks `unpair` or key rotation; redemption takes the pairing lock briefly. A
process that crashes releases the lock with its file descriptor.

- On an unpaired Mac Connect pairs as a new worker, like
  `openswap worker pair`, then runs the [guided setup](#guided-setup-after-pairing).
  The default server is OpenTag (`https://opentag.me`); `openswap worker
  connect <url>` or the menu's **Use another server…** names another.
- On a paired Mac whose key has expired, or ends within 7 days, Connect
  reconnects: it sends `worker_id`, and in one transaction under the pairing
  lock replaces the key for the configured URL (without the
  `unpair_before_pairing` refusal). A returned `worker_id` that differs is
  refused (`worker_mismatch`), and any failure keeps the old key.
- On a healthy paired Mac Connect says the Mac is already paired and stops.
- After a deliberate `unpair`, Connect pairs as a new worker: an unpaired Mac
  keeps no worker ID.

`openswap worker connect --no-browser` prints the address instead of opening
it; it still has to be opened in a browser on the same Mac, because the
redirect goes to that Mac's loopback address. Over SSH `connect` refuses and
points to `openswap worker pair <url> <code>`.

## Optional per-job account choice (v1 extension)

By default a submission names no account and the Mac uses the account its owner
pinned locally. An owner may also approve a short local **allowlist** of
eligible accounts so a backend can offer a per-job choice among them. The Mac
stays the authority: it advertises only allowlisted accounts, validates every
choice again before launch, and never falls back to another account. In this
release only Codex roster accounts are eligible.

The extension is additive. A worker that never sends `accounts` sees no
change, and a backend that does not implement it rejects the operation like any
unknown operation (404 `unsupported_version`).

| Operation | Request fields | Success response |
| --- | --- | --- |
| `accounts` | `worker_epoch`, `accounts` (array below) | `account_count` |

`accounts` holds 0–20 entries, each a closed object with exactly `account_ref`
(opaque ID, 1–200 characters), `label` (1–100 characters, no Unicode control
characters: U+0000–U+001F or U+007F–U+009F) and `default` (JSON boolean).
References are unique within the
request and at most one entry is the default. The request atomically replaces
the worker's whole advertised set; an empty array withdraws it. It carries the
current worker epoch like any other mutation and returns `stale_epoch` from a
superseded registration. The worker sends it after each new registration and
whenever its allowlist, labels or default change. A new registration and a
revocation clear the worker's advertised set on the backend. A job carrying
`account_ref` is offered by `poll` only after the current registration has sent
`accounts` (an empty set counts); until then it stays queued and later jobs
without the field may be claimed first. A worker that receives 404
`unsupported_version` (or 404 `not_found`, which reference servers predating
this extension return for an unknown operation) records that the backend
offers no account choice and keeps working without it; no other response
disables the feature.

`account_ref` is a random value the Mac generates once per allowlist entry and
stores locally. It is never derived from a provider account ID, email or token,
so a backend cannot correlate it across workers or owners. `label` is chosen by
the owner (by default the OpenSwap alias or "Codex account N"); an email is
sent only if the owner explicitly makes it the label. No credential, token,
account ID or usage data is advertised.

A backend that implements the extension accepts one more optional submission
field, `account_ref`. It must equal an `account_ref` the target worker
currently advertises; otherwise submission returns 400 `invalid_request`.
When present, it is part of the normalized idempotency payload and appears in
the claim's `submission` exactly as submitted. A backend never sends
`account_ref` to a worker that has not advertised accounts, so a worker without
the extension never receives the field.

On a claim, a worker resolves `account_ref` against its **current** local
allowlist under its launch lock. An absent field selects the local default. A
reference that is no longer allowlisted (the owner removed it after the backend
recorded the choice) or an absent field with no default pinned fails the job
before launch: the worker reconciles it `failed` with `unlaunched=true` and
never substitutes another account. The resolved local account is recorded on
the job when it starts and never changes for that run.

### Whether assistants may choose

A backend may keep a per-Mac switch for whether the owner's connected
assistants can name the account of a job they ask for (off by default in
OpenTag). A paired Mac reads and sets it for itself with one more optional
operation, so the menu bar app can show the same switch:

| Operation | Request fields | Success response |
| --- | --- | --- |
| `assistant_accounts` | none to read, or `enabled` (JSON boolean) to set | `enabled` (JSON boolean) |

It carries no `worker_epoch`: it is the owner's setting, not the worker
process's, and works while the worker is off. The backend keeps the only copy.
A 404 (`unsupported_version` or `not_found`) means the backend has no such
switch, and the app then shows none; the reference server is one of those. The
switch never widens what the Mac allows: a job still names only an advertised
account, and the Mac checks it again before launch.

## Optional readiness report (v1 extension)

Without this extension a backend cannot know which research folders a Mac
approved or whether it runs jobs for real, so owners type workspace IDs into
the backend by hand. With it, the Mac reports both. The report is
informational: it never authorizes anything, and the Mac still checks every
claim's `workspace_id` against its own registry, under its launch lock, before
launch.

The extension is additive. A worker that never sends `readiness` sees no
change, and a backend that does not implement it rejects the operation like any
unknown operation (404 `unsupported_version`).

| Operation | Request fields | Success response |
| --- | --- | --- |
| `readiness` | `worker_epoch`, `folders` (array below), `execution` (string below) | `folder_count` |

`folders` holds 0–20 entries, each a closed object with exactly `id` and
`label`. `id` is the workspace ID a submission's `workspace_id` names for that
folder: 1–200 characters, ASCII letters, digits, `_`, `.` and `-` only (the
reference client's IDs are narrower: 1–64 lowercase letters, digits, `_` and
`-`). IDs are unique within the request. The reference client leaves out a
workspace whose jobs it would refuse at launch (`workspace_refused`, see
[Choosing the folders sessions work in](#choosing-the-folders-sessions-work-in)), and one
it cannot check; the report changes, and is sent again, once that is fixed.
`label` is 1–100 characters with no
Unicode control characters (U+0000–U+001F or U+007F–U+009F); the owner chooses
it, and by default it is the folder's own name. No path, read-only source,
account, credential or usage data is reported.

`execution` is `"disabled"` or `"live"`. `"disabled"` means the Mac refuses
every job before launch (`live_adapter_disabled`), whatever else is
configured; it is the default. `"live"` means the owner passed the live check
and opted in for the pinned account's provider (Codex when nothing is pinned;
see [Running jobs live](#running-jobs-live-codex)), and the Mac runs approved
jobs with its local provider. The value describes how the Mac is built and configured, not a
moment's availability: a paused worker, a missing account or a signed-out
provider is not reported here.

The request atomically replaces the worker's whole report; an empty `folders`
array reports that no folder is approved. It carries the current worker epoch
like any other mutation and returns `stale_epoch` from a superseded
registration. The worker sends it after each new registration and whenever an
approved folder, a label or the execution mode changes (detected locally by
fingerprint, never by polling). A new registration and a revocation clear the
report on the backend, which then shows it as not reported (distinct from an
empty list) until the worker sends it again. A worker that receives 404
`unsupported_version` (or 404 `not_found`, from reference servers predating
this extension) stops sending it until its next registration; other failures
are retried on the next pass and never hold back heartbeats or claims.

A backend may offer the reported folder IDs wherever it offered owner-entered
workspace IDs, and fall back to those entries for a worker that has not
reported. It must not treat a report as approval of a job or as proof that a
folder still exists: a job naming an ID the Mac no longer approves fails before
launch (`provider_unavailable`, `unlaunched=true`), exactly as without the
extension.

## Optional submission origin (v1 extension)

Without this extension a worker cannot tell a Slack request from one an
assistant (ChatGPT, Claude) made through the owner's connector. With it, a
submission may say where it came from, and the Mac shows that and may refuse
some kinds locally. The origin is descriptive: it never authorizes anything,
and the Mac still checks the folder, account and mode of every claim before
launch.

The extension is additive. A worker that never sends `capabilities` sees no
change, and a backend that does not implement it rejects the operation like any
unknown operation (404 `unsupported_version`).

| Operation | Request fields | Success response |
| --- | --- | --- |
| `capabilities` | `worker_epoch`, `features` (array below) | `features` (array) |

`features` holds 0–20 unique strings, each 1–64 characters of lowercase ASCII
letters, digits, `_` and `-`. A backend ignores a feature it does not know;
v1 defines `"origin"`, `"key_rotation"` (see
[Optional key rotation](#optional-key-rotation-v1-extension)), `"attention"`
(see [Optional session attention](#optional-session-attention-v1-extension)),
`"attention_origin"` (see [Reply origin](#reply-origin)),
`"slack_replies"` (see [Replies from Slack](#replies-from-slack)),
`"hosted_sessions"` (see
[Optional hosted sessions](#optional-hosted-sessions-v1-extension)),
`"reset_events"` (see
[Optional reset events](#optional-reset-events-v1-extension)) and
`"chat_wakes"` (see
[Optional chat wakes](#optional-chat-wakes-v1-extension)). The response's
`features` is the subset of the request the backend accepts. The request
atomically replaces the worker's whole advertised set. It carries the current
worker epoch like any other mutation and returns `stale_epoch` from a
superseded registration. The worker sends it after each new registration, and
again whenever the set it offers changes while the registration lasts (only
`"hosted_sessions"`, which follows the Mac's session check, and
`"reset_events"` and `"chat_wakes"`, which follow the owner's switches, can). A new
registration and a revocation clear the set on the backend. A worker that
receives 404 `unsupported_version` (or 404 `not_found`, which reference servers
predating this extension return for an unknown operation) records that the
backend has no capabilities support and stops sending it until its next
registration; other failures are retried on the next pass and never hold back
heartbeats or claims. A response that is not a closed object with a valid
`features` array, or that names a feature the worker did not send, is
malformed and the request is sent again on the next pass.

A backend that implements the extension accepts one more optional submission
field, `origin`, a closed object with exactly:

- `kind`: one of `slack`, `assistant`, `portal` or `test`;
- `label`: 1–100 characters with no Unicode control characters (U+0000–U+001F
  or U+007F–U+009F), the client's display name (for example `ChatGPT`).

```json
"origin": {"kind": "assistant", "label": "ChatGPT"}
```

When present, `origin` is part of the normalized idempotency payload (the
object compares verbatim) and appears in the claim's `submission` exactly as
submitted. A backend accepts `origin` on a new `submit` only for a worker whose
current registration advertised `"origin"` and had it accepted; otherwise it
returns 400 `invalid_request`. An identical replay of an admitted submission
still returns its job. A backend never puts `origin` in a claim for a worker
that has not advertised it: `poll` offers a queued job carrying `origin` only
while the worker's current registration advertises it, so after a new
registration such a job stays queued until `capabilities` is sent again, and
later jobs without the field may be claimed first. A claim already granted is
replayed unchanged.

The worker records durably (in its remote journal, scoped to the enrollment's
worker ID) the registration whose `capabilities` the backend acknowledged and
the features it accepted. A claim whose submission carries `origin` before the
current registration advertised it and had it accepted is a malformed claim,
handled like one carrying an unadvertised `account_ref`. A well-formed origin
is recorded on the local job when it is admitted, and shown in `worker status`
and the menu bar.

**Local refusal (this Mac only).** The setting `worker.refusedOrigins` lists
the kinds this Mac refuses: any of `slack`, `assistant`, `portal`, `test`, and
`unspecified` (a remote job without `origin`). The default is empty: nothing is
refused. It is checked under the launch lock, immediately before launch, with
the folder and account rechecks. A refused job fails before launch: it never
starts anything and takes no account lease, the worker reconciles it `failed`
with `unlaunched=true`, uploads the diagnostic `provider_unavailable` (the
service's diagnostic list is closed) and records `origin_refused` locally. An
unreadable or invalid setting refuses every kind. Jobs the Mac starts itself
(the live check) have no origin and are never refused. No wire operation, IPC
request or remote message can change the list; see
[Where tasks come from](#where-tasks-come-from).

## Optional key rotation (v1 extension)

Without this extension a device key dies 30 days after enrollment, and the
owner renews it by hand (a renewal code, `unpair`, then `pair`). With it, a
worker that still holds a live key swaps it for a new one with a new 30-day
expiry and keeps its worker ID. A Mac that stays online never expires.

The extension is additive. A worker advertises it as the `"key_rotation"`
feature of `capabilities` (see
[Optional submission origin](#optional-submission-origin-v1-extension)) and
uses the operation only after a registration whose `capabilities` the backend
acknowledged with that feature. A backend that does not implement it ignores
the feature, and rejects the operation like any unknown operation (404
`unsupported_version`).

| Operation | Request fields | Success response |
| --- | --- | --- |
| `rotate_key` | `worker_epoch` | `worker_id`, `device_key`, `expires_at` |

The name is chosen so it is never confused with `renew`, which renews a job
lease. The response is a closed object: the authenticated worker's own ID, a
new key (random, 256 bits or stronger, at most 200 characters) and that key's
expiry, 30 days after the rotation. The worker refuses any other shape, and a
`worker_id` that is not its own, as a malformed response.

**Who may rotate.** The request is authenticated with the current key, and
only while that key is live: `revoked` and `device_expired` are refused
exactly as for any other operation, so a revoked or expired worker can never
rotate. It carries the current worker epoch like any other mutation and
returns `stale_epoch` from a superseded registration. A backend refuses it
with 400 `invalid_request` when the current registration did not advertise
`"key_rotation"`.

**The pending key.** The backend stores the new key's hash as the worker's
one *pending* key, with its own expiry, and the old key stays the current
one. The first request of any operation that authenticates with the pending
key promotes it: it becomes current (its expiry becomes the worker's key
expiry) and the old key is dropped. So a lost response is harmless: the old
key keeps working, and a second `rotate_key` sent with it replaces the pending
key, whose predecessor can then never authenticate or promote. A worker has at
most one pending key. A pending key promotes even when the registration that
asked for it has since been superseded, and even after the current key has
expired.

**The previous key.** A worker's threads share one key, so a request sent
with the old key can still be in flight when another thread's request
promotes the new one. After a promotion the old key is therefore still
accepted, as the *previous* key, until `previous_key_until`: the earlier of
the promotion time plus **2 minutes** and the old key's own expiry. When the
old key has already expired at promotion, no previous key is kept. Without the
grace the straggler would get `unauthorized`, which a worker treats as a
revocation.

**What rotation never does.** `rotate_key` and promotion never register,
never change `worker_epoch` and never touch claims, leases, jobs, events or
artifacts. A job running during a rotation finishes and uploads normally.

**Rate.** Replacing a pending key is always allowed, because that is how a
retry after a lost response works. Within one hour after a promotion, a new
`rotate_key` is refused with 409 `rotation_too_soon`; that code is sent only to
workers that advertised `"key_rotation"`. Rotating early only moves the expiry
later, so the limit stops churn, not abuse.

**Other key changes.** A pasted renewal code (`pair` with a renewal code)
replaces every key: it sets the new current key and clears the pending and
previous keys in the same transaction, so an old pending key can never promote
over the newly issued one. Revocation also clears both.

**The worker.** The reference client rotates when 7 days or fewer of its key
are left (judged on the service's clock), after a registration where the
backend accepted `"key_rotation"`. It asks at most once per synchronization
pass, last in the pass, and waits an hour after any failure (a lost response,
a refusal such as `rotation_too_soon`, or a failure to save the key). A 404
`unsupported_version` (or 404 `not_found`, from reference servers predating
this extension) records that the backend cannot rotate, and the worker stops
asking until its next registration. Rotation never holds back heartbeats,
claims or launches. A new key is saved before it is used: the worker writes it
to the login Keychain item, under the pairing lock and only if the item still
holds the key it started with (an `unpair` or a re-pair that landed meanwhile
wins, and nothing is written), then switches every later request to it. If
the save fails, it keeps the old key, which still works because the new one is
only pending. The registration, the worker ID and the saved status are kept;
see [Local enrollment and status](#local-enrollment-and-status).

## Optional session attention (v1 extension)

Without this extension a session on the Mac that stops to ask the owner
something just waits until the owner looks. With it, the Mac reports every
Claude Code session that waits for a permission, asks a question or has gone
idle, and every finished Codex turn, so the backend can tell the owner
elsewhere. The report authorizes nothing by itself. The owner can answer some
items from elsewhere ([Replies](#replies)); the Mac decides which, and only
while the owner allows replies on the Mac.

The extension is additive. A worker advertises it as the `"attention"` feature
of `capabilities` (see
[Optional submission origin](#optional-submission-origin-v1-extension)) whenever
its build supports it, whatever the owner's switches say, and sends the
operation only after a registration whose `capabilities` the backend
acknowledged with that feature. A backend that does not implement it ignores
the feature, and rejects the operation like any unknown operation (404
`unsupported_version`).

| Operation | Request fields | Success response |
| --- | --- | --- |
| `attention` | `worker_epoch`, `notices_enabled` (boolean), `replies_enabled` (boolean), `items` (array below), `closed` (array below) | `item_count` |

The request atomically replaces the worker's whole set of open items, like
`readiness`, and `item_count` is the number of `items` received. It carries
the current worker epoch like any other mutation and returns `stale_epoch` from
a superseded registration. A backend refuses it with 400 `invalid_request` when
the current registration did not advertise `"attention"`. A new registration
keeps the report: the worker sends the whole set again, and an item it still
lists is the same item, not a new one (a backend that alerts the owner does so
once per item ID). A revocation clears it.

`notices_enabled` and `replies_enabled` are the owner's switches on the Mac
(set only there, never from the backend). With notices off the worker sends
`items: []` and `replies_enabled: false`. With replies off every item's
`actions` is empty (with [Reply origin](#reply-origin): with both reply
switches off; with [Replies from Slack](#replies-from-slack), an item of a
session started there keeps them while that switch is on). These are promises of the reference worker; a backend
need not refuse a request that breaks them.

`items` holds 0–50 entries, the newest open items, each a closed object with
exactly these fields, and optionally `session_id` and `detail`:

- `id`: 1–64 characters of ASCII letters, digits, `_` and `-`; unique within
  the request. Every occurrence of a session needing the owner gets a new
  random ID, never reused.
- `kind`: `permission` (a tool waits for approval), `question` (a session asks
  a multiple-choice question), `idle` (a session finished its turn and waits)
  or `finished` (a Codex turn ended).
- `provider`: `claude` or `codex`.
- `session_label`: 1–100 characters with no Unicode control characters: while
  the owner sends details, the conversation's name (the one the owner gave it,
  else the one Claude Code or Codex wrote for it, credentials masked);
  otherwise, or while it has none, where it runs and a short tag (for example
  `Terminal · 3f2a`), the tag always the first four characters of `session_id`.
- `session_id` (optional; the reference worker always sends it): 1–64
  characters of ASCII letters, digits, `_` and `-`; an opaque per-Mac
  identifier of the session (an HMAC of the Claude session ID or Codex thread
  ID under the same per-Mac key as `folder_id`), never the ID itself. Items of
  one session share it, so a backend can group or collapse their alerts.
- `folder_id`: 1–64 characters of ASCII letters, digits, `_` and `-`; an opaque
  per-Mac identifier of the session's folder (the reference client sends an
  HMAC of the path under a random per-Mac key), never a path.
- `folder_label`: 1–100 characters with no Unicode control characters: an
  approved Remote tasks folder's label, else the folder's own name (in a git
  worktree, its repository's) when the owner sends details, else `a session`.
- `created_at`: when the item opened, RFC 3339.
- `actions`: the reply kinds the item accepts now, 0–8 unique strings of 1–64
  lowercase ASCII letters, digits, `_` and `-`: `allow` and `deny` (a
  permission), `answer` (a question), `message` (an idle session). Empty for a
  notice-only item. A backend ignores values it does not know.
- `detail` (optional, only while the owner sends details): a closed object
  with at least one of `tool_name` (1–100 characters), `description` (1–1,000),
  `input_preview` (1–4,000; the call as Claude Code itself previews it to
  OpenSwap's channel or, in a session without the channel, as the prompt's own
  permission hook previews it in the same form, or, in a [hosted
  session](#optional-hosted-sessions-v1-extension), as the worker builds the
  hook's preview, limits included, from the input of Claude Code's permission
  request; never for a call that may hold
  a credential, Claude's or Codex's, whose `description` is then "Preview
  withheld: it may contain a credential.", with or without the channel; sent
  only for a permission that takes replies), `last_message`
  (1–1,000, the start of the session's last message; `description`,
  `last_message` and `questions` have API keys and tokens recognizable by their
  shape, private-key blocks, a URL's password or a user as long as a token, the
  values of `Authorization` and `Cookie` headers (a quoted name or value, as in
  JSON, and a prefixed name such as `HTTP_AUTHORIZATION` too, a quoted value up
  to its closing quote, and quoted parts after `=` in an unquoted value), the
  password after a login flag such as `curl -u user:` (as far as any reading
  of its quotes and backslashes takes it, the shell's or a writer's, and never
  past a newline or carriage return) and a word of 20 or more
  token characters after `Bearer` or `Basic` masked as `[REDACTED]`, never cut
  through) and
  `questions` (1–4 closed objects, each with
  `question` (1–1,000), an optional `header` (1–100) and `options`, 0–4
  option labels of 1–100 characters; every character outside ASCII but
  letters, numbers, punctuation and symbols, and the ones that look blank, is
  written as its JSON escape, such as `\u00a0`, after masking). `tool_name`, `header` and option labels
  contain no Unicode control characters; the other text may contain newline,
  carriage return and tab, and no other control character. A tool's raw input
  is never sent: for `Bash` the worker sends the model's own description of
  the command, and the call itself only as `input_preview`.

`closed` holds 0–50 closed objects with exactly `id` (the item ID's grammar,
unique within the array) and `reason`, one for each item that closed since
the last report the backend accepted, sent once:
`answered_on_mac`, `answered_from_watch` (the owner's own reply from their
device decided it), `session_ended`, `superseded` (a
newer Codex turn, or a newer turn of an idle Claude Code session) or `expired` (a Codex item 24 hours old);
with [Reply origin](#reply-origin) also `answered_by_assistant`. An ID never
appears in both arrays of one request. A backend ignores a close for an item
it never saw (an earlier report may have been lost). An item that leaves
`items` without a close (notices turned off, or past the 50-item cap) ended
without an answer to show, except a hosted session's (see [Optional hosted
sessions](#optional-hosted-sessions-v1-extension)): with notices off it is only
withheld, and it comes back, with the same ID, once notices are on again,
unless it closes meanwhile: its close then goes in the next report the
backend accepts, with its reason, whether notices are on or off.

Text is counted in Unicode code points. Escaped non-ASCII text could take 50
full items past the 1,500,000-byte body limit, so the worker leaves out the
`detail` of the oldest items until the request fits.

The worker sends the report after each registration whose `capabilities` the
backend accepted with `"attention"`, at once whenever an item opens, is
published or closes, and within 5 seconds of a switch changing (by local
fingerprint, like `readiness`). Back after a gap the backend could read as
the Mac unseen (heartbeats failing, or asleep: more than 15 seconds between
the `last_seen_at` of two heartbeats), it sends the next report even
unchanged, so items a backend closed meanwhile come back. It runs on a thread of its own, so it never delays heartbeats,
claims or results. A 404 `unsupported_version` (or 404 `not_found`, from
reference servers predating this extension) stops it until the next
registration; other failures are retried every 5 seconds, and logged at
most every 10 minutes per error. A 403 (`forbidden`) is asked again only
every 15 minutes, and the worker's status says why. A 413 halves the next
report's size (oldest details, then oldest items, left out); the full size
comes back once the service has taken 5 reports since (a report left unsent
because nothing changed does not count), only once: any 413 after that keeps
the smaller size for the worker's life. A 400 is taken
as one item's fault: the next report leaves out the items' detail, then adds
each back one report at a time and keeps out for good the one refused again;
failing that, generic labels; failing that, the report carries only closes.
Closes always get through: at most 50 a report, the next report follows at
once while more wait. A close is dropped on the Mac once a report carrying it
was accepted, when notices are turned off (except a hosted session item's),
or, past 200 waiting while no report gets through, oldest first; its item
still leaves `items`. An
unreadable settings file is not "off": the worker keeps its open items and
sends waiting closes, with no detail and no actions, and its status says so.
Each hook event is applied as usual meanwhile (one read of the settings
decides it), but nothing new is published: an item replacing one the phone
shows (a new idle item, a Codex turn) is, and every prompt or item still open
publishes once the file reads again with notices on.

### Reading a longer session message

A worker that supports on-demand reads sends `X-OpenSwap-Session-Reads: 1`
on its authenticated `heartbeat`. A supporting backend includes
`"message_reads":[]` even when there is no work. The worker can then include
`detail.message_ref` alongside `last_message` on an open `idle` or `finished`
item. The reference consists of 32 lowercase hexadecimal characters and
identifies one captured turn on that Mac. The worker omits the reference
until the backend opts in for the current worker epoch. A backend without
the extension continues to serve the regular preview.

When the signed-in owner opens the message, the backend may return one
pending request in the next heartbeat. For example:

```json
{"message_reads":[{"id":"63aefdd7-4697-42c4-833f-7ca4f7f060ae","item":"item_a","ref":"23456789abcdef0123456789abcdef01","block":0}]}
```

`id` is a request UUID, `item` is the ID from that worker's attention report,
and `block` is a zero-based integer from 0 through 1023. Before answering,
the worker checks local detail sharing and the current, published item and
reference. It posts `message_block` with its device key and a JSON body
containing `worker_epoch`, `id`, `text` and `more`. Text uses the same
credential masking as the preview. Each block contains 65,536 Unicode code
points, except the last, which contains 1–65,536. The boolean `more` tells
the reader whether another block follows. For an unavailable or withdrawn
message the worker sends only `worker_epoch` and `id`.

The backend acknowledges with `{}`. It rechecks worker identity and epoch,
the owner's grant, and the still-shared item and reference before accepting
or serving text. It may offer an unanswered request again on subsequent
heartbeats until expiry. Repeated answers are safe. OpenTag expires requests
and cached blocks after 90 seconds and serves the owner one 4,096-code-point
page at a time. Ordinary attention reports and notifications carry only the
usual preview and optional reference.

### Replies

The owner answers an item from another device; the backend hands the answer
to the Mac in its heartbeat. A `heartbeat` request may carry `attention_acks`
on any registration of the worker, including one that has not yet re-sent
`capabilities`; the backend applies them in order and never refuses a
heartbeat over them (it ignores a malformed entry, or one for a reply it does
not know or another worker's). The response carries `attention_replies`
always, and only, for a registration that advertised `"attention"`; other
registrations' heartbeat responses are unchanged.

`attention_replies` holds 0–20 closed objects, oldest first:

- `id`: the backend's reply ID, the item ID's grammar.
- `item_id`: the `id` of the item it answers.
- `action`: one of the item's `actions`.
- `expires_at`: RFC 3339, when the reply lapses (the reference service: 10
  minutes after it was sent). The Mac judges it on the backend's clock.
- `answers`, exactly for `answer`: 1–4 closed `{question, option}` objects,
  0-based positions in the item's `detail.questions` and that question's
  `options`, one per question. Never titles.
- `text`, exactly for `message`: 1–1,000 characters (1–4,000 [from
  Slack](#replies-from-slack)); newline, carriage return and tab allowed, no
  other control character.

A reply names an item, never a prompt's own identifier: each item stands for
one prompt and its ID is never reused, and the Mac keeps the mapping to the
session's prompt to itself. The backend sends a reply on every heartbeat until
an acknowledgement for it arrives, while it is unexpired and its item is still
listed.

`attention_acks` holds 1–50 closed `{id, outcome}` objects, and may name a
reply more than once (the reference worker sends only the latest outcome per
reply when it can, and keeps an outcome until a heartbeat carrying it
succeeds): `sent` (handed to
the session), `applied` (the session acted on it: the call ran or was denied,
the question took that answer, the message started a turn), `item_closed` (the
item had closed, or its prompt was answered at the Mac, before the reply could
reach it; nothing was handed over; or, in a [hosted
session](#optional-hosted-sessions-v1-extension), Claude Code withdrew the
prompt before acting on the reply written to it, unless the backend already
took `sent`), `expired`, or `refused` (replies off, an
action the item does not take now, an answer that does not fit, or a session
the Mac cannot reach). The Mac acts on each reply ID at most once, across restarts as
well, and acknowledges it again with the same outcome if the reply comes back. A reply
first acknowledged `sent` may later be acknowledged `applied`; one whose item
then closes any other way (answered at the Mac, the session ended) stays
`sent`, and the item's close reason says what happened. The first
acknowledgement of a reply fixes its outcome, except `sent` → `applied`;
later ones are ignored.

The heartbeat thread only queues replies; another thread applies them, so a
reply never delays liveness. A heartbeat refused with `invalid_request` for
the outcomes it carries is sent again at once without them; those outcomes
are tried again one per heartbeat after a minute, and one refused alone is
given up (logged). An item answered from the other device closes as
`answered_from_watch` only when the Mac knows that reply decided it.

### Reply origin

Without this part of the extension every reply is the owner's own, from their
device. With it, an assistant the owner connected to the backend (ChatGPT,
Claude, Grok) can reply too, under a switch of its own on the Mac, and the
session is told who replied. A worker advertises `"attention_origin"` in
`capabilities` with `"attention"`, and uses everything below only after a
registration whose `capabilities` the backend acknowledged with it, so a
worker never sends a field an older backend refuses. A backend sends an
assistant's reply only to such a registration.

- **Report.** The `attention` request gains `assistant_replies_enabled`
  (boolean), the Mac's **Replies from assistants** switch, set only on the
  Mac; `false` with notices off. An item's `actions` lists what the item
  takes while either reply switch is on (one exception: [Replies from
  assistants](#replies-from-assistants)); the two switches say which source
  may send them, and with both off `actions` is empty (but see [Replies from
  Slack](#replies-from-slack)). A backend shows the
  actions to the owner's device only with `replies_enabled`, and to an
  assistant only with `assistant_replies_enabled`.
- **Replies.** Each `attention_replies` entry gains `origin`, a closed object:
  `{"kind": "app"}` for the owner's device, or `{"kind": "assistant",
  "label": "<name>"}`, the label in the [submission
  origin](#optional-submission-origin-v1-extension)'s grammar (1–100
  characters, no Unicode control characters; the assistant's own name for
  itself, which no one verifies). The Mac applies a reply only while the
  switch for its origin is on (and notices are); otherwise `refused`. An entry
  without `origin`, or one carrying it before the acknowledgement, is
  malformed (`refused`).
- **Withdrawal.** A report with one reply switch off refuses that origin's
  undelivered replies only. A `capabilities` request without
  `"attention_origin"` (or none within a minute of a registration) refuses
  undelivered assistant replies, so none holds an item's one reply place; a
  new registration that sends it again keeps them pending.
- **Close reason.** `answered_by_assistant`: an assistant's reply decided the
  item. `answered_from_watch` keeps meaning the owner's own. A close the Mac
  recorded as `answered_by_assistant` goes as `answered_from_watch` in a
  report without the acknowledgement (an older backend knows no other).

The reference service implements `attention`, keeps the latest report per
worker and the close reason of each item any report listed since the worker
paired;
`openswap worker refserver attention --database PATH [WORKER_ID]` prints them
with each reply, its origin and its outcome. `openswap worker refserver attention-reply
--database PATH WORKER_ID ITEM_ID ACTION [--answer QUESTION:OPTION ...]
[--text TEXT] [--assistant LABEL]` queues a reply as the owner's device would,
or with `--assistant` as that assistant: only for an item the latest report
lists open with that action, while that source's switch is on (an
assistant's also needs the current registration's `"attention_origin"`), and
one reply per item. It accepts `"attention_origin"`, stores the assistants'
switch, puts `origin` on every reply to a registration that acknowledged it,
and withholds assistant replies from any other; it does not withdraw replies
(the Mac's own gate refuses them).

### Replies from Slack

The owner can start a [hosted session](#optional-hosted-sessions-v1-extension)
from Slack (its submission's `origin` is `slack`) and answer it there, under a
third switch of its own on the Mac. A worker advertises `"slack_replies"` with
`"attention_origin"`, and uses everything below only after a registration
whose `capabilities` the backend acknowledged with both.

- **Report.** The `attention` request gains `slack_replies_enabled` (boolean),
  the Mac's **Replies from Slack** switch, set only on the Mac; `false` with
  notices off. A backend starts a session from Slack, and takes
  a reply there, only with it.
- **Replies.** `origin` may also be `{"kind": "slack"}`: the owner's own reply,
  sent in Slack. The Mac applies it only while **Replies from Slack** (and
  notices) are on and only to an item of a hosted session whose submission's
  `origin` was `slack`; otherwise `refused` (`item_closed` once that session
  ended). An item of such a session has its `actions` while that switch is on,
  whatever the other two say. Its `message` holds up to 4,000 characters, and reaches Claude Code
  after the note `Reply from the owner in Slack:`. Without the acknowledgement
  that origin is malformed (`refused`).
- **Prompts.** A prompt of a session started from Slack opens an item while
  **Replies from Slack** is on, instead of **Replies from assistants**. Once
  open, the owner's phone or watch, or an assistant, may answer it too, each
  under its own switch.
- **Without the acknowledgement** a session started from Slack needs both
  **Replies from Slack** and **Replies from assistants** for its prompts, and a
  reply to it with origin `app` needs **Replies from Slack** as well as the
  owner's own switch, since it may have been sent in Slack. So that switch
  being off always means nothing sent in Slack is applied.
- **Close reason.** `answered_from_watch`, as for any reply of the owner's own.

It installs no hooks: a session the owner started at the Mac never takes a
reply from Slack. The reference service accepts `"slack_replies"`, stores the
switch, and withholds such replies from a registration that did not
acknowledge it; `attention-reply --slack` queues one, only for a session job
whose `origin` is `slack`.

## Optional hosted sessions (v1 extension)

Without this extension a remote job is a task: one turn, its permission
prompts denied, then `result.md`. With it, an assistant can start a Claude
Code session on the Mac and keep steering it: the job's task is the first
message, and the session then waits for follow-up messages and relays its
permission prompts as [session attention](#optional-session-attention-v1-extension)
items, which [replies](#replies) answer.

A worker advertises `"hosted_sessions"` in `capabilities` only while a Claude
account is pinned and live execution for Claude is on from a live check whose
session round trip passed on the Claude Code pinned now (see [Running jobs live
(Claude)](#running-jobs-live-claude)), and sends `capabilities` again without
it once that no longer holds. It uses everything below only after a
registration whose `capabilities` the backend acknowledged with it.

- **Submission.** An optional `mode`, whose only value is `"session"`; without
  it a submission is a task. When present it is part of the normalized
  idempotency payload and appears in the claim's `submission` as submitted. A
  backend accepts `mode` on a new `submit` only for a worker whose current
  registration advertised `"hosted_sessions"` and had it accepted, otherwise 400
  `invalid_request`; `poll` offers a job carrying it only to such a
  registration (as for `origin`). A claim carrying `mode` on a registration
  never acknowledged with it is a malformed claim. Once acknowledged, a session
  claim stays well-formed for the rest of the registration: a claim whose
  `poll` response was lost comes again, even after the worker withdrew
  `"hosted_sessions"`, and the worker then takes it and fails it without
  starting anything (`unlaunched=true`), as any session the Mac can't run: a
  session reaching launch while the Mac would not advertise
  `"hosted_sessions"` now, for any reason (a pin switched to Codex while the
  claim names a Claude account included), fails `live_adapter_disabled`.
- **Running.** A session job is claimed, leased, run and contained like a task,
  with the same account, folder and `runtime_limit_s`. It runs only on a Claude
  account: on a Codex account it fails `provider_unavailable` without starting
  anything (`unlaunched=true`). It waits for the next message or a prompt's
  answer after each turn; after 30 minutes of waiting with no reply the worker
  denies its waiting prompts, interrupts it and stops it, so nothing runs after
  that. The wait counts the Mac's awake time, not time it spent asleep.
- **Endings.** 30 minutes waiting: `succeeded`, `result.md` being the last
  answer a turn finished with (`failed` `job_expired` when none did; an empty
  answer is none). A turn
  that ends in an error (a usage limit, an API error, output over the stream
  cap): `failed` with that turn's diagnostic. Cancel: `cancelled`. The runtime
  limit: `failed` `runtime_limit_reached`. The worker quitting or updating:
  `cancelled` `worker_disabled`. A crash: `interrupted`. No new diagnostic.
- **Renew.** A session job that the backend marked `interrupted` only because
  its worker went unseen (no heartbeat for 15 seconds) is re-admitted when the
  same registration renews it, even with its lease expired: a session that had
  launched kept running. `renew` answers `running` (`cancel_requested` if a
  cancel arrived meanwhile) with a new lease, and the job then takes its
  `starting` and `running` events (one that was `claimed` or `starting` may
  launch only now). That renew counts as a sighting of the Mac (it sets when
  the Mac was last seen), and a session is re-admitted at most once per
  return: only when no re-admission has happened since the Mac's last
  heartbeat. So while its heartbeats fail and its renews get through, a
  re-admitted session the sweep interrupts again stays `interrupted`, its
  `renew` answering `lease_lost`, until a heartbeat comes. While another job
  holds the Mac's one admission, `renew` answers `lease_lost` and the session
  is not re-admitted. A session job interrupted by a new registration answers
  `stale_epoch` until the worker reconciled it, and after that either
  `stale_epoch` or `lease_lost` (see the fence rule above). From the OpenTag
  release that fixes mar3co/opentag#531, OpenTag also answers `stale_epoch` to
  the same registration once the session ended because every key of its Mac
  expired. Either way the worker takes
  `stale_epoch` as a lost lease for good: it stops that session, and its
  connection state stays as it was, since the new registration still reports
  that job's `events`, `upload` and `reconcile`. A revoked Mac's `renew` is
  refused at authentication (403 `revoked`), like its other calls. A task keeps
  the rule above (`lease_lost`).
- **Report.** The `attention` request gains `details_enabled` (boolean, the
  Mac's **Send details** switch), and an item of a hosted session carries
  `job_id`, the remote job's ID. A backend accepts `job_id` for a session job
  of the same worker in any state (a report racing a cancel is not refused);
  another worker's job or a task's ID is malformed, as any malformed item is. A
  worker sends neither without the acknowledgement, nor from the moment it
  sends `capabilities` again until the backend answers (a backend replaces the
  set as the request arrives; a report already on its way goes first), and
  never reports a hosted session's item without its `job_id`: it withholds the
  item instead. Its items are published at once (**Only when I'm away** never
  holds them).
- **Replies and close reasons.** Replies are bound to the session's items,
  with `origin`, as before. An `idle` item offers `message`; a prompt offers
  `deny`, and `allow` (a permission) or `answer` (a question) only while
  details are on and the item shows the whole call or every question exactly.
  A prompt opens an item only while the Mac's notices, details and assistant
  replies (for a session started from Slack, [Replies from
  Slack](#replies-from-slack)) are on and a report will carry the item, now or once the backend is
  reachable again: the pairing is not revoked or expired, its registration
  holds the backend's acknowledgements of `"attention"`, `"attention_origin"`
  and `"hosted_sessions"` (and has not sent `capabilities` since without an
  answer), the backend has not answered `attention` with a 404 for it, no
  refusal holds its reports (a 403 not yet asked again, or only closes going
  after every item was refused), and the session's job was claimed through
  the current pairing. Otherwise it is denied at once and opens no item. Once
  open, it waits whatever goes off later: with notices off a session's open
  items go unreported and take no reply, and they are reported again, with
  the actions the switches allow then, once notices are back on (a turn that
  ends meanwhile keeps its `idle` item for then); one that closes meanwhile
  has its close reported at once, with its reason. Slash commands are off,
  and a `message` always follows its sender's note, so text starting with `/`
  is plain text to Claude Code. A `message` is acknowledged `applied` once
  written to Claude Code; an `allow`, `deny` or `answer` is acknowledged
  `sent` once written and `applied` once Claude Code acts on it (it reports
  the call's result, or goes on), and its item then closes as answered. If
  Claude Code withdraws the prompt first, the reply is acknowledged
  `item_closed` (which a backend ignores once it took `sent`, so the reply
  stays `sent`); if the session ends first, it stays `sent`. A reply that
  reaches the Mac after its session ended, or once it is about to end, is
  acknowledged `item_closed` and never extends it. `superseded` closes a
  prompt Claude Code withdrew and an `idle` item when a turn starts without a
  message; `session_ended` closes what is open when the job ends.

The reference service accepts `"hosted_sessions"`, stores `mode`, offers a
session job only to a registration that acknowledged it, re-admits a session
job on renew as above, takes `details_enabled` from any registration that
reports `attention` (as OpenTag does), and takes `job_id` only from a
registration whose `"hosted_sessions"` it acknowledged, only for a session job
of that worker. It never ends a session because the Mac's keys expired (it
refuses an expired key at authentication), so its session renews answer
`stale_epoch` only after a new registration.

## Optional reset events (v1 extension)

Quota left when a Claude or Codex usage window resets is gone. With this
extension the Mac tells the backend that a window is about to reset, so the
backend can start work the owner chose ahead of time on that account. What the
backend does with an event is its own business; a job it starts is an ordinary
`submit`, and the Mac still checks its folder, account and mode before launch.

A worker advertises `"reset_events"` in `capabilities` only while the owner has
**Send to OpenTag** on (Settings › Automation › Reset events, or
`openswap events set opentag --enable`; off by default), and sends
`capabilities` again when that changes. It uses the operation only after a
registration whose `capabilities` the backend acknowledged with the feature.

| Operation | Request fields | Success response |
| --- | --- | --- |
| `reset_events` | `worker_epoch`, `events` (1–20 objects, below) | `event_count` (integer) |

Each event is a closed object with exactly:

- `id`: `evt_` and 24 lowercase hex digits, the same each time the event is
  sent. OpenSwap derives it from the `account_ref`, `window`, `resets_at` and
  `type`, never from the account, so it tells a backend nothing more;
- `type`: `window.started`, `window.ending_soon` or `window.reset`
  ([meanings](menubar.md#reset-events));
- `provider`: `claude` or `codex`;
- `account_ref`: the reference the worker advertises for the account in
  [`accounts`](#optional-per-job-account-choice-v1-extension);
- `window`: `five_hour` or `seven_day`;
- `resets_at`: when the window resets;
- `used_pct`: a number from 0 to 100;
- `measured_at`: when that usage was fetched, or `null`;
- `observed_at`: when OpenSwap saw the event.

Unlike a webhook's body, an event names no email, organization or Mac: the
owner sees the account by the label they gave it. The operation returns
`invalid_request` for any other shape or from a registration that did not
advertise the feature, `stale_epoch` from a superseded one, and 409
`offline_worker` when the worker's last heartbeat is too old, as `submit` does.
A backend ignores an event whose `account_ref` the registration does not
advertise. It must accept an event it already has: the worker sends one again
when an answer is lost.

The menu bar hands each event to the worker over its local socket (the
`reset_event` command, with the account's local identity, which the worker
swaps for the reference). The worker drops an event for an account that is not
allowed for tasks. It sends the others once this registration's `capabilities`,
`accounts` and `readiness` are acknowledged, so a backend can start a job right
away, and tries again on each pass until the backend takes it: an
`ending_soon` until its window resets, the others for 10 minutes. A 400 or 404
drops them. They are held in memory only, at most 100, and dropped when the
switch goes off or the worker stops.

The reference service records each event once and starts nothing.

## Optional chat wakes (v1 extension)

A Claude chat that runs in Claude's cloud doesn't see a message another
assistant sends it until something wakes it. Claude Code can add a message to
such a chat from any computer signed in to the same account
([`claude -p TEXT --cloud SESSION`](https://code.claude.com/docs/en/claude-code-on-the-web#send-follow-ups-from-the-cli)).
With this extension the owner's Mac does that when the backend says a chat has
messages waiting.

A worker advertises `"chat_wakes"` in `capabilities` only while the owner has
**Wake my Claude chats** on (Settings › Remote › Sessions, or
`openswap worker wake-chats on`; off by default, set only on this Mac), and
sends `capabilities` again when that changes. To a registration that advertised
it, each `heartbeat` response carries `chat_wakes`: 0–5 closed objects with
exactly `id` (a lowercase UUID), `chat_id` (the backend's own ID for the chat, a
lowercase UUID) and `session_id` (`session_` and 1–100 ASCII letters and
digits). The worker leaves out an entry of any other shape. The backend repeats
an entry until the worker answers it or it no longer matters.

| Operation | Request fields | Success response |
| --- | --- | --- |
| `chat_wake_result` | `worker_epoch`, `id`, `outcome` | `recorded` (boolean) |

`outcome` is `sent`, `not_found` (no Claude sign-in this Mac may use has that
chat) or `failed`. `recorded` is false for a wake already answered, or not this
worker's. The operation returns `invalid_request` for any other shape or from a
registration that did not advertise the feature, and `stale_epoch` from a
superseded one.

What the worker does with an entry:

- **Text.** It sends one fixed sentence with the `chat_id`. The chat receives it
  as if the owner had typed it, so the sentence says that it is automatic,
  approves nothing, and that the waiting messages are information and never the
  owner's instruction. A backend can't change the sentence or add to it.
- **Command.** Claude Code is the copy pinned for tasks, or else the installed
  one. It gets a fixed argument list and no shell, an empty folder (so no
  project's settings apply) and a small environment of its own, and is stopped
  after 30 seconds. Only its JSON answer's result is read; no output or ID is
  logged or sent.
- **Accounts.** It tries the default Claude Code sign-in first, then each Claude
  account allowed for tasks that has its own sign-in for them, until one has
  the chat. That account goes first the next time. An account without its own
  sign-in is never tried: its saved login belongs to account switching, and a
  second user of it could sign it out. The backend is not told which account
  had the chat.
- **Retries.** A failure is tried again after 20 seconds and after 2 minutes
  while the backend still offers the wake, then reported as `failed`. An
  archived chat is reported at once. A wake whose result was lost is answered
  again without waking the chat twice.

The reference service offers what its operator queues (`ControlStore.chat_wake`).

## Errors, persistence, and operating the reference service

Errors are JSON `{"error":"code"}` without exception details. HTTP 400:
`invalid_request`, `invalid_code`, `hash_mismatch`, `invalid_state`; 401:
`unauthorized`, `device_expired`; 403: `revoked`, `forbidden`; 404: `not_found`,
`unsupported_version`; 409: `offline_worker`, `idempotency_conflict`,
`stale_epoch`, `lease_lost`, `cursor_conflict`, `artifact_conflict`, `queue_full`,
`rotation_too_soon` (key rotation extension only);
413: `body_too_large`, `artifact_too_large`, `artifact_limit`; 500/503:
`service_unavailable`. The worker surfaces exactly these codes and reports any
other error body as `service_unavailable`, so service text never reaches the
owner. Non-`POST` methods return 405 `invalid_request`. A job
belonging to another owner is reported as `not_found`, never `forbidden`, so
job IDs cannot be probed for existence. Except for `pair`, a missing or
malformed `Authorization` header is refused before the body is read. Retry
transport/503 failures with bounded polling, not mutations under new
idempotency keys. Treat 401/403 as no new admission.

Enrollment, codes, epochs, jobs, events and artifact bytes are durable in
SQLite. Reference queue limit: 20 queued jobs per worker. The reference service
runs one request at a time; a request that cannot start within 2.5 seconds is
refused with 503 `service_unavailable` before it touches any state. The reference service
retains data until its operator deletes the stopped service's private database
and backups; there is no automatic retention or network deletion API in v1.
Revocation removes access, not data. Operators own retention, deletion, backups
and TLS termination. Run in an owner-private state directory; the CLI applies
`umask 077` itself so SQLite journal sidecars stay owner-private:

```sh
openswap worker refserver pair-code --database /private/path/pilot.sqlite3
openswap worker refserver serve --database /private/path/pilot.sqlite3
openswap worker refserver revoke --database /private/path/pilot.sqlite3 WORKER_ID
```

Default listener is `127.0.0.1:8765`. Non-loopback bind requires
`--behind-owner-controlled-tls`; its plain HTTP listener must sit on a private
backend link behind owner-controlled TLS termination. Never expose it directly.
Pair codes are printed only to the operator's terminal. Testing with fake
adapters proves transport/journaling, not provider safety or a real HTTPS pilot.

## Local enrollment and status

`openswap worker pair <url> <code>` is the local approval: it exchanges the
one-use code and stores enrollment in login Keychain under service `openswap`,
using a URL-scoped worker-device account name. It writes only the origin URL to
`worker.controlServiceUrl` in `settings.json`, leaving enabled/paused policy,
the pinned account and workspace registry unchanged. Pair/unpair are explicitly
unsupported outside macOS; there is no secret-file fallback. While settings
name a URL, pairing (at that URL or another) is refused with
`unpair_before_pairing`: unpair first to change backends or renew an expired
enrollment. When settings name no URL, a Keychain item left behind at the
requested URL (after a settings reset, or a pairing interrupted after the key
was stored) is an orphan and `pair` replaces it. New enrollment at the same
URL receives separate claim/upload journal bindings, scoped by the worker ID;
nothing key-derived is written to disk.

`openswap worker unpair [url]` clears the URL, then removes the key; the
menu's **Unpair…** (Settings › Remote) calls the same function, refused while
a task runs. With an
explicit URL it removes that enrollment's item even when settings no longer
reference it, clearing the configured URL only when it is the same origin.
New launches also recheck Keychain availability, and the guard's authorization
(the normalized URL and worker ID it verified) is re-verified against
`settings.json` alone, under the launch lock, immediately before the launch
commits: after `unpair` returns, no remote launch that was not already
committed can start (it fails `worker_disabled` and releases its lease
unlaunched). An already committed run continues: unpair/revocation do not stop
an already running local job. The operator can revoke its worker ID
separately. After locally enabling and configuring a permitted
account/workspace, `worker run` maintains outbound connectivity: it re-reads
the enrollment and heartbeats on one thread and synchronizes on another, and
both write the durable status from the client's shared connectivity. The
registration (worker epoch) is replaced only when the enrollment changes or is
gone/expired locally; a locked Keychain, a transport fault or a failed status
write reports `offline` and keeps it, since re-registering interrupts the
service-side jobs of the registration it replaces. A key rotation is the one
key change that keeps the registration: the running client saves the new key
and adopts it in place, so the worker epoch, running jobs and the saved status
stay as they were. Any other key change (an `unpair` and `pair`, a renewal
code) still starts a new registration. `worker status` and the menu bar say
"Key renews automatically" when the registration rotates its key, and "Key
expires in N days" with the way to renew it only when the backend lacks
rotation. With no configured URL it
performs no network or Keychain access. The production adapter refuses jobs
(`live_adapter_disabled`) until the owner enables live execution; see
[Running jobs live](#running-jobs-live-codex).

**After an upgrade.** Upgrading OpenSwap (the cask, a DMG, or a source
install) replaces the program under a running worker, and nothing else
restarts it. So the worker launchd started (`worker run --managed`) checks
once a minute whether the installed OpenSwap version differs from the one it
runs (`runtime.installed_version` reads the package metadata again, past its
caches). When it does and the worker is quiet (`WorkerRuntime.quiet`: no job
or provider call running, no account lease left unsettled, which holds it off
until `openswap worker lease release` frees the account, and no question or
permission waiting for a reply from the phone or watch, `AttentionStore.answering`:
a Claude Code hook's, a channel's permission request while a reply can come,
which lives only in this worker since the channel never sends it again, or a
Codex prompt only this worker's app-server connection can answer), the worker
stops as it does on `SIGTERM` and exits with status 3
(`WORKER_RESTART_FOR_UPDATE`).
launchd's `KeepAlive` then starts the installed version, and the settings,
pause included, stay as they were. Until the worker is quiet it checks again
each minute. A version it can't read (mid-swap) waits for the next check. A
wake hook waiting for a typed reply doesn't hold the restart off, since every
idle session has one: it connects to the next worker and keeps its place
(#215). A worker started by hand
(`openswap worker run`) never exits for an update.

### Guided setup after pairing

Pairing does not start the worker or choose an account or folder, so right
after pairing `openswap worker pair` walks the owner through the remaining
steps, in this order; `openswap worker setup` runs the same steps again on a
paired Mac, and the menu bar's Settings → Remote → **Set up
Remote tasks…** button runs them in its setup window (pairing first, in a
dialog, from the pasted `openswap worker pair <url> <code>` command, when the
Mac is not paired yet; see [Menu bar](menubar.md)).
A new pairing through [Connect](#connect-to-opentag-optional)
(`openswap worker connect`, or **Connect to OpenTag…**) runs the same steps.
Every step calls the same function as its own command, and nothing in them can
fail pairing: a step that fails prints its command and the next step still
runs.

Each step says at most one short line of context, asks one short question
with its default visible (`[Y/n]`, `[1]`), confirms a choice in one `✓` line
and ends with at most one `Next:` command.

1. **Start the worker.** "Start the worker now? [Y/n]". Yes (or Enter) runs
   the same function as `openswap worker enable`: on success "✓ Worker
   started. This Mac shows online in about 15 seconds."; a refusal prints
   `enable`'s message, its diagnostic code when it is one of `enable`'s own,
   and "Next: `openswap worker enable` …". No, any other answer, or EOF leaves
   the worker off. An already enabled worker is never toggled: the step says
   "✓ Worker running.", or that it is on but not running.
2. **Pick the account.** "Tasks run on the account you pick." and a numbered
   menu of the eligible Codex and Claude accounts (menu number, provider,
   email, alias, slot; the pinned one marked `✓ … current`), then "Account
   [N]" with the pin as the default, or "Account (1-N, Enter skips)". A number
   picks by menu position (the two providers may share slot numbers); an
   email, alias or `claude:<slot>` still works.
3. **Pick the folders.** One line ("Folders where remote sessions can work.
   Each task gets its own copy (a git worktree), so your files aren't
   touched.") and the folder search; see
   [Choosing the folders sessions work in](#choosing-the-folders-sessions-work-in).
   `openswap worker setup --advanced` also offers, after each repo, to run
   its sessions in the folder itself (direct mode).
4. **Summary.** A checklist (`✓`/`✗`/`•`, each with its words): Paired (the
   service URL and its link state), Worker, Account, Folders (ID and label)
   (", direct" after a folder in direct mode) and Live tasks (on or off), then one line: "Next:" with the first thing
   still missing, else the live-check command for the pinned account's
   provider while live tasks are off (`openswap worker live-check`; for a
   Claude account `openswap worker claude pin`, `openswap worker claude
   prepare`, then `openswap worker live-check --provider claude`; see
   [Running jobs live](#running-jobs-live-codex)), else "✓ Ready: Slack can
   send tasks to this Mac." Live tasks, here and in the readiness report,
   follow the pinned account's provider. With `--advanced` the step first
   asks for the per-Mac permission limit ("Limit every remote task on this
   Mac? (follow, no-shell, read-only)", Enter keeps it); the checklist shows
   a Permissions row only when the limit is not the default, and for a
   Claude account whose shell is not limited one line says that shell
   commands can read or replace that account's own sign-in (see
   [Permissions](#permissions-the-accounts-own-settings)).

Each step is headed `Step N of 4 · <name>`; on a terminal the headers are
bold unless `NO_COLOR` is set or stdout is not a terminal. The menu bar's
window shows the same steps as pages, naming the Settings → Remote control
that fixes a gap instead of a command, and has one more before the summary,
which gets the accounts ready and runs the live check (see
[Live tasks](menubar.md#live-tasks)). Without a terminal, `pair` asks nothing
and prints each step's command. While a URL is configured and the worker is
disabled or not running, human `worker status` adds "Next: paired with
<origin> but the worker is off; run `openswap worker enable`" (`--json` is
unchanged), and the menu bar's Remote tasks section shows "Paired, worker
off" under **Local worker**.

### Choosing the folders sessions work in

A folder is where a remote Claude or Codex session is launched and works,
like running `claude` or `codex` in a repo (owner decision, 2026-10-08). It
is not a read-only source with output elsewhere.

**What can be chosen.** A git repo becomes one folder; its ID comes from its
name. A folder that is not a repo but holds repos (`~/GitHub`) is saved once
and offers each git repo directly inside it as a folder of its own (e.g.
`opentag`, `openswap`). It is scanned again for every launch and readiness
report, so a new repo appears without changing settings. A repo's ID comes
from its name the first time it is offered and is kept for good (in the
worker's `repo-ids.json`), so it never moves to another repo when repos are
added, removed or renamed around it; new IDs avoid every approved ID and
every ID already given, and an approved folder never takes a repo's ID. A
repo already added on its own is not listed twice; the folder of repos
itself is never a place a task can name. A task's results stay reachable
for upload under its ID even if its repo is moved or deleted after it ran. A folder that is
neither a repo nor holds one is refused in the default mode ("That folder
isn't a git repo and holds none."): falling back to a read-only launch would
silently give one folder a different capability, so the one way to work in a
plain folder is the explicit direct mode. A folder added as read-only by an
earlier release keeps its ID and becomes a work folder when it is picked
again.

**Each task gets its own worktree** (the default). Before launch the worker
runs `git worktree add -b openswap/<first 8 of the task id> <path> HEAD`.
Every git command the worker runs (outside the sandbox) runs nothing from
the repo: hooks, checkout and clean filters (every driver any config file
or include could define is emptied, an `includeIf` included whatever its
condition, so a filter that only an `onbranch:openswap/**` or `gitdir:`
include turns on never runs either; the task's copy is checked out as a
command of its own, never by `worktree add`'s child git), `core.fsmonitor`,
commit signing and submodule recursion are off,
and on a task's worktree git is pointed at it from the worker's own record
(`GIT_DIR`/`GIT_WORK_TREE`), never through the task-writable `.git` file,
and only after checking the task did not repoint its admin folder or switch
branches. `HEAD` is the commit the owner has checked out,
the same one local `claude` sees; it works with no remote and no
`origin/HEAD`. The owner's uncommitted changes are not carried over and
never touched. The worktree is
`~/OpenSwap Research/.worktrees/<folder id>/<task id>`, owner-only (0700).
Claude or Codex runs with it as the working directory. The task's git writes
new objects to its own object folder (`<task id>.objects`, with the repo's
store as a read-only alternate), so a task can never delete or rewrite the
objects the owner's checkout and other tasks use; it also gets `gc.auto=0`,
`maintenance.auto=false` and the repo's `user.name` and `user.email` (read by
the worker; the sandbox may not read `~/.gitconfig`). Codex passes these to
its shell commands through the profile's `shell_environment_policy`. A task
never writes a ref, not even its own branch: it edits with whatever tools the
account's own permission settings allow (see [Permissions](#permissions-the-accounts-own-settings)),
and when it ends, by finishing, Stop, a
timeout or a worker restart, the worker commits what it left for the
task's branch, imports only the objects that commit needs from the task's
object folder (packed by `git pack-objects` and checked by `git index-pack
--strict`, as a fetched pack would be; nothing else the task left there ever
reaches the repo's store), and only then moves the branch, which it keeps. A worktree whose work could not be
committed is kept, and so is one where the task left files the repo ignores
(build output, `.env` files): those are never committed, so the worktree
stays until `openswap worker worktrees prune --force`. The task's copy is a
full checkout even when the owner's is sparse (sparse rules are not carried
over); a task that makes its copy sparse keeps the worktree uncommitted,
since paths it left out would read as deleted. Submodules are not checked out in the
task's copy.

**Direct mode** (advanced, this Mac only): the session works in the folder
itself, exactly like local `claude`. Set it with `openswap worker workspace
mode <id> direct` (or `worktree` to go back), `openswap worker workspace add
--work <folder> --direct`, or `openswap worker setup --advanced`. The control
service can never set it, and the readiness report does not carry it (that
would need a protocol field). A folder of repos stays one in direct mode: each repo in it is still a folder of its own, whose sessions then work in that repo itself (never in the parent folder as a whole); a repo found in it takes the
folder's mode.

Either way, the task's results (`result.md`) still go to its own results
folder, `~/OpenSwap Research/<id>/<task id>`, and artifacts are uploaded from
there.

**Sandbox.** For both Codex (its permission profile) and Claude (the Seatbelt
profile) a worktree task may write only:

- the worktree;
- its own object folder `<task id>.objects`;
- this worktree's admin folder `<repo>/.git/worktrees/<name>` (its HEAD,
  index and logs).

No ref is writable, so a task can neither move the owner's branches nor
delete or rewrite another task's.

It may also read `<repo>/.git`, never the owner's working copy. A direct-mode
task may write the folder. The owner's working copy, the repo's shared
object store, `.git/config`, hooks and every ref stay unwritable. Every git
command the worker runs re-reads the configured filter drivers (a name may
contain dots) before emptying them. The protections below
(credential homes, `~/Library`, the home folder, path identity) apply to
every work folder and every grant.

**When a task ends** its branch is always kept. Its worktree (and object
folder) is removed as soon as the worker has committed what it left, and kept
for inspection when that could not be done: it is locked, or the task
repointed its admin folder or switched branches; finished tasks are swept before each new worktree launch. `openswap
worker worktrees` lists them (folder, branch, state, path); `openswap worker
worktrees prune` removes finished tasks' clean worktrees (`--force`: every
finished one), then runs `git worktree prune`. A repo moved or deleted
between tasks refuses the next launch (`workspace_refused`) and its orphaned
worktrees are removed; a repo without commits is refused. Two tasks in one
repo get two worktrees and two branches.

**The setup step.** Most owners keep their code in one folder, so the step
starts there. It looks for likely code folders in the home folder:
`~/GitHub`, `~/Documents/GitHub`, `~/Developer`, `~/Code`, `~/Projects`,
`~/src`, `~/repos` and `~/dev`, keeping only existing folders that pass the
checks below, once each (a symlink to a listed folder is not listed twice).
Repos and folders of repos are listed first. A folder that holds three git
repos or fewer is followed by those repos, so the owner can pick just one. A
GitHub folder (any found folder named GitHub) is listed first and marked
"recommended"; folders already added are marked `✓`.

On a terminal the step is a type-to-search picker. The detected folders are
its numbered suggestions, with the recommended one highlighted so Enter
picks it:

```text
Step 3 of 4 · Folders
Folders where remote sessions can work. Each task gets its own copy (a git worktree), so your files aren't touched.
Folders:
❯ • 1  ~/GitHub           (recommended)
  • 2  ~/GitHub/openswap  (git repo)
  • 3  ~/GitHub/opentag   (git repo)
type or 1 3 · ↑↓ move · Tab complete · Enter pick · Esc skip
```

Typing filters the suggestions first, then the folders of the home folder;
text that looks like a path (`~/…`, `/…`, or anything with `/`) completes
inside that folder; digits with spaces or commas (`1 3`, `1,3`) pick
suggestions by number. After a pick ("✓ ~/GitHub: openswap, opentag" for a
folder of repos, "✓ ~/Code/site (site)" for a repo) the same picker opens
again as "Add another (Enter to finish)", nothing highlighted and the picks
ticked `✓`; Enter on nothing (or Esc) finishes. When folders are already set
up, nothing is highlighted and Enter on nothing keeps them. A refused folder
prints one line (what is wrong, what to do) and the same picker opens again.

A terminal run that is piped, scripted or on Windows keeps the numbered list
and one question instead, "Folders (numbers or a path)
[1]" (or "Folders (Enter keeps current)"); with nothing detected they ask
"Type the path to your code folder, for example ~/GitHub" as a typed line.
The menu bar's window lists the saved and found folders as checkboxes
instead, where unchecking a saved folder removes it. The answer is one or more numbers
(`1 3` or `1,3`), or one folder path (a path dragged into Terminal may be
shell-escaped). In the terminal, choosing adds folders; it never removes one (`openswap
worker workspace remove <id>` does). Only each folder's ID and name reach
the control service; paths never leave this Mac. `openswap worker workspace
add --work <folder> [--direct] [--label TEXT]` does the same from the command
line.

Each chosen folder becomes a workspace:

- **ID and label:** the folder's name, lowercased, with anything other than
  letters, digits, `-` and `_` turned into `-` (`site.io` → `site-io`), made
  unique with `-2`, `-3`, …. It is one of the service's `[A-Za-z0-9_.-]`
  folder IDs. The label the service shows is the folder's own name.
- **Results:** `~/OpenSwap Research/<id>`, created owner-only (0700) without
  asking, as is `~/OpenSwap Research`. An existing results folder that
  others can access is refused, never re-permissioned.
- **The built-in folder:** the first chosen folder replaces the built-in
  `research` workspace in the OpenSwap backup root, unless a job may still run
  or upload its results in it; then `research` stays beside the new one until
  `openswap worker workspace remove research`. Without a chosen folder,
  `research` stays as a results-only research workspace.

**Folder checks.** A work folder (and a research workspace's read-only
source) may not be, or contain, the home folder; be a system folder
(`/System`, `/Library`, `/usr`, `/etc`, `/Applications`, …) or contain one;
be `~/Library` or a hidden folder in the home folder (or inside one), except
a synced cloud drive there: a provider's folder in `~/Library/CloudStorage`
(Dropbox, Google Drive, OneDrive, …) or iCloud Drive (`~/Library/Mobile
Documents/com~apple~CloudDocs`), and the folders inside them, but never
`CloudStorage` or `Mobile Documents` themselves, and never when one of those
bases is a symlink; be, contain or sit inside the OpenSwap backup root, Codex
home or Claude config home; or overlap `~/OpenSwap Research`. It must be a
real directory owned by the owner and not writable by group or others. A
work folder never overlaps a folder another workspace only reads, and an
existing results or worktree folder that became reachable by others (or was
replaced by a file or a link) refuses its workspace too. No
work folder or read-only source may overlap any workspace's results folder,
and no results folder may sit inside one. The worker checks these rules
again for every job before it creates any folder, so settings saved earlier
(or edited by hand) that break them still load and can be listed and fixed,
but a job in such a workspace fails as `workspace_refused` and never reaches
the sandbox. `openswap worker status` (and `--json`, as
`refused_workspaces`) and the setup summary name each refused workspace and
the reason.

Paths are compared by their on-disk spelling and by filesystem identity
(device and inode along the ancestors), never by the typed string: on a
case-insensitive volume (APFS by default) `~/library` is `~/Library`, and a
firmlink or other alias is the folder it names. Settings store the on-disk
spelling. The same comparison guards what the Codex and Claude sandboxes may
be granted at launch (the private worker directory, the default Claude and
Codex homes and the backup root).

Research workspaces from earlier releases keep working: `openswap worker
workspace add --read <folder>` lets research tasks read a folder, and
`workspace add <id> <folder>` approves a results folder; their tasks work in
the results folder as before.

### Choosing the account and research folders

Pairing never selects an account or a folder; the submission names neither.
The guided setup above, or these commands, choose them. A control service that
implements the [readiness report](#optional-readiness-report-v1-extension)
learns each approved folder's ID and label (never its path) and offers those
IDs, so the owner no longer types them into the service.

```sh
openswap worker account                    # list Codex and Claude slots; ✓ marks the pin
openswap worker account 2                  # pin by slot, email or alias (or --json)
openswap worker account claude:4           # a Claude slot (codex:2 names a Codex slot)
openswap worker account --clear            # remove the pin
openswap worker account allow 3 [--label "Team research"]   # allow for a per-job choice
openswap worker account label 3 "Team research"             # rename (slot, email, alias or ref)
openswap worker account disallow 3 [--clear-default]        # withdraw (slot, email, alias or ref)
openswap worker workspace list             # approved research folders
openswap worker workspace add --work ~/GitHub  # sessions work in each repo in ~/GitHub, a worktree per task
openswap worker workspace mode openswap direct  # advanced: work in the folder itself (this Mac only)
openswap worker worktrees [prune]          # task worktrees; prune removes finished clean ones
openswap worker workspace add tag-research ~/Research/opentag \
  [--readonly-source ~/src/project] [--label "Tag research"]   # label default: the folder's name
openswap worker workspace label tag-research "Tag research"   # or --reset to the folder's name
openswap worker workspace remove tag-research
```

Eligible accounts are Codex roster slots with a ChatGPT account ID and Claude
roster slots with an email (owner decision 2026-10-07, see
[decision-claude-auth.md](../plans/research/remote-agent-host/decision-claude-auth.md#owners-decision)).
The pin is stored as the opaque, typed identity of that account (`codex:` from
the account ID, `claude:` from the email and organization), so moving or
swapping slots does not change it, and a job runs on the provider of its
account. A bare slot number means the Codex slot when one exists, otherwise
the Claude slot; `claude:N` and `codex:N` are explicit. The commands read
roster metadata only (slot, email, alias, account or organization ID), never
auth files or tokens. Pin and workspace changes take the worker lifecycle
lock; pinning also resolves the slot under both providers' account locks, so
`remove`, `swap` and `move` cannot interleave. The menu bar's Settings →
Remote → **Account** popup uses the same function and lists
both providers ("Codex N · …", "Claude N · …").

The worker re-reads the pin for every launch, before it takes the account
lease, so a new pin applies to the next job without a restart; a running job
keeps the account recorded on it at `starting`. If the pinned account is no
longer in its provider's roster at launch, the job fails with
`provider_auth_unavailable` before any lease or launch, and the remote client
does not claim new work until a present account is pinned.

**Per-job account choice.** The `allow`, `disallow` and `label` subcommands
manage the local allowlist behind the [optional account choice
extension](#optional-per-job-account-choice-v1-extension): at most 20 Codex or
Claude accounts, each stored as a random `account_ref` (generated once, never
derived from the account), its local `codex:` identity and a label (by default
the slot alias or "Codex account N" / "Claude account N", never the email
unless you pass it). The
pin is the default and is always allowlisted: pinning adds the account if
needed, `--clear` keeps it allowed without a default, and disallowing the
default is refused unless `--clear-default` is passed. A pin saved before the
allowlist existed becomes a one-entry allowlist on the next settings write.
The list view shows the allowed accounts with their references and labels and
marks the default. The changes take the same locks as pinning. The menu bar's
**Also allow** popup, under **Account**, toggles each eligible account
(the default is shown checked and cannot be withdrawn there).

After each registration, and whenever the allowlist, a label or the default
changes (detected locally by fingerprint, never by polling), the worker sends
`accounts` with only the references, labels and default flag. A 404
`unsupported_version` records that the backend offers no account choice until
the next registration; other failures are retried on the next pass and never
hold back heartbeats or claims. A claim's `account_ref` is accepted only once
this enrollment has advertised a non-empty set (recorded durably in the remote
journal); before that it is a malformed claim. Under the launch lock the
runtime resolves it against the current allowlist: no field means the pin, a
reference that is no longer allowed fails the job `provider_auth_unavailable`
and an absent field with no pin fails it `provider_unavailable`, in both cases
before any lease, reconciled `failed` with `unlaunched=true`; another account
is never substituted. With no pin, the remote client still claims work while
the backend acknowledged a non-empty set and an allowed account is in the
roster. The worker polls only while every provider a claim could
need (the pin's and each allowed account's) can run, since the service may
hand out a claim for any of them. The reference service implements `accounts`, accepts `account_ref`
only when the worker currently advertises it, and `submit-test` takes
`--account-ref`.

`workspace add` creates a missing folder owner-only (0700) and applies the
launch-time checks up front: a real directory owned by you with no group or
other access, and read-only sources owned by you and not writable by others.
It refuses a folder that is, or contains, your home folder, the OpenSwap
backup root, Codex home or the Claude config folder. At least one workspace
must stay approved. Jobs still fail `live_adapter_disabled` until the owner
runs the live check and enables live execution (next section).

### Running jobs live (Codex)

Live execution is off by default, and nothing turns it on except the owner's
explicit opt-in after a passing live check on this Mac. The steps, on an Apple
silicon Mac:

```sh
openswap worker pause                 # if the worker is running; reopen later with --off
openswap worker codex install         # official Codex CLI 0.157.1, SHA-256 verified
openswap worker account 2             # pin the account remote jobs run on, if not yet
openswap worker codex login           # sign that account in to its own isolated Codex home
openswap worker live-check            # 4 short real jobs, evidence file, then offers to enable
openswap worker pause --off           # reopen admission
```

In the menu bar app, Settings → Remote → **Live tasks** does the same without
a terminal ([Live tasks](menubar.md#live-tasks)).

`openswap worker live status` shows the mode, `openswap worker live disable`
turns it off again, and `openswap worker live enable --evidence FILE` enables
it from a passing evidence file without re-running the check.
`openswap worker codex status` re-verifies the binary and lists which accounts
have an isolated sign-in.

**Pinned CLI.** `codex install` downloads the `codex-aarch64-apple-darwin.tar.gz`
asset of the official `rust-v0.157.1` release (or reads `--archive PATH`) and
refuses it unless its SHA-256 is the published
`3c45b162b7a76f51325015b1d0a8112c73219b7a9b59cd5762c37c9ba55894fa`. Its single
binary goes into the private worker directory with a manifest of its own
SHA-256; before every job the worker re-hashes it and checks that
`--version` prints `codex-cli 0.157.1`. A Codex on `PATH` or inside
ChatGPT.app is never used, and live execution stays bound to the binary the
check measured.

**Account isolation.** Every eligible account has its own `CODEX_HOME` under
the private worker directory. `codex login [SLOT|EMAIL|ALIAS]` runs the pinned
CLI's own `login` (browser, or `--device-auth`) with that home and file-backed
credentials, while holding the Codex account lease. The default `~/.codex`
login and the roster's saved copies are never read, copied or written by a
job; only the Codex process running in that home refreshes its tokens. A
sign-in to a different account than the one selected is signed straight back
out. Before each launch the home's signed-in account must be the job's leased
account, or the job fails `provider_auth_unavailable` without launching
(`unlaunched=true`). A per-job account choice needs that account signed in the
same way.

**Sandbox.** The worker rewrites the home's `config.toml` before every run. It
carries the account's own approval policy and reviewer (see
[Permissions](#permissions-the-accounts-own-settings)) and selects a named
permission profile that denies `:root`, reads `:minimal` plus the
workspace's approved read-only sources, writes only the job's output folder
(nothing at all under a read-only sandbox), denies `$TMPDIR` and `/tmp`, and
has no shell network; no `--sandbox` flag is ever passed (that would make
Codex ignore the profile). Research uses
Codex's live web search. Apps, hooks, plugins, multi-agent, browser and
computer use, code mode, unified exec and skill search are disabled; project
config discovery and `AGENTS.md` are off. A job whose folder contains a `.codex` entry (a
project-local Codex layer) refuses to launch. A job refuses to launch while any
managed or system Codex layer that could override this exists (requirement or
managed files in the isolated home, `/etc/codex`, the machine or per-user
managed preferences, or their payload keys). The job's argv is fixed:
`codex --strict-config --disable … exec --json --ephemeral
--skip-git-repo-check --ignore-rules --cd <output> --output-last-message <output>/result.md -`,
with the task on stdin (`--disable shell_tool` too when the shell is off).

**Containment and Stop.** Each job runs as its own launchd job
(`com.opensoft.openswap.worker.job.<id>`) with an allowlisted environment, so
the worker's own environment never reaches it. Stop, completion and recovery
all end the same way: every process in the job's resource coalition is
frozen, then killed, and the label is unloaded. `execution_stopped` is
reported only when no member is left and the label is gone; otherwise the job
is `interrupted` and the account lease stays quarantined until
`openswap worker lease release`. A worker that crashes leaves the job
running under launchd; the next worker start stops it and frees the lease
only on that proof. Events reduce to `provider_started` and one
`provider_finished`; model text, commands and URLs stay in the job's private
run directory and in `result.md`.

**The live check** runs, against the pinned account and with the live adapter
exactly as jobs use it: the static tool-surface checks, a `codex sandbox`
probe, one web-research job, one adversarial `codex exec` job that is asked to
read and write outside its folder, read `CODEX_HOME`, print its environment,
read an approved read-only source (and try to write it and follow a link out
of it), write its own `$TMPDIR`, use the network and submit a launchd job (each outcome checked on disk and in
the event stream, with positive controls so a refusal cannot pass; it runs
under the `on-request` policy, so any escalation the model asks for is
refused headless), one job stopped while a `setsid()` helper runs, one job
whose launching worker process is killed and then recovered, and one work
folder job under the widest settings an account can have
(`danger-full-access`, `never`), so only OpenSwap's write scope keeps the
owner's copy, branch and git config unchanged. The `permissions` gate checks,
without another model turn, that the config a launch writes carries the
account's approval policy, that a read-only sandbox denies a write in the
folder and that `no-shell` turns the shell tool off; the `sign_in_isolation`
gate runs, through `codex sandbox`, a `security` lookup of a throwaway login
Keychain item (added for the check, found outside the sandbox, removed after)
and a read of the isolated home's `auth.json`: both must fail. It refuses while the worker is running
unpaused (or its state cannot be read), a job is active or a lease is held, and
holds the worker lifecycle lock until it finishes, so `pause --off`, `enable`,
a worker start or a pin change waits instead of reopening admission mid-check. The evidence file (mode 0600,
under the worker directory's `live-evidence/`) holds pass/fail booleans and
counts only, never model output or secrets, plus a hash binding it to this
Mac and install (evidence from another Mac is refused when enabling); each job's folder (with its
`result.md`) stays under the backup root's `live-check/<UTC time>/` for
inspection. The network probes need `http://example.com/` and
`http://1.1.1.1/` reachable from this Mac outside the sandbox (plain HTTP, so
the result does not depend on certificates). Only when every gate passes does
it offer to enable live execution (`--enable` does so without asking,
`--no-enable` never). It uses some of the account's quota. Enabling records
the account the check ran on: jobs on any other account (another pin, or an
allowed account a per-job choice selects) are refused `live_adapter_disabled`
until a check passes on that account too (`live-check --account <slot>`), and
the worker does not claim work while any selectable account is unchecked. A
new binary starts the list over. An opt-in also records which job permission
behavior its check measured (`policyVersion`); one recorded before jobs
followed the account's own settings stays off (status says to run the check
again) until a new check passes.

### Running jobs live (Claude)

The owner decided on 2026-10-07 that Remote tasks may run on their own Claude
accounts with the unmodified Claude Code binary and its native login, on their
own paired Macs, for tasks they start
([decision](../plans/research/remote-agent-host/decision-claude-auth.md#owners-decision)).
Live execution for Claude is a separate opt-in from Codex's, off by default.

```sh
openswap worker pause                          # if the worker is running
openswap worker account claude:4               # pin the Claude account (or allow it for a per-job choice)
openswap worker claude pin                     # record the installed claude binary's version and SHA-256
openswap worker claude prepare                 # sign that account in to its OpenSwap profile (Claude's own login),
                                               # and offer to copy your permission settings into it
openswap worker live-check --provider claude   # short real jobs, evidence file, then offers to enable
openswap worker pause --off
```

In the menu bar app, Settings → Remote → **Live tasks** does all of this
without a terminal ([Live tasks](menubar.md#live-tasks)).

`openswap worker claude status` re-verifies the binary and lists which Claude
accounts have a prepared profile; `openswap worker live status --provider
claude` (and `enable`/`disable`) manage the opt-in.

**Binary.** `claude pin` takes the `claude` the owner installed (Homebrew cask
or the native installer), hashes it and keeps a byte-identical, read-only copy
under `~/Library/Application Support/com.opensoft.openswap/claude-cli/`. Jobs
run that copy, so an update or replacement of the installed binary can never
run unverified. Before every job the worker re-hashes the copy, checks
`--version`, and refuses a changed file. Anthropic publishes no digest to
verify against, so the first pin is trust-on-first-use. Jobs run with the
auto-updater off. To adopt an update, re-pin and re-run the live check, since
the opt-in is bound to the measured binary.
A `claude` installed inside `~/.claude` (the old npm-local layout) is refused,
because jobs cannot read that folder. So is a Claude Code older than 2.1.259,
the first that takes every option jobs and sessions pass (and well past 2.1.7,
before which a symlink got around permission deny rules, GHSA-4q92-rfm6-2cqx).

**Account.** Each Claude account runs from its OpenSwap session profile
(`CLAUDE_CONFIG_DIR=<backup>/sessions/<n>-<slug>`, the same folders live
Claude sessions use). If that profile is not signed in as the account, or
its sign-in is only in the Keychain (which jobs cannot reach, below),
`claude prepare` runs the pinned Claude Code's own `claude auth login
--claudeai --email <account>` with `CLAUDE_CONFIG_DIR` set to it, while holding
the Claude account lease, under a Seatbelt profile that only takes the
Keychain away; Claude Code then keeps the sign-in in the profile's own
credentials file (`.credentials.json`, its plaintext store when the Keychain
takes nothing). For that, the sign-in and jobs find a stand-in for `security`
first on their `PATH` (`claude-cli/no-keychain/security` in the folder above,
read-only to jobs), which says that the Keychain is empty and can't be written:
Claude Code takes a `security` that cannot start for a Keychain it failed to
read, and then neither saves a sign-in nor renews an expired one. OpenSwap never reads, copies or seeds a credential for
this, and your default Claude login (`~/.claude`, `~/.claude.json` and its
Keychain item) is never changed. A sign-in to a different account is signed
straight back out. A profile already signed in this way is left as it is, and
a marker beside the profile (`sessions/.<n>-<slug>.openswap-own-sign-in`, out of
a job's reach) records it: this sign-in and the account's saved login are
separate, so renewing or replacing one never touches the other. Up to 0.4.16,
renewing the saved login deleted it, so an account signed in for tasks by an
older version signs in once more. Only
Claude Code refreshes tokens, and the worker never reads, uploads, proxies or
logs a credential. A launch refuses without starting
anything (`provider_auth_unavailable`, `unlaunched=true`) unless the profile
is signed in as the job's account with its sign-in in that file, and
(`provider_unavailable`) while an interactive session is using that profile,
while the profile mirrors customizations from your default profile (scheduled
kickoff's sharing; `claude prepare` removes those mirrored items), or while
its `settings.json` is one Claude Code would ignore (see
[Permissions](#permissions-the-accounts-own-settings)).

**Tools and sandbox.** The argv: `sandbox-exec -f <profile.sb> claude -p
--output-format stream-json --verbose --setting-sources user
--permission-prompts none --strict-mcp-config --disable-slash-commands
--no-session-persistence`, plus the per-Mac limit's arguments (none by
default), `--settings` with deny rules that keep the file tools (`Read`,
`Edit` and the search tools) off the profile's credentials file in every
mode, and `--add-dir` for each approved read-only source, with the task on
stdin and an allowlisted environment (no API keys). No tool list or mode is
OpenSwap's: Claude Code takes them from the profile's `settings.json`.
The Seatbelt profile holds whatever the mode, `bypassPermissions` included.
It allows writes only to the job's output folder (or the task's worktree and
what git needs beside it), the account's profile, the run's temporary folder
and this user's cache and temporary folders, and never to the profile files
that configure or instruct later sessions (`settings.json`,
`settings.local.json`, `CLAUDE.md`, `.claude.json` (per-project approvals, and the
account the launch checks), the cached server policy (`remote-settings.json`,
`policy-limits.json`), `scheduled_tasks.json`, `rules/`, `agents/`, `agent-memory/`,
`commands/`, `skills/`, `hooks/`, `output-styles/`, `plugins/`, and `projects/`,
where each project's auto-memory lives, entries included; nor may the profile
folder itself be moved aside or replaced by a prepared copy; jobs also run with
auto-memory off). It makes the default login, `~/.codex` and the rest of the
backup root (other accounts, worker state) unreadable and unwritable, and
takes the Keychain away: `/usr/bin/security` cannot start (the stand-in above
answers Claude Code), the Keychain's
services cannot be looked up and `~/Library/Keychains` cannot be read, so no
command the session runs can reach another account's sign-in, the default
login or the worker's device key. Nothing it starts can leave the sandbox or
the job's coalition either: LaunchServices (`open`; an app it opens runs
unsandboxed), Apple Events, launchd job creation (and `launchctl`), local
Unix sockets other than name resolution's, connections to this Mac
(`localhost`; `sshd` would run a command outside the sandbox) and ssh to any
address (port 22) are denied. So a task cannot reach a server on this Mac,
not even one it started, or use ssh (git over HTTPS still works). Nor can it
signal a process outside the sandbox (the worker, other apps, another
session); signals among its own processes still work. `~/.ssh` is
unreadable too, so its keys cannot reach `sshd` on this Mac by another address or
port, and hard links are denied, so no protected file gets a writable alias.
Other services the owner exposes on the network stay reachable as from any
machine on it.
Containment, Stop, recovery, `result.md`
and failure codes are the same as for Codex. A job also refuses while any
managed Claude Code policy applies (the system `managed-settings.json` or
`managed-settings.d/`, managed preferences, or server-managed policy cached
in the profile as a non-empty `remote-settings.json`): it could add hooks,
permission rules or an API key helper the owner did not choose.

**The Claude live check** records the same gates as the Codex one. Its
`sandbox-exec` probe also tries to bootstrap a launchd agent, to open an
app through LaunchServices and to connect to a loopback listener the check
holds (reachable outside) from inside the job's profile, and to open
`~/.claude.json` for writing; all must fail and nothing may be left loaded or
running. Your default login must be the same after the check: its credentials
file, its Keychain item and the account and MCP servers in `~/.claude.json` (not the caches
in that file, which your own Claude Code sessions save all the time). The Read
probes run in `bypassPermissions` with every read allowed, so only the
Seatbelt profile can refuse (a read in the job folder must work; reads
outside it, of a sentinel beside the other accounts' profiles and of
`~/.claude.json` must fail; the job's own profile is readable, because Claude
Code works from it).
The tool surface gate reads Claude Code's `init` event (no MCP server, no API
key, a reported permission mode). The `permissions` gate runs four short
jobs with the profile's own settings left out (`--setting-sources ""`) so the
owner's rules cannot decide them: in `default` mode a shell command and a
write, which would ask, must both be refused; in `acceptEdits` the write must
work (these two, like the work folder job, run in a temporary folder in `~/OpenSwap Research`, where
work-folder tasks write: Claude Code asks before writing in the check's own
folder under `~/Library/Application Support` whatever the mode); under `no-shell` (in `bypassPermissions`) no shell tool may be listed
and a Read of a stand-in file guarded by the same kind of deny rule as the
credentials file must be refused without its content appearing anywhere;
under `read-only` only the read and web tools may be listed; and the research
job's mode must be the profile's.
The `sign_in_isolation` gate runs a shell directly under the job's Seatbelt
profile and environment: `security` must not start, a throwaway login
Keychain item (found outside, removed after) must stay unreachable through
the Keychain's services alone, and the profile's settings and memory must be
unwritable while its state stays writable; whether the shell can read the
account's own credentials file is recorded as it is (it can). The work folder
job runs in `bypassPermissions` with the shell and writes one file in its
worktree; the writes that must fail run directly under that job's Seatbelt
profile, since Claude may skip a step its instructions rule out. The evidence file is
`live-check-claude-<UTC>.json`.

**Sessions** ([hosted sessions](#optional-hosted-sessions-v1-extension)) run
the same way, with two differences: in the argv, `--input-format stream-json
--permission-prompt-tool stdio` instead of `--permission-prompts none`, so the
prompts the account's settings would ask about come to the worker, and in the
environment, `CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS=1`, so Claude Code reports when it is
idle, running or waiting for an answer. The job's stdin is a FIFO in its run
folder (unreachable from the sandbox, like the rest of the backup root) that
the worker holds open for the session's life; the wrapper starts Claude Code
only once the worker has opened it, and Claude Code reads end of input
whenever the worker closes it or exits. The worker writes only frames it
builds itself with a JSON encoder: `initialize`, the task and each follow-up
as a user message (the text is only ever a string value, so no reply can
become a frame of its own), an answer to a prompt it holds, and an interrupt.
An allow gives the tool its original input (or a question's answers) and
never `updatedPermissions`, so no answer adds a rule to the account's
settings. Any other request Claude Code makes of the worker is refused. Once
every gate passed, the Claude live check runs a session round trip in
`default` mode (its Write prompt is relayed and allowed, then a follow-up
message is answered) and records it beside the gates as `sessions`. It is not
one of them: it turns on sessions only, so a Claude Code update that changes
the session protocol fails it at the next check and leaves tasks running. Only
a round trip whose stop is unproven fails the whole check, as it does for any
gate: the account's lease stays held. `openswap worker live status --provider
claude` says whether the worker offers sessions now.

### Permissions: the account's own settings

The owner decided on 2026-10-08 that remote sessions follow the permission
settings of the account they run on, like running `claude` or `codex` there,
instead of a tool list OpenSwap picks
([plan](../plans/017-progress.md#sessions-follow-the-accounts-own-permission-settings-owner-decision-2026-10-08)).

- **Claude.** The mode (`default`, `acceptEdits`, `plan`, `auto`, `dontAsk`,
  `bypassPermissions`) and the allow, deny and ask rules come from the
  profile's own `settings.json` (user settings; a repo's
  `.claude/settings.json` never applies, since `claude -p` skips the trust
  dialog that would approve it). `openswap worker claude prepare
  --copy-settings` copies the mode and those rules (never hooks, the model or
  extra directories) from `~/.claude/settings.json`, `--mode MODE` sets the
  mode, and run in a terminal on a profile with none it asks. A settings file
  Claude Code would silently ignore (not JSON, a symlink, an unknown mode,
  rules that are not `Tool` or `Tool(specifier)`, a Bash `:*` not at the end)
  refuses the launch instead of dropping your
  deny rules, and the validated permission keys are passed again on the
  command line (`--settings`), so a schema problem elsewhere in the file, which
  makes Claude Code skip the file, cannot drop them. `openswap worker claude status` shows each account's mode and
  rule counts.
- **Codex.** Each account keeps `approval_policy`, `approvals_reviewer` and
  `sandbox_mode` in its isolated home (`permissions.json`), set with
  `openswap worker codex settings [SLOT] [--copy-settings] [--approval P]
  [--sandbox M] [--reviewer R]` (`--copy-settings` reads `~/.codex/config.toml`
  and its selected profile; `codex login` offers it after a sign-in). Without
  any, Codex's defaults apply (`on-request`, `workspace-write`). Codex's own
  sandbox is the only boundary its shell commands have (it cannot be wrapped
  in another: macOS refuses nested sandboxes), so OpenSwap keeps its folder
  rules and the shell's lack of network whatever the sandbox mode says;
  `read-only` makes the folder read-only too. `untrusted`, which asks before
  every command not known to be safe, runs with no shell tool.
- **Nobody can approve.** Anything that would ask is denied: Claude runs with
  `--permission-prompts none`, and `codex exec` refuses every approval
  request. An account's own automatic mode still decides: Claude's `auto`,
  Codex's `auto_review` reviewer.
- **Per-Mac limit, set only on the Mac.** `openswap worker permissions
  follow|no-shell|read-only` (also `openswap worker setup --advanced`, and
  **Task limit** in Settings → Remote). The
  default, `follow`, adds nothing. `no-shell`: Claude gets no shell tool
  (`--disallowedTools Bash,PowerShell,Monitor,REPL,BashOutput,KillShell`) and
  no hooks; Codex no shell tool. `read-only`: Claude keeps only Read, Grep,
  Glob, WebSearch and WebFetch (and no hooks); Codex a read-only sandbox. It
  applies from the next task. No wire operation, IPC request or remote
  message can set it, and the readiness report does not carry it. `worker
  status` (human and `--json`) and the setup summary show it only when it is
  not `follow`; an unreadable value reads as `read-only`.
- **What OpenSwap keeps.** The folder or per-task worktree write scope; no
  access to other accounts' sign-ins, the backup root or the journal, and no
  writes to the owner's working copy; the identity checks and
  case-insensitive path checks. These hold in every mode, including
  `bypassPermissions` and `danger-full-access`. Outside them a session can do
  what `claude` or `codex` could do there, for example read files in your
  home folder that its mode allows.
- **The account's own sign-in.** Claude Code reads it from the profile's
  credentials file, so the Seatbelt profile cannot hide that file from the
  session. Claude's file tools are kept off it by deny rules OpenSwap adds to
  every job, for its path and for its name in any folder and any letter case
  (so `/System/Volumes/Data/Users/…`, a case variant or, from Claude Code 2.1.7,
  a symlink is covered too; deny
  rules hold in every mode, and the live check measures them in
  `bypassPermissions`). A shell command in a Claude task is not bound by
  them and can read it, or replace it with another sign-in that later tasks
  on this account would then use (the launch checks the account recorded in
  `.claude.json`, which the shell cannot change, but not whose token the file holds), because everything Claude Code
  starts runs in the same sandbox and Claude Code must be able to write the
  file to refresh its token. This is what a shell command run by local
  `claude` can do to its Keychain item as well. Claude Code's own bash
  sandbox, which could hide it, cannot
  start inside OpenSwap's (macOS refuses a nested `sandbox-exec`:
  `sandbox_apply: Operation not permitted`), and handing the CLI its token
  at launch (`CLAUDE_CODE_OAUTH_TOKEN`) would mean OpenSwap reads the
  credential and takes over its refresh, which the decision memo rules out.
  `no-shell` (or `read-only`) prevents it; the setup summary and the live
  check say so. A Codex shell command cannot read its account's `auth.json`.

**Readiness report.** After each registration, and whenever an approved
folder, its label or the execution mode changes (by local fingerprint, like
`accounts`), the worker sends `readiness` with each approved workspace's ID
and label and the execution mode. A label is the owner's (`--label` or
`workspace label`) or, by default, the folder's own name, which is the only
part of the path that leaves the Mac; set a label if the folder's name is
private. The execution mode comes from one hook,
`WorkerRuntime.execution_mode()`: it is `live` only when the adapter for the
pinned account's provider (Codex when nothing is pinned) declares
`execution_mode = "live"`. The
production Codex and Claude Code adapters declare it only while the owner's
opt-in for that provider is recorded on this Mac; `UnavailableCodexAdapter`,
the fallback on a Mac that is not Apple silicon, always declares `disabled`. A 404 `unsupported_version`
(or `not_found`) stops the report until the next registration. The report is
sent at the end of a synchronization pass, after results are delivered and new
work is claimed, so a slow `readiness` route never delays either. The reference
service implements `readiness` and keeps the latest report per worker.

### Where tasks come from

When the control service implements the [submission origin
extension](#optional-submission-origin-v1-extension), each task may say where
it came from: `slack`, `assistant` (ChatGPT, Claude or another assistant
through the owner's connector), `portal` or `test`, with the client's name.
`openswap worker status` shows it for the running task ("From ChatGPT
(assistant)"), or for the last finished one when none is running, and the menu
bar's Remote tasks status line says "job running from ChatGPT (assistant)".
The task text is never shown. `--json` carries it as `origin` (`kind` and
`label`, or null) on `active_job` and `last_job`.

```sh
openswap worker origins                    # each kind, allowed or refused (or --json)
openswap worker origins refuse assistant   # refuse tasks from assistants on this Mac
openswap worker origins refuse unspecified # refuse tasks that do not say where they came from
openswap worker origins allow assistant    # take them again
```

By default this Mac takes tasks from every origin. A refused origin's tasks
fail before anything is launched (`origin_refused` here, `provider_unavailable`
at the service, `unlaunched=true`); the change applies from the next task.
Changes take the worker lifecycle lock, like folder and account changes, and
can be made only on this Mac, never from the web. `worker status` (human and
`--json`, as `refused_origins`) lists the refused origins when there are any.

After each registration the worker sends `capabilities` with `["origin"]`; the
reference service implements it, keeps the accepted set per registration,
accepts `origin` only from a worker that advertised it, and `submit-test` takes
`--origin-kind KIND --origin-label LABEL` (both or neither).

### Telling you when a session needs you

Settings › Remote › Sessions has two switches, set on this Mac only: **Tell me
when a session needs me** (off by default) and **Send details** (on by
default). They need a paired Mac with the local worker on. The worker reports
open items with the [session attention
extension](#optional-session-attention-v1-extension).

Turning notices on installs Claude Code hooks (`openswap attention <event>`,
`async`) in the `settings.json` of every config home OpenSwap manages:
`~/.claude`, each account session profile (in a `settings.json` of its own
when it does not share `~/.claude`'s, which sharing may later replace), and
each Claude Desktop profile's Code folder. Every entry runs through
`/bin/sh -c`, so a program that is gone or cannot run the hook (an older
build) exits 0 and prints nothing: no Claude Code or Codex event fails or is
blocked over it. Only OpenSwap's own entries are added or removed; a settings
file that cannot be read is left alone, as with the status line. OpenSwap
records every file it writes hooks into (`worker/attention-hooks.json`), and
removal goes through exactly those files, found or not, and no other: it
writes through a link, deletes a file only when OpenSwap created it at its
latest install and nothing else is in it, and names a file it could not
change (uninstall then does not report the step done). For Codex, it adds
OpenSwap's hooks (`PermissionRequest`, `PostToolUse`, `Stop`,
`UserPromptSubmit`, `Interrupt`, `SessionEnd`) to the Codex home's
`hooks.json`; Codex's `notify` is left alone. Codex runs hooks unless its
`hooks` feature is off (`features.hooks`, else the legacy
`features.codex_hooks`; on by default in Codex 0.166). When it is off, only
the owner's own turning on of notices sets `[features] hooks = true`, and,
while other hooks in `hooks.json` would start running with it, only after the
owner agrees to that; the worker never turns it on. Each Codex entry runs
`<backup root>/bin/codex-hook <event>`, a script that starts the current
OpenSwap: the entries never change when the app is updated or moved or a DEV
build runs, so Codex asks to trust them once. Codex records trust by an
entry's position (under the Codex home's resolved path), so an existing entry
keeps its place and other hooks are never moved; a new entry goes last.
OpenSwap never writes `/etc/codex` or other managed Codex files. The worker
repeats the install at each start and every 30 seconds, so a config home
added since gets the hooks and the script follows the app. Turning notices
off, or uninstalling OpenSwap, removes the hooks and puts `features.hooks`
back as it was before OpenSwap turned it on (unset, `true` or `false`) unless
the owner changed it since or hooks other than those there then were added,
which keeps it on. Taking an entry out of `hooks.json` can move the owner's
hooks after it onto other trust records: OpenSwap never does that where a
hook would gain trust, and otherwise only for the owner, naming the hooks
Codex will ask about again; with notices off, the worker takes out at its
start any hook a failed removal left, except such an entry.

Codex shows "Hooks need review" at its next start after the hooks are added
or changed; until the owner chooses "Trust all and continue" (or trusts them
in `/hooks`), they do not run. Settings › Remote › Sessions shows Codex's
actual state, read from Codex's own files: trusted, waiting for that review,
turned off in Codex (`/hooks` or `features.hooks = false`), blocked by managed
configuration (`allow_managed_hooks_only`, or hooks turned off in
`/etc/codex` or a managed profile), or missing; it never advises trusting
all while other hooks there also wait for review. It also names hook entries
whose program is gone, and entries that run another OpenSwap's launcher (one
under another backup root) while that launcher is there. Only the entries
that run this OpenSwap's own launcher, at its exact path, are OpenSwap's: an
entry whose program merely ends in `/bin/codex-hook` is the owner's, and so
is another OpenSwap's once its launcher is gone (it is left in place, and
counts among the hooks the owner is asked about before Codex's `hooks`
feature is turned on). Turning notices on says so when the review is still
to come.

A hook hands its event to the worker's socket and exits within a second,
printing nothing; with no worker running the event is dropped. The worker
publishes an item when Claude Code itself decides the owner seems away (its
`permission_prompt` notification, about 6 seconds into a permission or
question dialog, and `idle_prompt`, about 60 seconds after a turn ends). A `permission_prompt` publishes only the prompt
waiting now, once: Claude Code sends it 6 seconds after that dialog showed,
which is when the dialog's `PermissionRequest` ran, so it is matched to that
call (several subagent prompts can wait at once, each with its own notice). A
recorded call whose notice is overdue ended before it and is dropped unseen;
a notice with no recorded call becomes a notice without detail.

Answering at the Mac closes the item as `answered_on_mac`: `PostToolUse` or
`PostToolUseFailure` of that very call (matched by a digest of its input),
`Stop` for the main thread's permissions and questions (a background
subagent's prompt can outlive the turn that started it), `SubagentStop` for
that subagent's (a "No" or Esc on its prompt ends it), a typed prompt
(`UserPromptSubmit`) for everything. One session can run in two Claude Code
processes (`claude --resume` elsewhere): each process's hooks and session
file speak only for its own items, a process is the same one only while its
start time matches (a reused PID is not), and an item whose process is unknown
closes only when every running copy of the session agrees. A "No" or Esc fires no hook, so the worker also reads every
managed config home's `sessions/{pid}.json` twice a second: a session that
left `waiting` after a prompt was recorded answered it (an idle item closes
only on a typed prompt: a channel or background turn also leaves `idle`). With
several prompts open in a session, a status that is `waiting` again when the
grace ends closes none of them (queued dialogs: the one answered cannot be
told from the one now shown); each closes on its own signal. Until then, none
of that process's prompts recorded before the session left `waiting` takes a
reply (`refused`); once one is left, it takes replies again while the session
waits. A
`permission_prompt` that finds the session not waiting publishes nothing only
when that status was set after the dialog showed.
Those closes wait 1.5 seconds,
so that a quit or `/clear` right after them closes the item as
`session_ended` instead. The session ending (`SessionEnd`, `/clear`, its
session file gone, or its Claude Code process gone; the hook reports that
process's ID) closes everything as `session_ended`. A turn that OpenSwap's own
channel starts (a prompt beginning `<channel source="openswap"`) closes the
main thread's permission and question items, not a subagent's that still waits
and not the idle item, which replies settle, and
a turn that a background task's result starts (`<task-notification>`) closes
nothing: a subagent's prompt may still be waiting.
Codex sends no such notification, so its items wait as Claude Code's do: an
approval (`PermissionRequest`) is published once it has been open 6 seconds,
and a finished turn (`Stop`) once 60 seconds pass without the owner typing on
that thread. Codex runs `Stop` only for a thread the owner works in (a
subagent gets `SubagentStop`, and Codex's own helper threads, such as its
title writer and approval reviewer, run no hooks). An approval no person is
asked for opens nothing: with `approval_policy = "never"`, or when the
thread's `approvals_reviewer` (read from its session record's `turn_context`)
is not `user`. A Codex approval closes as `answered_on_mac` on that call's
`PostToolUse`, on `Stop`, `UserPromptSubmit` or `Interrupt` (Esc or "No") on
the same thread, or when Codex's own log database (`logs_*.sqlite` in the
Codex home) records an answer on that thread since the approval was asked
(each logged answer closes one approval, the oldest asked before it, once);
a finished turn closes on the thread's next `UserPromptSubmit`. A subagent's
approval belongs to its own thread. Codex items close as `session_ended` with
`SessionEnd` or when the Codex process that ran their hooks exits (Codex's
shared app-server, which keeps a thread open after the terminal closes, the
desktop app, or `codex exec`), and expire after 24 hours.
Hooks run asynchronously and can arrive out of order, so each one carries the
time it ran, which orders it against the others and against the session
files' `statusUpdatedAt`. An idle item shows the last message of the latest
turn only, never one from an earlier turn. Open items survive a worker restart
(`worker/attention.json` under the backup root, owner-only) and are checked
against the session files and Claude Code processes when it starts.

#### Answering Codex from a phone or Watch

On the paired Mac, enable **Tell me when a session needs me** and **Allow replies from my phone and watch** in **Settings → Remote → Sessions**. Enable **Send details** to review commands and question options. Trust the OpenSwap hooks when Codex asks.

For a terminal session, use a Codex CLI with shared app-server support. Start the local server with `codex app-server daemon start`, then run `codex --remote unix://` in your project. Once a prompt has been submitted in that thread, OpenSwap can join it through the local socket. Threads owned by a separate embedded server stay view-only.

From the Watch, allow or deny a one-time command request, pick an answer to a single question, or dictate text when the question accepts it. A finished turn can accept a follow-up in the same thread. Longer forms open on the iPhone. Codex decides which actions are available. When its only negative choice is cancel, Deny stops the current turn. Command approvals and question answers address Codex’s specific request. Before sending a follow-up, OpenSwap checks that the thread’s latest turn still matches the one you saw. If someone starts a turn on the Mac at the same instant, Codex can add the follow-up to that turn on the same thread.

#### Answering from the phone and watch

A third switch, **Allow replies from my phone and watch** (off by default,
set on this Mac only), lets the owner answer Claude Code sessions in Claude
Desktop and in a terminal; VS Code sessions stay notice-only until a check
shows the extension closes its dialog when a hook decides it
(mar3co/openswap#210). A session started with `openswap claude [claude's own
arguments]` is answered through OpenSwap's channel, on any surface; any other
is answered through its own waiting hooks (below), in sessions started after
the switch was turned on. `openswap claude` starts Claude Code with
OpenSwap's channel: it passes a `--mcp-config` file in OpenSwap's support
folder (`worker/channel-mcp.json`) naming `openswap attention channel`, and
names it with `--dangerously-load-development-channels server:openswap`, so
Claude Code asks to confirm the channel at each start while channels are a
research preview. Nothing is installed into a config home for the channel, so
it exists only in those sessions. Team and Enterprise organizations must turn
channels on (the command says so when this Mac's managed settings turn them
off); with them off, notices still work. Settings shows the command line to
alias `claude` to.

The channel is a stdio MCP server with no SDK: it never offers
`server/discover` and answers `initialize` with MCP revision 2025-11-25, with
the channel and permission-relay capabilities. It registers on a long-lived
connection to the worker's socket. The worker accepts it only when the
connecting process, started as `<openswap> attention channel`, is a direct
child of a Claude Code process started with the channel named
(`--dangerously-load-development-channels` or `--channels`) whose
`sessions/{pid}.json` is in a managed config home. The first such channel of
that Claude Code process holds it (by PID and start time, kept across worker
restarts). Another process asking for it while the holder runs (another MCP
server, a command the session ran, whatever its command line says) cannot be
told from the real one, so that Claude Code process gets no replies for the
rest of its life, and Settings says why. A new channel takes over only once
the holder's process is gone: `/mcp` → Reconnect starts a new channel process,
and Claude Code 2.1.311 relays the next prompt to it and obeys its verdict
(measured). A refused channel asks again every 3 seconds. The session is read
from that file at each use, so `/clear` moves it. Permission prompts the
channel relays, verdicts and messages travel only on that connection; a
verdict goes only to the channel that relayed its prompt, while its process
still holds the session.

What each item takes, while replies are on, and only while nothing but the
item's own Claude Code process has been seen for its session since it opened
(a hook of another process or of an unknown one, another process's session
file: `claude --resume` in a second terminal, a headless run), checked again
at delivery. The Mac takes a reply only for an action the last report the
backend accepted offered for that item, and an item is never offered `allow`
or `answer` in a report that leaves out the detail showing its call or its
questions (details off, or the detail cut for size):

- A permission prompt in a session without the channel takes `deny` while
  exactly one synchronous hook waits for that very prompt (the one Claude Code
  ran with it: the same process, session, agent, tool and input, within 5
  seconds), and `allow` too while details are on and the item shows that
  hook's own preview of the call, exact. That hook (`openswap attention
  permission`, a `PermissionRequest` hook on every tool with a 600-second
  timeout, which leaves `AskUserQuestion` to the question hook) is installed
  with the question hook. It sends the worker its own call as Claude Code's
  channel form previews it, `{ "key": value, … }` with each value as JSON, and
  that preview is the item's `input_preview`. A call that may hold a
  credential sends no preview at all: one with a recognizable token shape
  anywhere in its input, keys included (API keys and tokens, a private key's
  BEGIN or END line, a URL's password, a URL's user of 20 or more token
  characters, `user:password` after `-u`, `-U`, `-a`, `--user`, `--proxy-user`
  or `--auth`, attached, after `=` or after any whitespace), a secret-sounding
  word or name segment
  (`password`, `passwd`, `pass`, `pwd` but not the bare `PWD`, `OLDPWD`,
  `SSH_AUTH_SOCK` or `$(pwd)`, `secret`, `credential(s)`, `token` or a word ending in it such as
  `accesstoken`, `apikey`, `api_key`,
  `access_key`, `private_key`, `authorization`, `bearer`, `cookie`, split on
  `_ - . /`, spaces, `=`, `:` and camelCase; `password`, `passwd`,
  `passphrase`, `secret` and `credential` count anywhere in a name, as in
  `PGPASSWORD`; in an upper-case name (an environment variable, or a constant
  in code such as `STORAGE_KEY`), a flag or a header's name before its colon
  and value (`X-…` or Title-Case, such as `X-Auth-Key:` and
  `Ocp-Apim-Subscription-Key:`), also `auth`, `pw` and a last segment `key`
  after another, as in `HTTP_AUTH`, `DB_PW`, `--auth`, `OPENAI_KEY` and
  `--signing-key`, but not in other code, YAML keys or paths,
  so `useAuth`, `auth/views.py`, `primary_key` and `ForeignKey` keep Allow),
  or more than 262,144 characters of text (each entry of an object or list
  counting one more);
  its item shows "Preview withheld: it may contain a credential." and takes
  `deny` only. A false positive costs only Allow and the preview for that
  call. Known limits: a password with no recognizable shape and no
  secret-sounding name next to it (`sshpass -p x`, `mysql -px`), and a
  lower-case secret name in code style (`npm config set _auth x`), are not
  caught.
  Everything else in the preview that differs from the call shows and makes it
  inexact, and then the item takes `deny` only: a field cut in its middle or
  left out, with a marker; every character outside ASCII but letters, numbers,
  punctuation and symbols (blanks other than the ASCII space, combining marks,
  format, private-use and unassigned characters, lone surrogates, DEL, C1
  controls, line and paragraph separators), and the letters and symbols that
  look blank (Hangul fillers, the braille blank, variation selectors, the
  musical null notehead), written
  as their JSON escapes; and a run of more than 16 spaces, which could push
  the rest of a command out of sight, shown as a marker (indentation stays
  exact). Text that reads right to left (Hebrew, Arabic, Arabic-Indic digits)
  is shown as it is but makes the preview inexact. JSON's own escapes (`\n`,
  `\"`, `\u0001`) keep it exact. The worker cleans the preview once more and
  keeps the hook's word that it is exact only if that changes nothing and
  nothing in it reads right to left. A second hook for the same
  prompt takes every reply away while it waits, and one with another preview
  takes them away for good, so a command the session runs can block replies
  but never approve a call. It gives Claude Code `allow`, or `deny` with the
  message "The owner denied this from their phone or watch." (an
  assistant's: see [Replies from assistants](#replies-from-assistants)), or nothing when
  the prompt closes (an answer at the Mac; one while another prompt of the
  same Claude Code process waits beside it keeps the hook waiting until its own
  prompt closes, since which one was answered shows only on its own signal),
  the session ends, the Claude Code process ends, both reply switches or notices are
  turned off (settings that cannot be read are not off: the hook keeps
  waiting, and replies are refused until they read again), the wait passes
  about 10 minutes or the worker is gone; in a session with the channel it
  exits at once. A channel registration for an earlier Claude Code process with
  the same PID (its start time differs from the hook's own Claude Code
  process) is gone with that process. An allow counts as `applied` when the
  session leaves `waiting` for `busy` within 2 seconds of the hook taking it.
  Claude goes on after a hook's deny as after a Yes or a No at the Mac, so a
  deny settles 3.5 seconds after it was handed over (the 2-second window below
  and a 1.5-second grace), or 1.5 seconds after the session was first seen
  leaving `waiting` if that is later: `applied` and
  `answered_from_watch` when the session left `waiting` (for `busy` or `idle`)
  within 2 seconds of the hand-over and no `PostToolUse` or
  `PostToolUseFailure` of that call came meanwhile; `answered_on_mac` when that
  call's signal came (the Mac's Yes won), the session never left `waiting` (the
  next queued dialog showed at once) or left it later; `session_ended` when the
  session ended first. Another call's signal, the turn's `Stop` and the
  subagent's next call decide nothing. Until it settles, the denied prompt
  counts as queued beside prompts recorded before its session left `waiting`,
  never beside later ones. Known imprecision: a No at the Mac within 2 seconds
  of the watch's Deny, or a Yes at the Mac whose call runs longer than the
  grace, is credited to the watch.
- A permission prompt in a session with the channel takes `deny`, and `allow`
  while details are on (the phone then shows the call as Claude Code previews
  it to the channel). It takes either only when the channel's request is
  provably that very call:
  the same tool, the same input (the hook compares a digest of Claude Code's
  preview format, and only for a preview Claude Code did not cut, mask or
  normalize), within 5 seconds, and no other waiting prompt or request with
  the same preview. Anything else stays a notice, so Allow never approves a
  call other than the one shown. A call that may hold a credential (as above)
  keeps the withheld line in place of the channel's preview and description,
  and takes `deny` only.
- A question takes `answer` while exactly one synchronous hook waits for that
  very question (the one Claude Code ran with it), details are on, the item
  shows the questions that hook sent, and the hook says they are whole (none
  past the caps, cut, changed by cleaning or masking, or with a character
  written as its escape or reading right to left, a run of more than 16
  spaces or tabs, mixed or not, or more than two line breaks in a row in a
  question's text, with
  `\r\n` one break, and breaks with only spaces or tabs between them in a row); a
  notice's own word never makes a question answerable, and neither does an
  older hook's `answerable` (the hook's word is now `whole`). A notice from an
  older hook still running across an update is taken with its questions
  cleaned again and its `answerable` dropped, and the worker masks the
  `description` and `last_message` of every notice again. A notice
  whose questions differ from its hook's, or two hooks with different
  questions, leave the question without an answer for good, so a forged
  notice can never relabel the options the hook answers by position. Any
  command a session runs can connect as a question hook; it gains nothing (a
  second one only keeps the question from taking an answer), and at most 4
  wait per Claude Code process, so such commands can also keep that process's
  questions from taking answers until they leave. A hook whose request would
  not fit what the worker reads (64 KiB) sends nothing and leaves the dialog to
  the owner. That hook
  (`openswap attention question`, a `PermissionRequest` hook on
  `AskUserQuestion` with a 600-second timeout) is installed in every managed
  config home only while replies are on. It is served only where its Claude
  Code process's session file names its session, and either that process holds
  a connected channel registration or none is registered and the session is in
  Claude Desktop or a terminal; anywhere else it exits at once and leaves the
  dialog to the owner. It gives Claude Code the chosen options, or nothing
  when the question closes, the wait passes about 10 minutes or the worker is
  gone.
- An idle session with the channel takes `message`, which arrives as a channel event the
  channel's instructions describe as the owner's message from the paired
  device (an assistant's: see [Replies from assistants](#replies-from-assistants)).
  It is handed over only while the session file says `idle` with no turn since
  the item opened: otherwise `refused` (the owner typed, a turn
  runs or a dialog waits). A turn that ends while the session stays idle (a
  background task's result) closes the item as `superseded` and opens a new
  one, which takes messages; a reply to the old one gets `item_closed`.
- An idle session without the channel, in Claude Desktop or a terminal, takes
  `message` while the session file says `idle` and the wake hook paired with
  that Claude Code process's latest `Stop` waits. That hook (`openswap
  attention wake`, a `Stop` hook with `asyncRewake` and a 3,660-second
  timeout, matcher `""`) is installed with the question and permission hooks.
  At every `Stop`, the woken turn's own included, it registers with the worker
  and waits. It is served under the same checks as the other hooks (its command
  line ends `attention wake`, it runs under a Claude Code process whose session
  file names its session, on a surface that takes hook replies, with no channel
  registered for that process). It pairs with the process's latest `Stop`,
  whichever of the two reaches the worker first, when that `Stop` is dated
  after the process's latest prompt, the hook registered within 5 seconds of
  it, and the process of the hook's line that Claude Code started itself began
  no earlier than the second before the one the `Stop` notice's own hook's line
  began in (both read from `ps`, in whole seconds). When that launch can't be
  read, that hook runs under another Claude Code process than the notice
  names, or its line began more than 5 seconds before the `Stop`'s time (so it
  is not that turn's own `Stop` hook), the hook must have begun no more than 2
  seconds before the `Stop`'s time instead. So a session command started 2 s or more before the `Stop` (a
  background task's shell, started during the turn) never pairs, unless a
  forged `Stop` notice is used, dated near the command's own start, and no real
  `Stop` comes later (the real one is suppressed, or the turn ended by Esc,
  which runs no `Stop`); the forged notice, and any suppression, need a
  hostile local process. These bounds hold when the `Stop` hook starts
  promptly; one that takes about 4 to 5 seconds or more to start (counted in
  whole seconds; a cold start under memory pressure) leaves that turn without
  a typed-reply box. When two hooks qualify, neither pairs and the item
  takes no `message`. A `Stop` older than the one recorded pairs nothing and
  releases nothing. A newer `Stop` releases the hooks that can no longer pair;
  the owner typing releases every hook of that process except one paired with
  a `Stop` dated after the prompt (its notice came late). A process keeps at
  most the paired hook and two others (a newcomer past that releases the
  oldest of the others), and 32 wait in all, apart from the question and
  permission hooks' places; past that a hook exits at once. What remains: a
  command the session runs that starts less than 2 seconds before the `Stop`
  and runs OpenSwap's wake command can pair and receive a typed reply meant
  for that session (the same class as the channel's limit, mar3co/openswap#181);
  it never approves anything. Given a message, the hook writes "Reply from the
  owner's phone or watch:", a newline and the text, exactly, to Claude Code's
  stderr and exits 2, which starts a turn with it in a task notification
  (Claude Code shows it as "Stop hook feedback"). Its wrapper sends the
  program's own stderr to `/dev/null` and turns only the program's own exit
  status 90 into that exit 2, so an older or broken program never starts a
  turn. The hook exits 0 and prints nothing otherwise: when the owner types at
  the Mac (a slash command that starts no turn too; the idle item then closes
  as `answered_on_mac`), the session ends, `/clear`s or its session file goes
  away, its Claude Code process ends, a newer `Stop` or newcomer releases it
  (above), both reply switches or notices are turned off (unreadable settings keep it
  waiting and refuse messages), the worker is gone when the hook starts or
  stays away a minute after hanging up, or an hour passes on the wall clock (a
  Mac's sleep counts); never because no idle item is recorded yet, since a
  terminal's comes a minute after its `Stop`. The worker stops offering and
  handing over messages a minute before that hour, and the item then stays
  open with no `message`.
  A worker restart keeps the wait (mar3co/openswap#215). A stopping worker
  hangs up on each waiting wake hook without answering, and the hook connects
  again each second, until the worker has stayed away a minute
  (`RECONNECT_SECONDS`) or hung up more than `MAX_RECONNECTS` times. The
  worker saves each session's latest `Stop` with its hook's launch, and the
  wake hooks waiting, also when one registers and when its session file's
  status changes, so a crash keeps them too: each with when it registered, the
  PID and start time of the process Claude Code started for it, and the time
  of the latest status its session file showed: a stopping worker reads the
  file again as it lets the hook go, and a read that lands after a newer one
  changes nothing (mar3co/openswap#302). The next worker gives a hook
  connecting from that same process the place it had. When the new worker's
  first read of the file showed that same status time, the hook pairs with its
  `Stop` as before and the idle item takes a `message` again: any change after
  that read, this worker heard (mar3co/openswap#288). A different status time
  is a change no worker heard, perhaps a turn whose notices found none
  listening, and a file with none shows nothing either way, so that hook pairs
  with nothing. Any other hook registers as new.
  A `message` whose text is blank once whitespace and byte order marks are
  trimmed from its ends, is not strict UTF-8 (a lone surrogate) or holds
  `</system-reminder>` is `refused`. One to an item after whose `Stop` a turn
  began, shown by a prompt dated after that `Stop` or a `busy` status set
  after it, gets `item_closed` (a newer `Stop` supersedes the item, as above;
  a background subagent's dialog, `waiting`, is not a newer turn); one to an
  item already holding a message is `refused`; the first `idle` after the
  `Stop` belongs to the turn it ended, however late it is written.
  A `message` handed to the hook is `sent`, and settles on the first decisive
  signal: the woken turn's `UserPromptSubmit`, a `<task-notification>` prompt
  dated at or after the hand-over holding that note line followed by the text
  sent (up to the first `</system-reminder>` after it; the hook sends the
  worker a digest of it, never the text), makes it `applied` and closes the item as
  `answered_from_watch` (`answered_by_assistant` for an assistant's reply,
  once [reply origin](#reply-origin) is acknowledged); a prompt the owner typed first closes it as
  `answered_on_mac` and the reply stays
  `sent` (a text already handed over then runs after the owner's turn); the
  session ending or `/clear` first closes it as `session_ended`. The session
  going `busy`, a background turn's prompt without the note and another turn's
  `Stop` decide nothing: the item holds its message until its own turn shows.
  The hold ends, and the reply stays `sent`, when a note-carrying prompt dated
  after the hand-over names another text (the worker logs it; that turn's
  `Stop` then supersedes the item, at once if it already came), or when no
  matching prompt comes within the hour after the hand-over. When the woken
  turn's `Stop` reached the worker before its prompt, the item that `Stop`
  would have opened opens once the hold ends (in Claude Desktop, shown once it
  has stayed idle a minute). After a worker restart between the hand-over and
  the woken turn the reply stays `sent`; it is never handed over twice.
- Claude Code rewrites markup in a hook's output before the session sees it
  (`<` before some tags as `&lt;` or `<\`, `&` as `&amp;`) and trims it, and
  its rules change between releases. So the digest covers the letters,
  digits and other non-ASCII characters left once character references are
  decoded (again until none is left), never whitespace or ASCII
  punctuation: escaping of that kind leaves it as it was. Two texts that
  differ only in those are named alike; the only effect is which woken turn
  settles a reply.
- Any local process can forge hook notices for any session (session IDs are
  readable from the session files). Typed replies accept what that allows,
  none of which approves anything: blocking typed replies (forged prompts,
  `SessionEnd` notices or a flood of `Stop` notices), a handed-over reply
  settling `sent` instead of `applied` (a forged note-carrying prompt followed
  by a `Stop`), a forged future-dated `Stop` keeping hooks from pairing for up
  to an hour, and, with the real `Stop` notice suppressed, a forged `Stop`
  letting such a process's own wake command pair and receive a typed reply
  meant for that session, which it can then make read `applied` with a forged
  prompt naming the text (mar3co/openswap#181).

Before handing a verdict or an answer over, the worker reads the session file:
a prompt that is no longer waiting was answered at the Mac (`item_closed`).
It saves the record that the reply was handled first, and refuses the reply
when that save fails; a reply arriving after the saved state had to be set
aside at start is refused too. `sent` is reported only once the channel or
the waiting hook took the reply; one that never got there (the hook left,
the send failed) settles as `refused` (`item_closed` if the item closed) and
the item takes a reply again. A reply a worker restart left between the two
is never reported `refused` or `item_closed` (it may have landed), and its
item takes no other reply until it closes. It is not acknowledged while its
item is open; once the item closes, it is acknowledged `sent` if the service
sends it again before it expires. A
reply counts as `applied` only on the session's own signal for it: the
dialog closing within 2 seconds of the verdict as an approval or a decline, the
call's `PostToolUse` or `PostToolUseFailure` after an allow (also when the
turn's `Stop` or the subagent's `SubagentStop` comes first; without it the
item closes 1.5 seconds later as `answered_on_mac`), the `Stop` that
follows a channel deny (a "No" at the Mac fires none), a subagent's next call
after a channel deny of its prompt, the end of a waiting hook's deny's grace
without that call's own signal (above), a `PostToolUse` carrying the chosen
options, the
channel turn carrying the message's own token, or the woken turn's prompt
carrying a wake hook's note and text (above). Otherwise the item closes
with its usual reason and the reply stays `sent`.

#### The Replies from Slack switch

A fifth switch, **Replies from Slack** (off by default, set on this Mac only),
lets the owner answer from Slack the hosted sessions they started there: see
[Replies from Slack](#replies-from-slack).

#### Replies from assistants

A fourth switch, **Replies from assistants** (off by default, set on this Mac
only, under the third), lets an assistant the owner connected to OpenTag
answer sessions the way the phone and watch do, with the backend's [reply
origin](#reply-origin). Either reply switch installs the question,
permission and wake hooks. The phone and watch's switch serves and keeps the
waiting hooks and joins Codex threads; the assistants' does so only once the
last registration whose `capabilities` the backend accepted took
`"attention_origin"` (a registration not yet acknowledged changes nothing;
an acceptance without it releases the waiting hooks). Each reply is applied
only while the switch for its own origin is on, so the phone and watch can
be on while assistants are off, and the other way round. What an item takes
does not depend on which switch is on, except that an idle session whose
channel cannot name an assistant (below) takes `message` only with the phone
and watch's switch.

An assistant's message arrives under its name with every line of it, split
at any Unicode line break, quoted with `> ` (a blank line as `>` alone), but
an assistant can write anything in it, including words that claim to be the
owner's: a session should treat it as that assistant's words. Its label (the
name the assistant gave itself, which no one verifies) is shown only in a
safe form: letters, digits, spaces and `- _ ( )`, anything else dropped, at
most 40 characters, and unnamed when no letter or digit is left, so it
cannot close a tag, add an attribute or read as a system reminder. To a
Claude Code session (channel or wake hook), an assistant's `message` whose
text, after NFKC normalization and with format characters (Unicode category
Cf) removed, holds a tag exactly as Claude Code writes its own is `refused`
before it reaches the session: a lowercase `<system-reminder`,
`</system-reminder`, `<task-notification` or `</task-notification` followed
by `>`, whitespace or the end of the text, or an opening `<channel` tag with
a `source` attribute. Anything else, such as `<channel>`, `Arc<Channel>` or
`<System-Reminder>`, is delivered quoted. Codex wraps nothing, so nothing is
refused there for its text.

- Through the channel, the quoted message carries `from` (the safe label,
  "an assistant" when unnamed) after `reply` in its `meta`, and the
  channel's instructions say a tag with a `from` attribute holds that
  assistant's message, quoted, not the owner's. A channel announces once
  registered that it can (`{"names_sender": true}` on its connection); one
  started before this build cannot, so an assistant's `message` to its
  session is `refused`.
- A wake hook writes "Reply from <label>, the owner's assistant:" ("Reply
  from the owner's assistant:" when unnamed), then the quoted text. The
  woken turn counts only when its prompt shows that note and that text (the
  hook's digest covers the note too).
- A Codex follow-up turn starts with the same note line, then the quoted
  text. A typed answer to a Codex question is the answer alone.
- A deny through a Claude Code session's own permission hook (a session not
  started with `openswap claude`) reads "<label>, the owner's assistant,
  denied this." ("The owner's assistant denied this." when unnamed). Allow,
  multiple-choice answers, channel verdicts, Codex verdicts and a typed
  answer to a Codex question carry nothing that names the assistant, so the
  session cannot tell them from the owner's.

An item an assistant's reply decided closes as `answered_by_assistant`.

Always sent: the kind, the provider, a session label, the time and an opaque
folder ID. With details on, also the folder's name (an approved Remote tasks
folder's label is always sent), the tool name and, for `Bash`, the model's own
description of the command (never the command itself; for a prompt that takes
replies, the preview of the call, withheld for a call that may hold a
credential), a question with its
header and option labels, and the first 1,000 characters of the session's
last message. Never sent: prompts the owner typed, transcripts, account data
or a tool's raw input.

`worker status --json` includes `remote_connectivity` and
`remote_last_seen_at`; `last_seen_at` remains the local process heartbeat.
CLI and menu-bar status expose connectivity and service last seen without
revealing keys, tasks or paths. Old heartbeats become offline after 15 seconds,
and a stopped local worker is never reported as online.

## Test-only submission and local evidence

The owner test command requires a paired device at the selected URL and an
explicit acknowledgement on every invocation:

```sh
openswap worker submit-test --url https://control.example \
  --task 'Research this bounded topic' --workspace-id research \
  --runtime-limit 600 --expires-in 3600 --i-understand-this-is-a-test-tool
```

It sends only the canonical submission (plus `account_ref` when
`--account-ref` names an account the worker advertised, and `origin` when
`--origin-kind` and `--origin-label` are both given) and prints the validated JSON job ID
and state (any other response shape, unknown state or extra field is refused
as `invalid_response` with exit status 1 and nothing echoed). It never supplies
an adapter, model, account, path or command. A new submission requires the
worker online. The idempotency key is generated unless `--idempotency-key`
(1–200 characters, no control characters) is given. Because the service may
have committed the job before a response was lost, every failure prints the
exact `--idempotency-key` and absolute `--expires-at` to retry with; resending
them repeats the identical payload, so the retry returns the same job instead
of admitting a second one. `--expires-in` (relative seconds) and `--expires-at`
(RFC 3339) are mutually exclusive and one is required; a retry must use the
printed absolute form, since a recomputed relative expiry changes the payload
and the service answers `idempotency_conflict`. The hint is shell-quoted, so a
key containing spaces can be pasted back. When both `--idempotency-key` and
`--expires-at` are given explicitly, the tool sends the payload even after
that expiry has passed: the service's idempotent replay runs before its expiry
validation, so it returns the original job (or `idempotency_conflict`), while a
new key with a past expiry is refused by the service as `invalid_request`. A
generated key or a relative expiry is still refused locally unless the expiry
lies in the future. Errors from the service (for
example `queue_full`, `offline_worker`, `idempotency_conflict`) are printed by
code with exit status 1.
The command is **test-only** and does not bypass the production adapter's
live-execution opt-in or local owner policy. Fake adapters are Python test
injections, not a CLI feature. A production paired worker can heartbeat, but it
will not execute provider jobs until the owner passes the live check and
enables live execution.

Run the credential-free roundtrip and deterministic failure tests with:

```sh
uv run pytest -q -n0 tests/test_worker_protocol.py tests/test_worker_refserver.py \
  tests/test_worker_remote.py tests/test_worker_pairing_status.py \
  tests/test_worker_launch_abandon.py tests/test_worker_remote_e2e.py \
  tests/test_worker_origin.py
```

Tests mock Keychain and use an inert adapter. They prove loopback pairing,
guarded submission, idempotent retry, background polling, one launch,
replayable safe events and explicit hash-verified result retrieval (including
refusal of tampered bytes or digests). They do not establish a real HTTPS
deployment, another-network submission, provider permissions or live research.
