"""Version-one wire types and strict validation; no provider execution details."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import base64
import hashlib
import ipaddress
import math
import re
import unicodedata
from urllib.parse import urlsplit

from openswap.reset_events import EVENT_TYPES, WINDOWS
from openswap.worker.models import (
    MAX_JOB_RUNTIME_SECONDS, ORIGIN_KINDS, SESSION_MODE, JobSubmission, JobState, Origin, SafeEvent, SafeEventKind,
)
from openswap.worker.journal import validate_event_fields

VERSION = 1
MAX_BODY = 1_500_000
MAX_ARTIFACT = 1_048_576
MAX_ARTIFACTS = 8
HEARTBEAT_SECONDS = 5
MISSED_HEARTBEATS = 3
LEASE_SECONDS = 20
DEVICE_TTL_SECONDS = 30 * 86400
TERMINAL = frozenset({"succeeded", "failed", "cancelled", "interrupted", "expired"})


class ProtocolError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def fields(value: object, required: set[str], optional: set[str] = frozenset()) -> dict:
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - optional:
        raise ProtocolError("invalid_request")
    return value


def text(value: object, limit: int = 200, *, allow_multiline: bool = False) -> str:
    """Bounded non-empty string; control characters are refused except newline/CR/tab when multiline."""
    if not isinstance(value, str) or not value or len(value) > limit or any(
            ord(c) < 32 and not (allow_multiline and c in "\n\r\t") for c in value):
        raise ProtocolError("invalid_request")
    return value


def integer(value: object, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum or value > 2**53 - 1:
        raise ProtocolError("invalid_request")
    return value


# Fractions are capped at microseconds: longer ones would be truncated silently
# and two distinct expiries could canonicalize to one idempotent payload.
# Seconds are 00-59: RFC 3339 leap seconds (":60") are excluded from the wire
# grammar because they cannot be represented as a datetime instant. Offset
# hours use the same 00-23 range as the time of day.
_RFC3339 = re.compile(r"\d{4}-\d{2}-\d{2}[Tt]([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d{1,6})?([Zz]|[+-]([01]\d|2[0-3]):[0-5]\d)")


def timestamp(value: object) -> datetime:
    """Strict RFC 3339 date-time with an explicit offset: no space separator, basic format, week dates
    or more than six fractional digits."""
    raw = text(value, 64)
    if not _RFC3339.fullmatch(raw):
        raise ProtocolError("invalid_request")
    try:
        parsed = datetime.fromisoformat(raw[:10] + "T" + raw[11:].upper().replace("Z", "+00:00"))
        # Instants whose UTC form leaves the representable range (year 1 or
        # 9999 at an extreme offset) are wire errors, not internal ones.
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ProtocolError("invalid_request") from None


def stamp(value: datetime) -> str:
    """Wire form of a timestamp: UTC with the `Z` designator, matching models._iso."""
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def validate_url(url: object) -> str:
    """Only literal loopback addresses/localhost permit HTTP; never follow redirects.

    Returns the normalized origin (lowercase scheme and host, no trailing slash). Non-strings,
    whitespace, control characters, `?` and `#` are refused even when empty.
    """
    try:
        if (not isinstance(url, str) or not url or len(url) > 2048 or "?" in url or "#" in url
                or any(c.isspace() or ord(c) < 32 for c in url)):
            raise ValueError
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
        loopback = host == "localhost"
        if host and not loopback:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                pass
        if (not host or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or parts.path not in ("", "/")
                or parts.scheme not in ("http", "https")
                or (parts.scheme == "http" and not loopback)
                or (port is not None and port == 0)):
            raise ValueError
        # Hostnames are case-insensitive and a default port is implied: one origin
        # must hash to one enrollment.
        scheme, netloc = parts.scheme.lower(), parts.netloc.lower()
        if port == {"http": 80, "https": 443}[scheme] or (port is None and netloc.endswith(":")):
            netloc = netloc.rsplit(":", 1)[0]
        return parts._replace(scheme=scheme, netloc=netloc).geturl().rstrip("/")
    except (TypeError, ValueError):
        raise ProtocolError("https_required") from None


def runtime_limit(value: object) -> int | float:
    """Normalize the runtime limit so 600 and 600.0 share one canonical wire form.

    The documented bound (finite, greater than zero, at most 14,400 s) is
    enforced here, before model construction, so an oversized integer cannot
    overflow the model's float check.
    """
    if type(value) not in (int, float) or (isinstance(value, float) and not math.isfinite(value)):
        raise ProtocolError("invalid_request")
    if not 0 < value <= MAX_JOB_RUNTIME_SECONDS:
        raise ProtocolError("invalid_request")
    return int(value) if isinstance(value, float) and value.is_integer() else value


MAX_ADVERTISED_ACCOUNTS = 20
MAX_ACCOUNT_LABEL = 100


@dataclass(frozen=True)
class Submission:
    worker_id: str
    job: JobSubmission
    # Optional account choice extension: an ``account_ref`` the target worker
    # advertised. Accepted only where the caller says the extension applies.
    account_ref: str | None = None
    # Optional submission origin extension: where the job came from. Accepted
    # only where the caller says the worker advertised ``"origin"``.
    origin: Origin | None = None
    # Optional hosted sessions extension: ``"session"``, or None for a task.
    # Accepted only where the caller says the worker advertised ``"hosted_sessions"``.
    mode: str | None = None

    @classmethod
    def from_dict(cls, value: object, *, allow_account_ref: bool = False,
                  allow_origin: bool = False, allow_mode: bool = False) -> Submission:
        optional = (({"account_ref"} if allow_account_ref else set()) | ({"origin"} if allow_origin else set())
                    | ({"mode"} if allow_mode else set()))
        data = fields(value, {"worker_id", "idempotency_key", "provider", "task", "capability_profile",
                              "workspace_id", "expires_at", "runtime_limit_s"}, optional)
        if "mode" in data and data["mode"] != SESSION_MODE:
            raise ProtocolError("invalid_request")
        try:
            job = JobSubmission(text(data["idempotency_key"]), text(data["provider"]),
                                text(data["task"], 32_000, allow_multiline=True), text(data["capability_profile"], 80),
                                text(data["workspace_id"]), timestamp(data["expires_at"]),
                                runtime_limit(data["runtime_limit_s"]))
            account_ref = text(data["account_ref"]) if "account_ref" in data else None
            origin = submission_origin(data["origin"]) if "origin" in data else None
            return cls(text(data["worker_id"]), job, account_ref, origin, data.get("mode"))
        except (ValueError, TypeError):
            raise ProtocolError("invalid_request") from None

    def to_dict(self) -> dict:
        value = {"worker_id": self.worker_id, "idempotency_key": self.job.idempotency_key,
                 "provider": self.job.provider, "task": self.job.task,
                 "capability_profile": self.job.capability_profile, "workspace_id": self.job.workspace_id,
                 "expires_at": stamp(self.job.expires_at), "runtime_limit_s": runtime_limit(self.job.runtime_limit_s)}
        if self.account_ref is not None:
            value["account_ref"] = self.account_ref
        if self.origin is not None:
            value["origin"] = self.origin.to_dict()
        if self.mode is not None:
            value["mode"] = self.mode
        return value


@dataclass(frozen=True)
class Claim:
    job_id: str
    epoch: int
    lease_until: datetime
    submission: Submission

    @classmethod
    def from_dict(cls, value: object, *, allow_account_ref: bool = False, allow_origin: bool = False,
                  allow_mode: bool = False) -> Claim:
        """``allow_account_ref`` only for a worker that advertised accounts, and
        ``allow_origin`` (``allow_mode``) only for one whose current registration
        advertised ``"origin"`` (``"hosted_sessions"``) and the service accepted
        it: any other worker treats a submission carrying such a field as a
        malformed claim."""
        data = fields(value, {"job_id", "epoch", "lease_until", "submission"})
        return cls(text(data["job_id"]), integer(data["epoch"], 1), timestamp(data["lease_until"]),
                   Submission.from_dict(data["submission"], allow_account_ref=allow_account_ref,
                                        allow_origin=allow_origin, allow_mode=allow_mode))

    def to_dict(self) -> dict:
        return {"job_id": self.job_id, "epoch": self.epoch, "lease_until": stamp(self.lease_until),
                "submission": self.submission.to_dict()}


def event_from_dict(value: object) -> SafeEvent:
    data = fields(value, {"job_id", "cursor", "timestamp", "kind", "state", "diagnostic_code", "execution_stopped"})
    try:
        kind = SafeEventKind(data["kind"])
        state = JobState(data["state"]) if data["state"] is not None else None
        code = validate_event_fields(kind=kind, state=state, diagnostic_code=data["diagnostic_code"],
                                     execution_stopped=data["execution_stopped"])
        return SafeEvent(text(data["job_id"]), integer(data["cursor"], 1), timestamp(data["timestamp"]),
                         kind, state, code, data["execution_stopped"])
    except (TypeError, ValueError):
        raise ProtocolError("invalid_request") from None


@dataclass(frozen=True)
class Artifact:
    name: str
    content: bytes

    def to_dict(self) -> dict:
        return {"name": self.name, "size": len(self.content), "sha256": hashlib.sha256(self.content).hexdigest(),
                "content_base64": base64.b64encode(self.content).decode("ascii")}

    @classmethod
    def from_dict(cls, value: object) -> Artifact:
        data = fields(value, {"name", "size", "sha256", "content_base64"})
        name = text(data["name"], 100)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", name) or name in {".", ".."}:
            raise ProtocolError("invalid_request")
        size = integer(data["size"])
        digest = data["sha256"]
        # A malformed digest is a schema error; hash_mismatch is for a well-formed one that differs.
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ProtocolError("invalid_request")
        if size > MAX_ARTIFACT:
            raise ProtocolError("artifact_too_large", 413)
        try:
            encoded = data["content_base64"]
            if not isinstance(encoded, str) or len(encoded) > MAX_BODY:
                raise ValueError
            content = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ProtocolError("invalid_request") from None
        if len(content) > MAX_ARTIFACT:
            raise ProtocolError("artifact_too_large", 413)
        if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
            raise ProtocolError("hash_mismatch")
        return cls(name, content)


@dataclass(frozen=True)
class AdvertisedAccount:
    """One entry of the optional ``accounts`` operation: an opaque reference,
    an owner-chosen label and whether it is the worker's default."""
    account_ref: str
    label: str
    default: bool

    def to_dict(self) -> dict:
        return {"account_ref": self.account_ref, "label": self.label, "default": self.default}


def advertised_accounts(value: object) -> tuple[AdvertisedAccount, ...]:
    """Validate an ``accounts`` array: 0-20 closed entries, unique references, at most one default."""
    if not isinstance(value, list) or len(value) > MAX_ADVERTISED_ACCOUNTS:
        raise ProtocolError("invalid_request")
    entries = []
    for item in value:
        data = fields(item, {"account_ref", "label", "default"})
        if type(data["default"]) is not bool:
            raise ProtocolError("invalid_request")
        label = text(data["label"], MAX_ACCOUNT_LABEL)
        # Labels are owner-facing: refuse every Unicode control character
        # (C0, DEL and C1), not only those below U+0020.
        if any(unicodedata.category(c) == "Cc" for c in label):
            raise ProtocolError("invalid_request")
        entries.append(AdvertisedAccount(text(data["account_ref"]), label, data["default"]))
    if len({entry.account_ref for entry in entries}) != len(entries) or sum(e.default for e in entries) > 1:
        raise ProtocolError("invalid_request")
    return tuple(entries)


# Optional readiness report extension: approved folders and execution mode.
MAX_REPORTED_FOLDERS = 20
MAX_FOLDER_LABEL = 100
EXECUTION_MODES = frozenset({"disabled", "live"})
_FOLDER_ID = re.compile(r"[A-Za-z0-9_.-]{1,200}")


@dataclass(frozen=True)
class ReportedFolder:
    """One entry of the optional ``readiness`` operation: the workspace ID a
    submission names and an owner-chosen label. Never a path."""
    id: str
    label: str

    def to_dict(self) -> dict:
        return {"id": self.id, "label": self.label}


def owner_label(value: object, limit: int) -> str:
    """1..limit characters with no Unicode control character (C0, DEL or C1)."""
    label = text(value, limit)
    if any(unicodedata.category(c) == "Cc" for c in label):
        raise ProtocolError("invalid_request")
    return label


def reported_folders(value: object) -> tuple[ReportedFolder, ...]:
    """Validate a ``readiness`` folder array: 0-20 closed entries with unique IDs."""
    if not isinstance(value, list) or len(value) > MAX_REPORTED_FOLDERS:
        raise ProtocolError("invalid_request")
    entries = []
    for item in value:
        data = fields(item, {"id", "label"})
        if not isinstance(data["id"], str) or not _FOLDER_ID.fullmatch(data["id"]):
            raise ProtocolError("invalid_request")
        entries.append(ReportedFolder(data["id"], owner_label(data["label"], MAX_FOLDER_LABEL)))
    if len({entry.id for entry in entries}) != len(entries):
        raise ProtocolError("invalid_request")
    return tuple(entries)


def execution_mode(value: object) -> str:
    """The reported execution mode: exactly ``"disabled"`` or ``"live"``."""
    if not isinstance(value, str) or value not in EXECUTION_MODES:
        raise ProtocolError("invalid_request")
    return value


# Optional capabilities and submission origin extension.
MAX_FEATURES = 20
_FEATURE = re.compile(r"[a-z0-9_-]{1,64}")
# The features this release defines. A backend answers with the subset it accepts.
FEATURES = frozenset({"origin", "key_rotation", "attention", "attention_origin", "hosted_sessions", "slack_replies",
                      "reset_events", "chat_wakes"})
# Optional key rotation extension: a worker rotates once this little of its key's
# life is left, and after a promotion the old key is still accepted this long.
ROTATE_BEFORE_SECONDS = 7 * 86400
PREVIOUS_KEY_GRACE_SECONDS = 120
ROTATION_INTERVAL_SECONDS = 3600
MAX_ORIGIN_LABEL = 100


def capability_features(value: object) -> tuple[str, ...]:
    """Validate a ``capabilities`` feature array: 0-20 unique strings of 1-64 ``[a-z0-9_-]``.

    Unknown features are valid here; a backend ignores them (it answers with
    the subset it accepts).
    """
    if not isinstance(value, list) or len(value) > MAX_FEATURES:
        raise ProtocolError("invalid_request")
    if not all(isinstance(item, str) and _FEATURE.fullmatch(item) for item in value):
        raise ProtocolError("invalid_request")
    if len(set(value)) != len(value):
        raise ProtocolError("invalid_request")
    return tuple(value)


# Optional reset events extension: an account's usage window is about to reset, say.
MAX_RESET_EVENTS = 20
RESET_EVENT_FIELDS = frozenset({
    "id", "type", "provider", "account_ref", "window", "resets_at", "used_pct", "measured_at", "observed_at"})
_RESET_EVENT_ID = re.compile(r"evt_[0-9a-f]{24}")


def reset_event(value: object) -> dict:
    """A closed reset event object; the account only by its advertised reference."""
    data = fields(value, set(RESET_EVENT_FIELDS))
    if not isinstance(data["id"], str) or not _RESET_EVENT_ID.fullmatch(data["id"]):
        raise ProtocolError("invalid_request")
    for name, allowed in (("type", EVENT_TYPES), ("provider", ("claude", "codex")), ("window", WINDOWS)):
        if data[name] not in allowed:
            raise ProtocolError("invalid_request")
    text(data["account_ref"])
    used = data["used_pct"]
    if type(used) not in (int, float) or not 0 <= used <= 100:
        raise ProtocolError("invalid_request")
    timestamp(data["resets_at"])
    timestamp(data["observed_at"])
    if data["measured_at"] is not None:
        timestamp(data["measured_at"])
    return data


def reset_event_report(value: object) -> list[dict]:
    """The ``events`` of a ``reset_events`` request: 1-20 events."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_RESET_EVENTS:
        raise ProtocolError("invalid_request")
    return [reset_event(item) for item in value]


# Optional chat wakes extension: a Claude chat of the owner's to wake, named on a heartbeat.
MAX_CHAT_WAKES = 5
CHAT_WAKE_OUTCOMES = ("sent", "not_found", "failed")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_CLAUDE_SESSION = re.compile(r"session_[A-Za-z0-9]{1,100}")


def chat_wake(value: object) -> dict:
    """A closed chat wake object. Its ids become command arguments, so nothing else passes."""
    data = fields(value, {"id", "chat_id", "session_id"})
    for name, pattern in (("id", _UUID), ("chat_id", _UUID), ("session_id", _CLAUDE_SESSION)):
        if not isinstance(data[name], str) or not pattern.fullmatch(data[name]):
            raise ProtocolError("invalid_request")
    return data


def chat_wake_result(value: object) -> dict:
    """A ``chat_wake_result`` request: which wake, and what came of it."""
    data = fields(value, {"worker_epoch", "id", "outcome"})
    if not isinstance(data["id"], str) or not _UUID.fullmatch(data["id"]) or data["outcome"] not in CHAT_WAKE_OUTCOMES:
        raise ProtocolError("invalid_request")
    return data


def submission_origin(value: object) -> Origin:
    """A closed ``origin`` object: exactly ``kind`` (a defined kind) and ``label``
    (1-100 characters, no Unicode control character)."""
    data = fields(value, {"kind", "label"})
    if not isinstance(data["kind"], str) or data["kind"] not in ORIGIN_KINDS:
        raise ProtocolError("invalid_request")
    return Origin(data["kind"], owner_label(data["label"], MAX_ORIGIN_LABEL))


# Optional session attention extension: what needs the owner in the Mac's sessions.
MAX_ATTENTION_ITEMS = 50
MAX_ATTENTION_CLOSED = 50
MAX_ATTENTION_ACTIONS = 8
ATTENTION_KINDS = frozenset({"permission", "question", "idle", "finished"})
ATTENTION_PROVIDERS = frozenset({"claude", "codex"})
CLOSE_REASONS = frozenset({"answered_on_mac", "answered_from_watch", "session_ended", "superseded", "expired"})
# With "attention_origin" acknowledged, a close may also say an assistant's reply decided it.
ORIGIN_CLOSE_REASONS = CLOSE_REASONS | {"answered_by_assistant"}
# Character caps of each ``detail`` text field; a question's own caps are below.
DETAIL_CAPS = {"tool_name": 100, "description": 1000, "input_preview": 4000, "last_message": 1000}
MAX_QUESTIONS = 4
MAX_QUESTION = 1000
MAX_QUESTION_HEADER = 100
MAX_OPTIONS = 4
MAX_OPTION = 100
MAX_SESSION_LABEL = 100
_ATTENTION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def attention_id(value: object) -> str:
    if not isinstance(value, str) or not _ATTENTION_ID.fullmatch(value):
        raise ProtocolError("invalid_request")
    return value


def _detail_text(value: object, limit: int) -> str:
    """1..limit characters; newline, CR and tab allowed, no other control character."""
    result = text(value, limit, allow_multiline=True)
    if any(unicodedata.category(c) == "Cc" and c not in "\n\r\t" for c in result):
        raise ProtocolError("invalid_request")
    return result


def attention_detail(value: object) -> dict:
    """A closed ``detail`` object: every field optional, at least one present."""
    data = fields(value, set(), {*DETAIL_CAPS, "questions", "message_ref"})
    if not data:
        raise ProtocolError("invalid_request")
    if "message_ref" in data and ("last_message" not in data or not isinstance(data["message_ref"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", data["message_ref"])):
        raise ProtocolError("invalid_request")
    for name, limit in DETAIL_CAPS.items():
        if name in data:
            (owner_label if name == "tool_name" else _detail_text)(data[name], limit)
    if "questions" in data:
        questions = data["questions"]
        if not isinstance(questions, list) or not 1 <= len(questions) <= MAX_QUESTIONS:
            raise ProtocolError("invalid_request")
        for question in questions:
            entry = fields(question, {"question", "options"}, {"header"})
            _detail_text(entry["question"], MAX_QUESTION)
            if "header" in entry:
                owner_label(entry["header"], MAX_QUESTION_HEADER)
            options = entry["options"]
            if not isinstance(options, list) or len(options) > MAX_OPTIONS:
                raise ProtocolError("invalid_request")
            for option in options:
                owner_label(option, MAX_OPTION)
    return data


def attention_item(value: object) -> dict:
    """One closed entry of the ``attention`` operation's ``items`` (``job_id``: a hosted session's)."""
    data = fields(value, {"id", "kind", "provider", "session_label", "folder_id", "folder_label",
                          "created_at", "actions"}, {"session_id", "detail", "job_id"})
    attention_id(data["id"])
    attention_id(data["folder_id"])
    if "session_id" in data:
        attention_id(data["session_id"])
    if "job_id" in data:
        text(data["job_id"])
    if (not isinstance(data["kind"], str) or data["kind"] not in ATTENTION_KINDS
            or not isinstance(data["provider"], str) or data["provider"] not in ATTENTION_PROVIDERS):
        raise ProtocolError("invalid_request")
    owner_label(data["session_label"], MAX_SESSION_LABEL)
    owner_label(data["folder_label"], MAX_FOLDER_LABEL)
    timestamp(data["created_at"])
    actions = data["actions"]
    if (not isinstance(actions, list) or len(actions) > MAX_ATTENTION_ACTIONS
            or not all(isinstance(a, str) and _FEATURE.fullmatch(a) for a in actions)
            or len(set(actions)) != len(actions)):
        raise ProtocolError("invalid_request")
    if "detail" in data:
        attention_detail(data["detail"])
    return data


def attention_report(value: object, *, origin: bool = False, sessions: bool = False, slack: bool = False) -> dict:
    """Validate an ``attention`` request body (without its ``worker_epoch`` check);
    ``origin`` only for a registration whose "attention_origin" was acknowledged,
    ``sessions`` (an item's ``job_id``) for one whose "hosted_sessions" was, and ``slack``
    (``slack_replies_enabled``) for one whose "slack_replies" was. ``details_enabled``
    is a switch any registration may send, as OpenTag takes it."""
    switches = {"notices_enabled", "replies_enabled", *({"assistant_replies_enabled"} if origin else ()),
                *({"slack_replies_enabled"} if slack else ())}
    data = fields(value, {"worker_epoch", "items", "closed", *switches}, {"details_enabled"})
    if any(type(data[name]) is not bool for name in switches | (data.keys() & {"details_enabled"})):
        raise ProtocolError("invalid_request")
    items, closed = data["items"], data["closed"]
    if not isinstance(items, list) or len(items) > MAX_ATTENTION_ITEMS:
        raise ProtocolError("invalid_request")
    if not isinstance(closed, list) or len(closed) > MAX_ATTENTION_CLOSED:
        raise ProtocolError("invalid_request")
    ids = [attention_item(item)["id"] for item in items]
    if not sessions and any("job_id" in item for item in items):
        raise ProtocolError("invalid_request")
    closed_ids = []
    for entry in closed:
        close = fields(entry, {"id", "reason"})
        closed_ids.append(attention_id(close["id"]))
        if not isinstance(close["reason"], str) or close["reason"] not in (ORIGIN_CLOSE_REASONS if origin
                                                                          else CLOSE_REASONS):
            raise ProtocolError("invalid_request")
    if len(set(ids)) != len(ids) or len(set(closed_ids)) != len(closed_ids) or set(ids) & set(closed_ids):
        raise ProtocolError("invalid_request")
    return data


# Replies to attention items, carried by ``heartbeat``.
MAX_ATTENTION_ACKS = 50
MAX_ATTENTION_REPLIES = 20
MAX_REPLY_TEXT = 1000
# A message the owner typed in Slack, for a registration with "slack_replies" acknowledged.
MAX_SLACK_REPLY_TEXT = 4000
REPLY_ACTIONS = frozenset({"allow", "deny", "answer", "message"})
ACK_OUTCOMES = frozenset({"sent", "applied", "item_closed", "expired", "refused"})


def attention_acks(value: object) -> list[dict]:
    """A heartbeat's ``attention_acks``: 1-50 closed ``{id, outcome}`` objects."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ATTENTION_ACKS:
        raise ProtocolError("invalid_request")
    for entry in value:
        ack = fields(entry, {"id", "outcome"})
        attention_id(ack["id"])
        if not isinstance(ack["outcome"], str) or ack["outcome"] not in ACK_OUTCOMES:
            raise ProtocolError("invalid_request")
    return value


def reply_origin(value: object, *, slack: bool = False) -> dict:
    """A reply's closed ``origin``: ``{"kind": "app"}``, ``{"kind": "assistant",
    "label": ...}`` with the label in the submission origin's grammar, or, for a
    registration whose "slack_replies" was acknowledged, ``{"kind": "slack"}``."""
    kind = value.get("kind") if isinstance(value, dict) else None
    if kind == "app" or (slack and kind == "slack"):
        return fields(value, {"kind"})
    if kind == "assistant":
        data = fields(value, {"kind", "label"})
        owner_label(data["label"], MAX_ORIGIN_LABEL)
        return data
    raise ProtocolError("invalid_request")


def attention_reply(value: object, *, origin: bool = False, slack: bool = False) -> dict:
    """One closed entry of a heartbeat response's ``attention_replies``:
    ``answers`` exactly for ``answer``, ``text`` exactly for ``message``, and
    ``origin`` exactly for a registration whose "attention_origin" was acknowledged
    (from Slack only with ``slack``: "slack_replies" was too)."""
    data = fields(value, {"id", "item_id", "action", "expires_at", *({"origin"} if origin else ())},
                  {"answers", "text"})
    if origin:
        reply_origin(data["origin"], slack=slack)
    attention_id(data["id"])
    attention_id(data["item_id"])
    timestamp(data["expires_at"])
    action = data["action"]
    if not isinstance(action, str) or action not in REPLY_ACTIONS:
        raise ProtocolError("invalid_request")
    if ("answers" in data) != (action == "answer") or ("text" in data) != (action == "message"):
        raise ProtocolError("invalid_request")
    if action == "answer":
        answers = data["answers"]
        if not isinstance(answers, list) or not 1 <= len(answers) <= MAX_QUESTIONS:
            raise ProtocolError("invalid_request")
        for answer in answers:
            entry = fields(answer, {"question", "option"})
            if integer(entry["question"]) >= MAX_QUESTIONS or integer(entry["option"]) >= MAX_OPTIONS:
                raise ProtocolError("invalid_request")
        if len({a["question"] for a in answers}) != len(answers):
            raise ProtocolError("invalid_request")
    if action == "message":
        from_slack = origin and data["origin"]["kind"] == "slack"
        _detail_text(data["text"], MAX_SLACK_REPLY_TEXT if from_slack else MAX_REPLY_TEXT)
    return data
