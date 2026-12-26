"""Session attention: which of this Mac's sessions need the owner (plan 025).

Claude Code's and Codex's hooks hand *notices* to the worker over its private
socket (``openswap attention``). This module turns them into
*items*, one per occurrence of a session needing the owner, and builds the
optional ``attention`` report the worker sends to the control service.

An item is recorded unpublished and published (reported) only once Claude
Code itself decides the owner seems away (its ``permission_prompt`` and
``idle_prompt`` notifications; ``permission_prompt`` fires for questions too).
Codex has no such notification: its approval is published after the same six
seconds, and its finished turn after Claude Code's 60-second idle wait, each
only if nothing on the thread has answered it by then. With the owner's
"Only when I'm away from this Mac" on, an item that comes due while the Mac
has had keyboard or mouse input within ``AWAY_SECONDS`` is not published then:
a prompt or question waits until the Mac has had none for that long (one
answered at the Mac meanwhile is never published), and a finished or idle
turn is never published, since the owner was there. Every item gets a fresh
random ID that is never reused. Open items are kept in a private file under
the backup root so they survive a worker restart.

A "No" or Esc at the Mac fires no hook, so the worker also reads each
session's ``sessions/{pid}.json`` (``status`` and ``statusUpdatedAt``) in every
managed config home. Hooks are async and arrive out of order: each carries
the time it ran, which orders it against the others and against the session
files. A Claude item also ends with its Claude Code process, whose PID the
hook reports, which covers a child session that writes no session file.

Codex writes no session status. A Codex approval answered at the Mac shows in
Codex's own log database (``logs_*.sqlite``: an ``exec_approval`` or other
answer operation on the thread), and Esc fires its ``Interrupt`` hook. A
Codex item ends with the Codex process that ran its hooks (the shared
app-server, ``codex exec`` or the desktop app's), and after 24 hours at most.

A session the worker hosts itself for an assistant (plan 030) gets its items
from its own events (``session_event``), and its replies go to it through its
inputs: it is never one of the owner's own sessions. Its profile's
``settings.json`` carries OpenSwap's hooks too; only the sandbox rule
``(deny network-outbound (remote unix-socket))`` in ``claude_exec.py`` keeps
them from reaching the worker, so relaxing that rule would report it a second
time, as one of the owner's.
"""

from __future__ import annotations

import hashlib
import html
import hmac
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import subprocess
import tempfile
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from openswap.attention import SLACK_NOTE, WAKE_NOTE, assistant_label, input_preview, wake_note
from openswap.redact import MASK_MARGIN, PREVIEW_WITHHELD, REDACTED, mask_shapes
from openswap.worker.protocol import (
    ACK_OUTCOMES, DETAIL_CAPS, MAX_ATTENTION_ACKS, MAX_ATTENTION_CLOSED, MAX_ATTENTION_ITEMS, MAX_BODY,
    MAX_FOLDER_LABEL, MAX_OPTION, MAX_OPTIONS, MAX_QUESTION, MAX_QUESTION_HEADER, MAX_QUESTIONS, MAX_SESSION_LABEL,
    ProtocolError, attention_id, attention_reply, timestamp,
)

logger = logging.getLogger(__name__)

STATE_FILE = Path("worker") / "attention.json"
# What keeps notices or replies from working now, in words, for Settings.
STATUS_FILE = Path("worker") / "attention-status.json"
STATE_UNREADABLE = ("OpenSwap can't read its record of open session notices (worker/attention.json), so sessions "
                    "send nothing until it can.")
STATE_VERSION = 1
QUESTION_TOOL = "AskUserQuestion"
# An answer seen in a session file closes its item this much later, so an exit
# or /clear right after it (Esc, then quit) closes it as session_ended instead.
SESSION_END_GRACE_SECONDS = 1.5
# A hook's own time is used only within this of the worker's clock.
MAX_HOOK_AGE_SECONDS = 3600
# Claude Code sends ``permission_prompt`` this long after the dialog shows,
# and the dialog's PermissionRequest runs as it shows (measured: 6.0 s, also
# for each of several subagent prompts waiting at once). A notice is matched
# to the recorded call whose PermissionRequest ran this long before it.
PROMPT_NOTICE_SECONDS = 6.0
PROMPT_MATCH_SECONDS = 2.0
# Session statuses that mean no dialog is on screen; a missing or unknown
# status is never read as an answer.
NOT_WAITING = frozenset({"busy", "idle"})
CODEX_ITEM_SECONDS = 24 * 3600
# Claude Code's idle wait before its ``idle_prompt``.
IDLE_NOTICE_SECONDS = 60.0
# Surfaces that run Claude Code without its terminal screen, which alone sends
# ``idle_prompt``: their finished turn waits IDLE_NOTICE_SECONDS here instead.
NO_IDLE_NOTICE = frozenset({"claude-desktop", "claude-vscode"})
# Claude Code's waits before its own notifications, applied to Codex's items.
CODEX_PROMPT_SECONDS = PROMPT_NOTICE_SECONDS
CODEX_FINISHED_SECONDS = IDLE_NOTICE_SECONDS
# The operations Codex logs when a person answers a prompt (any decision).
CODEX_ANSWER_OPERATIONS = ("exec_approval", "patch_approval", "resolve_elicitation", "user_input_answer",
                           "request_permissions_response")
# Closes kept for a report the service has not accepted yet (an offline Mac, or
# a backend without the extension); past this the oldest go unreported.
MAX_PENDING_CLOSES = 200
# Sessions whose last reply is kept for their next idle item.
MAX_LAST_MESSAGES = 200
# Sessions whose conversation name is kept for their next item.
MAX_TITLES = 200
# Room below MAX_BODY for the request's other fields.
REPORT_BUDGET = MAX_BODY - 4096
# Shown instead of the folder's name while details are off.
GENERIC_FOLDER_LABEL = "a session"

CLAUDE_EVENTS = frozenset({
    "PermissionRequest", "Notification", "Stop", "UserPromptSubmit", "PostToolUse",
    "PostToolUseFailure", "SubagentStop", "SessionEnd",
})
CODEX_EVENTS = frozenset({"PermissionRequest", "PostToolUse", "Stop", "UserPromptSubmit", "Interrupt",
                          "SessionEnd"})
MAX_ID = 200
MAX_PATH = 4096
MAX_PID = 2**31 - 1
# Session surfaces by Claude Code's ``entrypoint``.
SURFACES = {"cli": "Terminal", "claude-vscode": "VS Code", "claude-desktop": "Claude Desktop"}
# Surfaces whose own dialog closes when a waiting hook decides it (plan 028, step 0):
# only their sessions take replies without OpenSwap's channel. VS Code is
# unchecked and stays notice-only (mar3co/openswap#210).
HOOK_REPLY_SURFACES = frozenset({"cli", "claude-desktop"})

# Replies (S2). A channel's permission request and its hook's PermissionRequest
# arrive this close together (measured: the request 0.1 s first); an unpaired
# request is dropped after REQUEST_SECONDS.
PAIR_SECONDS = 5.0
REQUEST_SECONDS = 10.0
# A dialog that closes this soon after the watch's verdict reached it was closed
# by that verdict; one that closed later (or earlier) was answered at the Mac.
CONFIRM_SECONDS = 2.0
# The waiting hooks' own timeout is 600 s; their wait ends before that.
HOOK_WAIT_SECONDS = 590.0
# A handled reply's outcome is acknowledged again until this long past its expiry
# (the service takes a first acknowledgement until 10 minutes past it).
HANDLED_KEEP_SECONDS = 660.0
REPLY_LIFE_SECONDS = 600.0
MAX_HANDLED = 500
MAX_CHANNELS = 64
MAX_WAITERS = 64
MAX_WAITERS_PER_PROCESS = 4
# A wake hook (plan 028, R3) waits this long by the wall clock, so a Mac's sleep
# cannot stretch it. A message is offered and handed over only until a minute
# before, so the hook never ends with a text in hand. A Claude Code process
# keeps one paired with its latest Stop and two others at most, and these in
# all, apart from the hooks above.
WAKE_SECONDS = 3600.0
WAKE_OFFER_SECONDS = WAKE_SECONDS - 60
MAX_WAKERS = 32
MAX_UNPAIRED_WAKERS = 2
# When the Stop's own hook's launch is not known, a wake hook pairs only if the
# process Claude Code started for it began no earlier than this before the Stop:
# ``ps`` gives whole seconds, and the hook's wrapper starts before the Stop
# notice reads its clock.
LAUNCH_SECONDS = 2.0
# A hook takes at most this long from its start to reading its clock: a Stop hook's launch
# beyond it says nothing about the turn's end, and a turn can end this long before its own
# prompt's hook is dated.
HOOK_START_SECONDS = 5.0
# What ends a wake hook's text in the woken turn's prompt (measured on 2.1.325):
# a text holding it could not be told apart there.
WOKEN_TAG = "</system-reminder>"
# What a channel message names as its sender when the assistant gave no usable label.
UNNAMED = "an assistant"
# After the service refused a batch of reply outcomes, each is tried alone this much later.
ACK_RETRY_SECONDS = 60.0
MAX_REQUESTS = 50
MAX_INCOMING = 100
# The owner is away from this Mac after this long without keyboard or mouse input.
AWAY_SECONDS = 60.0
# This Mac's idle time (``ioreg``) and the ``away`` switch are read when an item comes due and while a
# prompt waits for the owner to leave, at most this often; a reading stands for no longer.
IDLE_READ_SECONDS = 5.0
IDLE_READ_TIMEOUT_SECONDS = 2.0
_HID_IDLE = re.compile(r'"HIDIdleTime" = (\d+)$', re.MULTILINE)


class NoticeError(ValueError):
    """A notice that is not a well-formed hook or Codex report."""


LOG_EVERY_SECONDS = 600.0
_logged: dict[str, float] = {}


def log_limited(code: str, message: str, *args, level: int = logging.WARNING) -> None:
    """Log ``message`` at most once per ``LOG_EVERY_SECONDS`` for each ``code``:
    the attention paths retry every few seconds."""
    now = time.monotonic()
    if now - _logged.get(code, -math.inf) >= LOG_EVERY_SECONDS:
        _logged[code] = now
        logger.log(level, message, *args)


def clean_text(value: object, limit: int, *, multiline: bool = False) -> str:
    """``value`` as display text: control characters become spaces (newline, CR
    and tab survive when ``multiline``), trimmed and cut to ``limit`` code points.
    Empty when nothing is left."""
    if not isinstance(value, str):
        return ""
    keep = "\n\r\t" if multiline else ""
    cleaned = "".join(" " if unicodedata.category(c) == "Cc" and c not in keep else c for c in scrub(value))
    return cleaned.strip()[:limit].strip()


_SURROGATE = re.compile("[\ud800-\udfff]")
_NOT_ASCII = re.compile(r"[^\x00-\x7e]")
# Letters, numbers, punctuation and symbols that show as nothing or as a blank.
_BLANK_LOOKING = frozenset("\u115f\u1160\u3164\uffa0\u2800\u034f\u17b4\u17b5\U0001d159") | {
    chr(c) for c in (*range(0x180B, 0x1810), *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0))}
# Bidi classes that read right to left: shown as they are, they can still reorder what follows.
_RIGHT_TO_LEFT = frozenset({"R", "AL", "AN"})
# A run of spaces or tabs this long could push the rest of a text out of sight on the watch.
SPACE_RUN = re.compile("[ \t]{17,}")
# Three line breaks with only spaces or tabs between them (``\r\n`` is one).
_LINE_BREAKS = re.compile(r"(?:\r\n|\r(?!\n)|\n)(?:[ \t]*+(?:\r\n|\r(?!\n)|\n)){2}")


def escape_hidden(text: str) -> str:
    """``text`` with every character outside ASCII that can hide part of what
    is shown written as its visible JSON escape (``\\u00a0``): everything but
    letters, numbers, punctuation and symbols (blanks other than the ASCII
    space, combining marks, format and private-use characters, unassigned code
    points, lone surrogates, DEL and C1 controls, line and paragraph
    separators), and the letters and symbols that look blank (Hangul fillers,
    the braille blank, variation selectors, the musical null notehead)."""
    return _NOT_ASCII.sub(lambda m: _escaped(m[0]), text)


def _escaped(char: str) -> str:
    if unicodedata.category(char)[0] in "LNPS" and char not in _BLANK_LOOKING:
        return char
    return json.dumps(char)[1:-1]


def reads_as_is(text: str) -> bool:
    """Whether the phone and watch show ``text`` as it reads: nothing in it is
    escaped (``escape_hidden``), none of it reads right to left (bidi classes
    R, AL and AN) and no run of more than 16 spaces or tabs could push part of
    it out of sight."""
    return (escape_hidden(text) == text and not SPACE_RUN.search(text)
            and not any(unicodedata.bidirectional(c) in _RIGHT_TO_LEFT for c in _NOT_ASCII.findall(text)))


def masked_text(value: object, limit: int) -> str:
    """``clean_text`` of Claude's own words (a Bash description, its last
    message), which leave the Mac while details are on, with ``mask_shapes``
    applied: past the cap too, so a credential the cap cuts through is caught whole."""
    if not isinstance(value, str):
        return ""
    start = re.search(r"[^\s\x00-\x1f\x7f-\x9f]", value)
    if start is None:
        return ""
    window = value[start.start():start.start() + limit + MASK_MARGIN]
    return _masked_cut(mask_shapes(clean_text(window, len(window), multiline=True)), limit)


def _masked_cut(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` code points, before a ``[REDACTED]`` the cut
    would split, so no part of a mask shows."""
    at = text.find(REDACTED, max(0, limit - len(REDACTED) + 1), limit + len(REDACTED) - 1)
    return text[:limit if at == -1 else at].strip()


def scrub(value):
    """``value`` with every lone surrogate in its text (nested too) replaced by
    U+FFFD: such text cannot be encoded, so it would break a whole report."""
    if isinstance(value, str):
        return _SURROGATE.sub("\ufffd", value)
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {scrub(k): scrub(v) for k, v in value.items()}
    return value


_ASCII_BLANKS = "".join(map(chr, range(33)))


def _shown_text(value: object, limit: int, *, multiline: bool = False) -> str:
    """Question text as the phone and watch show it: ``mask_shapes`` (of the
    text as it is, so an escape never hides a token's edge), then
    ``escape_hidden``, then ``clean_text``."""
    if not isinstance(value, str):
        return ""
    # Only what can be shown is escaped (an escape can be 12 times its character): masking alone
    # needs the margin. The ASCII blanks ``clean_text`` would strip go first, so the cut never
    # moves into what is shown.
    masked = mask_shapes(value[:limit + MASK_MARGIN]).lstrip(_ASCII_BLANKS)[:limit + len(REDACTED)]
    return _masked_cut(clean_text(escape_hidden(masked), limit + MASK_MARGIN, multiline=multiline), limit)


def question_entries(value: object) -> list[tuple[dict, str, list[str]]]:
    """``AskUserQuestion``'s questions as the report shows them (the question,
    its header and its option labels, cut to the report's caps, hidden
    characters escaped), each with the raw question text and raw option labels
    at the same positions."""
    if not isinstance(value, list):
        return []
    out = []
    for entry in value[:MAX_QUESTIONS]:
        if not isinstance(entry, dict):
            continue
        question = _shown_text(entry.get("question"), MAX_QUESTION, multiline=True)
        if not question:
            continue
        options = entry.get("options") if isinstance(entry.get("options"), list) else []
        raw = [o.get("label") if isinstance(o, dict) else o for o in options]
        kept = [(_shown_text(r, MAX_OPTION), r) for r in raw]
        kept = [(label, r) for label, r in kept if label][:MAX_OPTIONS]
        cleaned = {"question": question, "options": [label for label, _ in kept]}
        header = _shown_text(entry.get("header"), MAX_QUESTION_HEADER)
        if header:
            cleaned["header"] = header
        out.append((cleaned, entry.get("question"), [r for _, r in kept]))
    return out


def questions_whole(value: object) -> bool:
    """Whether the phone and watch show every question, header and option of
    ``AskUserQuestion``'s ``questions`` exactly as it is: none dropped (past the
    caps, or a label that cleans to nothing), cut or changed by cleaning or
    masking, none with a character escaped or reading right to left, a run of
    more than 16 spaces, or (in a question's text) more than two line breaks in
    a row. Only such a question takes an answer."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_QUESTIONS:
        return False
    for entry in value:
        if not isinstance(entry, dict):
            return False
        options, header = entry.get("options"), entry.get("header", "")
        if (not _whole(entry.get("question"), MAX_QUESTION, multiline=True)
                or (header != "" and not _whole(header, MAX_QUESTION_HEADER))
                or not isinstance(options, list) or len(options) > MAX_OPTIONS):
            return False
        if not all(_whole(o.get("label") if isinstance(o, dict) else o, MAX_OPTION) for o in options):
            return False
    return True


def _whole(text: object, limit: int, *, multiline: bool = False) -> bool:
    return (isinstance(text, str) and 0 < len(text) <= limit
            and clean_text(text, limit, multiline=multiline) == text and mask_shapes(text) == text
            and reads_as_is(text) and not (multiline and _LINE_BREAKS.search(text)))


def shown_questions(value: object) -> list[dict] | None:
    """``clean_questions`` of ``AskUserQuestion``'s questions, or None when any
    of them would be left out: questions are shown all or none."""
    questions = clean_questions(value)
    return questions if questions and isinstance(value, list) and len(questions) == len(value) else None


def clean_questions(value: object) -> list[dict]:
    """``AskUserQuestion``'s questions, cut to the report's caps: the question,
    its header and its option labels only."""
    return [cleaned for cleaned, _, _ in question_entries(value)]


def answer_positions(questions: object, answers: object) -> list[list[int]]:
    """The (question, option) positions, in the report's questions, of the
    answers ``AskUserQuestion`` received; [] when any answer is not one of the
    shown options (typed text, or an option past the caps)."""
    if not isinstance(answers, dict):
        return []
    positions = []
    for index, (_, raw_question, raw_labels) in enumerate(question_entries(questions)):
        answer = answers.get(raw_question) if isinstance(raw_question, str) else None
        if answer not in raw_labels:
            return []
        positions.append([index, raw_labels.index(answer)])
    return positions


def answers_at(questions: object, positions: object) -> dict:
    """``AskUserQuestion``'s ``answers`` (question text to option label) for the
    (question, option) positions chosen, in the questions as the report showed
    them (the inverse of :func:`answer_positions`); {} unless every shown
    question gets one shown option."""
    entries = question_entries(questions)
    # Every question must have been shown: one the report left out would go unanswered.
    if (not isinstance(questions, list) or len(entries) != len(questions) or not isinstance(positions, list)
            or len(positions) != len(entries)):
        return {}
    answers = {}
    for position in positions:
        if not (isinstance(position, list) and len(position) == 2 and all(type(n) is int for n in position)):
            return {}
        question, option = position
        if not 0 <= question < len(entries) or not 0 <= option < len(entries[question][2]):
            return {}
        _, raw_question, raw_labels = entries[question]
        if not isinstance(raw_question, str) or not isinstance(raw_labels[option], str) or raw_question in answers:
            return {}
        answers[raw_question] = raw_labels[option]
    return answers


def _bounded_id(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_ID or any(ord(c) < 32 for c in value):
        raise NoticeError("invalid_notice")
    return value


def is_entrypoint(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 64 and all(c in "abcdefghijklmnopqrstuvwxyz0123456789-_"
                                                                   for c in value)


def is_agent_id(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 64 and all(
        c.isascii() and (c.isalnum() or c in "_-") for c in value)


def _optional_text(data: dict, name: str, limit: int, *, multiline: bool = False) -> str:
    value = data.get(name, "")
    if not isinstance(value, str) or len(value) > limit or clean_text(value, limit, multiline=multiline) != value:
        raise NoticeError("invalid_notice")
    return value


_CLAUDE_FIELDS = {"provider", "event", "session_id", "cwd", "at", "pid", "entrypoint", "agent_id", "tool_name",
                  "tool_key", "description", "questions", "notification_type", "last_message", "message_ref", "prompt_kind",
                  "preview_key", "answers", "reply", "answerable", "title"}
_CODEX_FIELDS = {"provider", "event", "session_id", "cwd", "at", "pid", "agent_id", "tool_name", "tool_key",
                 "description", "last_message", "message_ref", "preview_key", "title"}
PROMPT_KINDS = frozenset({"channel", "task", "end", "local"})
# The token a delivered message carries back in its channel turn's tag.
REPLY_TOKEN = re.compile(r"[a-z0-9]{1,32}")


def validate_notice(value: object) -> dict:
    """A closed notice object as ``openswap attention`` sends it, or NoticeError.

    Text must already be cleaned and within the report's caps (the hook does
    that). Claude's own words are masked again (``masked_text``, which cuts a
    text the masks lengthened back to its cap) and questions cleaned again
    (``clean_questions``), and an ``answerable`` is dropped: an older hook still
    running after an update sends them by older rules, and its notice still
    counts.
    """
    if not isinstance(value, dict):
        raise NoticeError("invalid_notice")
    value = scrub(value)
    provider = value.get("provider")
    allowed = _CLAUDE_FIELDS if provider == "claude" else _CODEX_FIELDS if provider == "codex" else None
    if allowed is None or not set(value) <= allowed or not {"event", "cwd"} <= set(value):
        raise NoticeError("invalid_notice")
    if value["event"] not in (CLAUDE_EVENTS if provider == "claude" else CODEX_EVENTS):
        raise NoticeError("invalid_notice")
    _bounded_id(value.get("session_id"))
    cwd = value["cwd"]
    if not isinstance(cwd, str) or len(cwd) > MAX_PATH or any(ord(c) < 32 for c in cwd):
        raise NoticeError("invalid_notice")
    _optional_text(value, "tool_name", DETAIL_CAPS["tool_name"])
    _optional_text(value, "description", DETAIL_CAPS["description"], multiline=True)
    _optional_text(value, "last_message", DETAIL_CAPS["last_message"], multiline=True)
    if "message_ref" in value and (value["event"] != "Stop" or not value.get("last_message")
            or not isinstance(value["message_ref"], str) or not re.fullmatch(r"[0-9a-f]{32}", value["message_ref"])):
        raise NoticeError("invalid_notice")
    _optional_text(value, "notification_type", 64)
    _optional_text(value, "title", MAX_SESSION_LABEL)
    for name in ("tool_key", "preview_key"):
        key = value.get(name, "")
        if not isinstance(key, str) or len(key) > 64 or not all(c in "0123456789abcdef" for c in key):
            raise NoticeError("invalid_notice")
    answers = value.get("answers", [])
    if not (isinstance(answers, list) and len(answers) <= MAX_QUESTIONS and all(
            isinstance(a, list) and len(a) == 2 and type(a[0]) is int and type(a[1]) is int
            and 0 <= a[0] < MAX_QUESTIONS and 0 <= a[1] < MAX_OPTIONS for a in answers)):
        raise NoticeError("invalid_notice")
    if "reply" in value and not (isinstance(value["reply"], str) and REPLY_TOKEN.fullmatch(value["reply"])):
        raise NoticeError("invalid_notice")
    if "pid" in value and (type(value["pid"]) is not int or not 1 < value["pid"] <= MAX_PID):
        raise NoticeError("invalid_notice")
    if "entrypoint" in value and not is_entrypoint(value["entrypoint"]):
        raise NoticeError("invalid_notice")
    if "at" in value and (type(value["at"]) not in (int, float) or not math.isfinite(value["at"])):
        raise NoticeError("invalid_notice")
    if "prompt_kind" in value and value["prompt_kind"] not in PROMPT_KINDS:
        raise NoticeError("invalid_notice")
    if "agent_id" in value and not (isinstance(value["agent_id"], str) and 0 < len(value["agent_id"]) <= 64
                                    and all(c.isascii() and (c.isalnum() or c in "_-") for c in value["agent_id"])):
        raise NoticeError("invalid_notice")
    value.pop("answerable", None)
    if "questions" in value:
        value["questions"] = clean_questions(value["questions"])
    for name in ("description", "last_message"):
        if name in value:
            value[name] = masked_text(value[name], DETAIL_CAPS[name])
    if "title" in value:
        value["title"] = clean_text(masked_text(value["title"], MAX_SESSION_LABEL), MAX_SESSION_LABEL)
    return value


@dataclass
class Item:
    id: str
    kind: str  # permission | question | idle | finished
    provider: str  # claude | codex
    session: str  # Claude session ID or Codex thread ID (a subagent's: its parent's); never leaves the Mac
    cwd: str  # never leaves the Mac
    created_at: float  # epoch seconds
    published: bool = False
    tool_name: str = ""
    tool_key: str = ""
    detail: dict = field(default_factory=dict)
    pid: int = 0  # the Claude Code or Codex process; 0 when the hook could not tell
    entrypoint: str = ""  # Claude Code's own name for its surface (cli, claude-vscode, ...)
    agent: str = ""  # the subagent whose call it is (Codex: its own thread ID); "" for the main thread
    preview_key: str = ""  # digest of the call as a channel would preview it; "" when that is not exact
    started: str = ""  # when ``pid``'s process began (``ps`` lstart): a reused PID differs; "" when unknown
    stopless: bool = False  # an idle item opened with no Stop of its turn seen (``_open_stopless``)
    # A session the worker hosts (plan 030): its local job ID, also its ``session``; its
    # prompt's ``tool_key`` is Claude Code's request ID. "" for the owner's own sessions.
    job: str = ""
    whole: bool = False  # a hosted session's prompt shown whole (its call exactly, its questions)
    title: str = ""  # the conversation's name, sent only with details; "" while it has none

    @classmethod
    def from_dict(cls, data: object) -> Item:
        if isinstance(data, dict):
            # Saved by an earlier build: without the newer fields, or with ``answerable``
            # (a question's wholeness now comes from its waiting hook alone).
            data = {"preview_key": "", "started": "", "stopless": False, "job": "", "whole": False,
                    "title": "",
                    **{k: v for k, v in data.items() if k != "answerable"}}
        if not isinstance(data, dict) or set(data) != {f for f in cls.__dataclass_fields__}:
            raise ValueError("invalid item")
        item = cls(**data)
        if (not isinstance(item.id, str) or item.kind not in ("permission", "question", "idle", "finished")
                or item.provider not in ("claude", "codex") or not isinstance(item.session, str)
                or not isinstance(item.cwd, str) or type(item.created_at) not in (int, float)
                or type(item.published) is not bool or not isinstance(item.tool_name, str)
                or not isinstance(item.tool_key, str) or not isinstance(item.detail, dict)
                or type(item.pid) is not int or not isinstance(item.entrypoint, str)
                or not isinstance(item.agent, str) or not isinstance(item.preview_key, str)
                or not isinstance(item.started, str) or type(item.stopless) is not bool
                or not isinstance(item.job, str) or type(item.whole) is not bool
                or not isinstance(item.title, str)):
            raise ValueError("invalid item")
        return item


@dataclass(frozen=True)
class SessionRecord:
    """What a running session's ``sessions/{pid}.json`` says: its status
    (``busy``, ``waiting``, ``idle``), when that status began (epoch seconds,
    0 when the record does not say) and, while waiting, what for."""
    session_id: str
    pid: int
    status: str
    status_at: float = 0.0
    waiting_for: str = ""
    proc_start: str = ""  # when the process began (``procStart``, as ``ps`` lstart shows it); "" when not said
    entrypoint: str = ""  # Claude Code's name for its surface (``cli``, ``claude-desktop``, ...); "" when not said
    cwd: str = ""


def read_records(config_homes) -> tuple[list[SessionRecord], bool]:
    """The records of every running Claude Code session in ``config_homes``
    (one session can run in several processes), and whether every record could
    be read. A record whose PID is not running is left out; whether the PID is
    still the same process is the reader's to check (``proc_start``)."""
    from openswap.process_detection import is_pid_alive

    records, complete = [], True
    for home in config_homes:
        try:
            paths = list((Path(home) / "sessions").glob("*.json"))
        except OSError:
            complete = False
            continue
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                pid, session = data["pid"], data["sessionId"]
                if type(pid) is not int or not isinstance(session, str) or not session:
                    raise ValueError("no pid or session")
                if not is_pid_alive(pid):
                    continue
                records.append(_session_record(data, session, pid))
            except FileNotFoundError:
                continue  # the session ended between listing and reading
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
                complete = False
    return records, complete


def _newest_log_database(home: Path) -> Path | None:
    def version(path: Path) -> int:
        suffix = path.stem.rpartition("_")[2]
        return int(suffix) if suffix.isdigit() else -1

    found = [p for p in Path(home).glob("logs_*.sqlite") if version(p) >= 0]
    return max(found, key=version) if found else None


def read_codex_answers(codex_homes, threads: dict[str, float]) -> dict[str, list[tuple[str, float]]]:
    """Each answer a person gave to a prompt on ``threads`` (thread ID -> the
    earliest time of interest), as Codex's own log database records it: by
    thread ID, (the log row's identity, epoch seconds), oldest first; threads
    without an answer left out. Raises OSError or sqlite3.Error when a home's
    log cannot be read."""
    from urllib.parse import quote

    answers: dict[str, list[tuple[str, float]]] = {}
    ids = sorted(threads)
    if not ids:
        return answers
    since = math.floor(min(threads.values())) - 1
    matches = " or ".join("feedback_log_body like ?" for _ in CODEX_ANSWER_OPERATIONS)
    query = (f"select id, thread_id, ts + ts_nanos / 1e9 from logs where thread_id in "
             f"({','.join('?' for _ in ids)}) and ts >= ? and ({matches}) order by ts, ts_nanos, id")
    params = [*ids, since, *(f'%operation="{op}"%' for op in CODEX_ANSWER_OPERATIONS)]
    for home in codex_homes:
        database = _newest_log_database(home)
        if database is None:
            continue
        connection = sqlite3.connect(f"file:{quote(str(database))}?mode=ro", uri=True, timeout=0.2)
        try:
            for row, thread, at in connection.execute(query, params):
                if isinstance(thread, str) and isinstance(at, (int, float)):
                    answers.setdefault(thread, []).append((f"{database}:{row}", float(at)))
        finally:
            connection.close()
    return answers


@dataclass
class Channel:
    """An OpenSwap channel's registration: the Claude Code process it serves (by
    PID and start time) and the channel process itself, held for that Claude
    Code process's life. ``link`` is its live connection, None while it is away."""
    claude_pid: int
    claude_started: str
    pid: int
    started: str
    home: str  # the config home whose sessions/{claude_pid}.json names the session
    link: object = None
    # Another process tried to register for this Claude Code process while the
    # channel ran: which one is real cannot be told, so no replies, for its life.
    contested: bool = False

    def saved(self) -> list:
        return [self.claude_started, self.pid, self.started, self.home, self.contested]

    @classmethod
    def from_saved(cls, claude_pid: int, entry: object) -> Channel:
        if (not isinstance(entry, list) or len(entry) not in (4, 5) or not isinstance(entry[0], str)
                or type(entry[1]) is not int or not isinstance(entry[2], str) or not isinstance(entry[3], str)
                or (len(entry) == 5 and type(entry[4]) is not bool)):
            raise ValueError("invalid channel")
        return cls(claude_pid, entry[0], entry[1], entry[2], entry[3], contested=len(entry) == 5 and entry[4])


@dataclass
class ChannelRequest:
    """A permission prompt as a channel relays it: Claude Code's own words for the
    call (``preview``), and the ``request_id`` a verdict must name."""
    session: str
    claude_pid: int
    request_id: str
    tool_name: str
    description: str
    preview: str
    preview_key: str
    at: float
    channel: tuple = ()  # (pid, start) of the channel process that relayed it


# What a waiting hook sends of its own prompt, by kind: the item detail it is shown as.
SHOWN_DETAIL = {"question": "questions", "permission": "input_preview"}


@dataclass
class Waiter:
    """A synchronous hook waiting for the watch's reply to its own prompt: a
    question's answer or a permission's verdict; or a wake hook, waiting since
    its turn's ``Stop`` for a typed message to its idle session."""
    kind: str  # question | permission | wake
    session: str
    tool_key: str
    agent: str
    claude_pid: int
    at: float
    home: str  # the config home whose sessions/{claude_pid}.json names the session
    tool_name: str = QUESTION_TOOL
    # Its own prompt as the phone and watch show it: a permission's call (plan 028,
    # R1a), a question's questions; empty when it sent none.
    shown: object = ""
    # It says ``shown`` is its prompt exactly (a call) or whole (questions), and
    # the worker's own cleaning changed nothing in it: only then Allow or an answer.
    whole: bool = False
    done: threading.Event = field(default_factory=threading.Event)
    result: object = None  # the answer's positions, or ``allow`` or ``deny``, once given
    item_id: str = ""  # the item it waits for, once seen
    reply_id: str = ""  # the reply whose result it holds
    launched: float = 0.0  # a wake hook's: when the process Claude Code started for it began
    launch_pid: int = 0  # a wake hook's: that process's PID
    # A wake hook's session file's status time, the latest any read by this worker showed; for one a
    # restart let back in (``restored``) until it pairs again (``_follow_status``), the worker before's.
    status_at: float = 0.0
    restored: bool = False
    sender: str | None = None  # the assistant whose reply it holds (its safe label); None: the owner's


@dataclass
class Sent:
    """A reply delivered to a session, until its item closes."""
    reply_id: str
    action: str
    at: float
    answers: list | None = None
    token: str = ""
    exit_at: float | None = None  # when the session was first seen leaving ``waiting`` after it
    # Other prompts waited in the session when it was sent: the session file
    # cannot tell which of them closed, so the Mac never knows this one won.
    shared: bool = False
    hook: bool = False  # a verdict handed to the prompt's own waiting hook, not a channel
    mismatch: bool = False  # a wake hook's message: a woken turn's prompt named another text
    sender: str | None = None  # the assistant that sent it (its safe label); None: the owner


def _all_off():
    from openswap.settings import AttentionSettings

    return AttentionSettings(notices=False, details=False, replies=False)


def preview_key(preview: str) -> str:
    return hashlib.sha256(preview.encode("utf-8", "surrogatepass")).hexdigest()[:32]


_EDGES = re.compile(r"\A[\s\ufeff]+|[\s\ufeff]+\Z")


# What a digest of a woken turn's text leaves out: whitespace, byte order marks and ASCII punctuation.
_MARKUP = re.compile(r"[\s\ufeff!-/:-@\[-`{-~]")


def reply_key(text: str) -> str:
    """How a woken turn's prompt names the message its wake hook delivered.
    Claude Code rewrites markup in a hook's output before the session sees it
    (``<`` as ``&lt;``, ``&`` as ``&amp;``, ``<\\`` before some tags) and may
    trim it, and its rules change between releases. So the digest is of the
    letters, digits and other non-ASCII characters left once character
    references are decoded, again until none is left: escaping that adds,
    removes or swaps ASCII punctuation, whitespace or character references
    leaves it as it was."""
    while (decoded := html.unescape(text)) != text:
        text = decoded
    return hashlib.sha256(_MARKUP.sub("", text).encode("utf-8", "surrogatepass")).hexdigest()[:32]


def woken_key(note: str, text: str) -> str:
    """How a woken turn's prompt names what its wake hook wrote after ``note``:
    the text alone after the owner's own note (as before assistants could
    reply), the note and the text after an assistant's, so a turn shown with
    the other note never counts as this one."""
    return reply_key(text if note == WAKE_NOTE else f"{note}\n{text}")


def takes_reply(switches, sender: str | None, slack: bool = False) -> bool:
    """Whether the owner's switches take a reply from ``sender`` now: the Watch
    replies switch for the owner's own (None), Slack's for one they sent there
    (``slack``), the assistants' for an assistant's."""
    if slack:
        return switches.notices and switches.slack_replies
    return switches.notices and (switches.replies if sender is None else switches.assistant_replies)


# The tags Claude Code itself writes around what a session reads (``poses_as_wrapper``).
_WRAPPERS = re.compile(r"</?(?:system-reminder|task-notification)(?=[>\s]|\Z)|<channel\s[^>]*?\bsource\s*=")


def poses_as_wrapper(text: str) -> bool:
    """Whether ``text``, after NFKC and with format characters (Cf) removed, holds
    a tag exactly as Claude Code writes its own around what a Claude Code session
    reads: an opening or closing ``system-reminder`` or ``task-notification``,
    or an opening ``channel`` naming its source. Anything else in an assistant's
    message is only ever shown quoted (``quoted``)."""
    plain = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    return _WRAPPERS.search(plain) is not None


def quoted(text: str) -> str:
    """An assistant's text: every line, by any Unicode line break, quoted with
    ``> `` (a blank one as ``>`` alone), so no line of it can stand as anything
    but the assistant's words."""
    return "\n".join(f"> {line}" if line.strip() else ">" for line in text.splitlines())


def reply_sender(reply: dict) -> str | None:
    """The safe label of the assistant a reply came from (empty: unnamed), or None
    for the owner's own (``origin`` kind ``app`` or ``slack``, or no ``origin`` before "attention_origin")."""
    origin = reply.get("origin")
    return assistant_label(origin["label"]) if origin is not None and origin["kind"] == "assistant" else None


def _sent_in_slack(reply: dict) -> bool:
    """Whether the owner sent the reply in Slack, to a session they started there."""
    return reply.get("origin", {}).get("kind") == "slack"


def wakes_with(text: str) -> bool:
    """Whether a wake hook can hand ``text`` over and its woken turn's prompt
    name it (``reply_key``): strict UTF-8, not blank once trimmed, and without
    the tag that ends it there."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return bool(_EDGES.sub("", text)) and WOKEN_TAG not in text


def _withheld(item: Item) -> bool:
    """Whether the hook found the item's call may hold a credential: its preview
    is never shown, and it takes no Allow."""
    return item.kind == "permission" and item.detail.get("description") == PREVIEW_WITHHELD


# ``ps`` lstart in the C locale, as the worker reads it: any other form (another
# locale's names) cannot be compared, so it is taken as not said.
_LSTART = re.compile(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun) [A-Z][a-z]{2} \d{1,2} \d\d:\d\d:\d\d \d{4}")


def idle_seconds_from(output: str) -> float | None:
    """Seconds since the last keyboard or mouse input, from ``ioreg -c IOHIDSystem``'s
    ``HIDIdleTime`` (nanoseconds); None when it does not say."""
    match = _HID_IDLE.search(output)
    return int(match.group(1)) / 1e9 if match else None


def read_idle_seconds() -> float | None:
    """Seconds since this Mac's last keyboard or mouse input; None when it cannot be read."""
    try:
        return idle_seconds_from(subprocess.run(["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4"],
                                                capture_output=True, text=True, errors="replace",
                                                timeout=IDLE_READ_TIMEOUT_SECONDS).stdout)
    except (OSError, subprocess.SubprocessError):
        return None


def owns_console() -> bool | None:
    """Whether this user has this Mac's screen: False while another user's
    session or the login window has it; None when it cannot be read."""
    try:
        return os.stat("/dev/console").st_uid == os.getuid()
    except OSError:
        return None


def _session_record(data: dict, session: str, pid: int) -> SessionRecord:
    at, waiting, started = data.get("statusUpdatedAt"), data.get("waitingFor"), data.get("procStart")
    started = " ".join(started.split()) if isinstance(started, str) else ""
    return SessionRecord(session, pid, data.get("status") if isinstance(data.get("status"), str) else "",
                         at / 1000 if type(at) in (int, float) and math.isfinite(at) else 0.0,
                         waiting if isinstance(waiting, str) else "", started if _LSTART.fullmatch(started) else "",
                         data["entrypoint"] if is_entrypoint(data.get("entrypoint")) else "",
                         data["cwd"] if isinstance(data.get("cwd"), str) else "")


def read_session(home: str, pid: int) -> SessionRecord | None:
    """``home``'s ``sessions/{pid}.json`` for the Claude Code process ``pid``, read now."""
    try:
        data = json.loads((Path(home) / "sessions" / f"{pid}.json").read_text(encoding="utf-8"))
        session = data["sessionId"]
        if data["pid"] != pid or not isinstance(session, str) or not session:
            return None
        return _session_record(data, session, pid)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        return None


def _times_saved(times: dict) -> list:
    return [[list(k) if isinstance(k, tuple) else k, at] for k, at in times.items()]


def _saved_times(entries: object) -> dict:
    """``AttentionStore._prompted`` (or ``_local_prompted``, ``_stopped``,
    ``_stop_launch``) from its saved form: ``[key, time]`` pairs, oldest first,
    a Claude key as ``[session, pid]`` and a Codex one its thread ID."""
    if not isinstance(entries, list):
        raise ValueError("invalid attention state")
    prompted = {}
    for key, at in entries:
        if isinstance(key, list):
            session, pid = key
            if not isinstance(session, str) or type(pid) is not int:
                raise ValueError("invalid attention state")
            key = (session, pid)
        if not isinstance(key, (str, tuple)) or type(at) not in (int, float):
            raise ValueError("invalid attention state")
        prompted[key] = at
    return prompted


def _saved_wakers(entries: object) -> dict:
    """``AttentionStore._wake_saved`` from its saved form: ``[session, Claude Code
    PID, launch PID, launched, registered at, status time]`` lists."""
    if not isinstance(entries, list):
        raise ValueError("invalid attention state")
    saved = {}
    for entry in entries:
        if (not isinstance(entry, list) or len(entry) != 6 or not isinstance(entry[0], str)
                or type(entry[1]) is not int or type(entry[2]) is not int
                or any(type(value) not in (int, float) for value in entry[3:])):
            raise ValueError("invalid attention state")
        saved[tuple(entry[:4])] = tuple(entry[4:])
    return saved


def _new_id() -> str:
    return secrets.token_urlsafe(16)


def _stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


class AttentionStore:
    """Open items and the closes not yet reported, shared by the IPC and remote threads.

    ``changed`` is set whenever the report may differ, so the remote thread
    can send it at once instead of on its next pass.
    """

    def __init__(self, backup_root: Path, *, clock=time.time, enabled=None, records=None, codex_answers=None,
                 switches=None, homes=None, install=None, idle_seconds=None, owns_console=None):
        self.backup_root = Path(backup_root)
        self.path = self.backup_root / STATE_FILE
        self.clock = clock
        # Whether the owner turned notices on (True, False, or None while the
        # settings cannot be read); read once for every notice, so one
        # arriving after the switch went off is dropped.
        self.enabled = enabled if enabled is not None else (lambda: True)
        self.changed = threading.Event()
        self._lock = threading.Lock()
        self._items: list[Item] = []
        self._closed: list[dict] = []  # {"id", "reason"} not yet acknowledged by the service
        self._hosted_closed: set[str] = set()  # those of hosted sessions' items: kept while notices are off
        # By (Claude session ID, Claude Code PID): one session can run in several
        # processes. (hook time, start of the last reply), when the owner last
        # submitted a prompt, and when that process's session last left ``waiting``.
        # A Codex thread's prompt time is kept by thread ID.
        self._last_message: dict[tuple, tuple[float, str, str]] = {}
        self._prompted: dict[object, float] = {}
        # When each process's latest built-in command that starts no turn (``/cost``) was submitted.
        self._local_prompted: dict[object, float] = {}
        self._left_waiting: dict[tuple[str, int], float] = {}
        # The session files: ``records()`` reads them as (records, complete).
        self._read_records = records
        # Codex's log: ``codex_answers(threads)`` as ``read_codex_answers``.
        self.codex = None  # optional app-server connection, driven by the attention thread
        self.hosted = None  # the SessionHub of the sessions the worker hosts (``host_sessions``)
        # Whether the last registration whose capabilities the service accepted took
        # "attention_origin" (set by the remote client): only then can an assistant's reply come.
        self.origin_acknowledged = False
        # ...and whether it took "slack_replies" too: only then can the owner's Slack reply as itself.
        self.slack_acknowledged = False
        # Whether a report will carry the items of the hosted session running a job, now or on
        # reconnect (set by the remote client): only then does that session's prompt open an item.
        self.reports_session = lambda job_id: False
        self._read_codex_answers = codex_answers
        self._codex_seen: dict[str, float] = {}  # Codex log rows already applied, with their times
        self._records: dict[str, list[SessionRecord]] = {}  # by session ID: its live processes' records
        self._known: set[str] = set()  # sessions seen in a record, so a missing one has ended
        self._known_procs: set[tuple[str, int]] = set()  # the same, per process
        self._left: dict[tuple[str, int], float] = {}  # (session, PID) -> when that process was seen to leave it
        self._starts: dict[int, str] = {}  # PID -> when that process began, while it runs
        self._titles: dict[str, str] = {}  # session or thread -> its conversation's latest name, oldest first
        self._due: dict[str, float] = {}  # item ID -> when its answer at the Mac closes it
        self._due_exit: dict[str, float] = {}  # item ID -> when its session left ``waiting``
        self._refresh_lock = threading.Lock()
        self._secret = b""
        # False while the saved state could not be read (a passing I/O or
        # permission error): nothing is taken or saved until it can.
        self.ready = False
        # Replies (S2). ``switches()`` returns the owner's AttentionSettings;
        # ``homes()`` the managed config homes, where a channel's Claude Code
        # process must have its session file.
        self.switches = switches if switches is not None else _all_off
        self.homes = homes if homes is not None else (lambda: [])
        self._channels: dict[int, Channel] = {}  # by Claude Code PID; the first registration holds it
        self._requests: list[ChannelRequest] = []  # channel permission requests not yet paired
        self._attached: dict[str, ChannelRequest] = {}  # item ID -> the one request it answers
        self._tainted: set[str] = set()  # items whose request could not be told apart: never actionable
        self._waiters: list[Waiter] = []  # question and permission hooks waiting for a reply
        self._wakers: list[Waiter] = []  # wake hooks waiting for a message
        self._stopped: dict[tuple[str, int], float] = {}  # (session, Claude Code PID) -> its latest Stop
        # The same -> when the process Claude Code started for that Stop's own hook began, when known.
        self._stop_launch: dict[tuple[str, int], float] = {}
        # (session, Claude Code PID, launch PID, launched) -> (when a wake hook registered, its
        # ``Waiter.status_at``), for a hook whose worker stopped while it waited: it connects
        # again and keeps its place (#215).
        self._wake_saved: dict[tuple[str, int, int, float], tuple[float, float]] = {}
        # (session, Claude Code PID) -> the status time this worker first read in its session file: every
        # change after that read, this worker heard (``_follow_status``).
        self._first_status: dict[tuple[str, int], float] = {}
        self._busy_at: dict[tuple[str, int], float] = {}  # (session, PID) -> its latest busy status
        self._read_at = 0.0  # when the session files were last read whole (0 while the last read was not)
        self._sent: dict[str, Sent] = {}  # item ID -> the reply delivered to it, until the item closes
        self._handled: dict[str, list] = {}  # reply ID -> [outcome, keep until]
        self._acks: dict[str, str] = {}  # reply ID -> outcome not yet acknowledged to the service
        self._incoming: list = []  # replies the heartbeat queued, applied off its thread
        # The heartbeat thread's own lock, for ``_acks`` and ``_incoming`` only: it
        # never waits on the store's lock, which is held across disk writes.
        self._ack_lock = threading.Lock()
        self._suspects: list[str] = []  # outcomes in a batch the service refused: tried alone
        self._ack_retry_at = 0.0
        self._offered: dict[str, list] = {}  # item ID -> actions the last accepted report offered
        self._reported = False  # a report was accepted since this start
        self._inflight: dict[str, str] = {}  # reply ID -> item ID, marked sent but not yet handed over
        self._unknown: set[str] = set()  # items with a reply whose hand-over a restart left unknown
        # Items that came due but are not published, for ``_settle``: until the settings
        # read again, and prompts, with ``away`` on, until the owner leaves this Mac.
        self._held: set[str] = set()
        # Held items that waited for the settings to read again.
        self._unread: set[str] = set()
        # Finished and idle items that came due while the owner was at this Mac: never published.
        self._suppressed: set[str] = set()
        # ``idle_seconds()``: seconds since this Mac's last input, None when unreadable;
        # without it nothing waits for the owner to leave. ``owns_console()``: whether
        # this user has this Mac's screen, None when unknown; without it, the idle time decides.
        self._idle_seconds = idle_seconds
        self._owns_console = owns_console
        self._presence = (-math.inf, False)  # (when read, by ``clock``; whether the owner was at this Mac)
        self._reset_until = 0.0  # replies may predate a set-aside state until then (by ``clock``)
        self._seen: dict[str, dict[int, float]] = {}  # session -> process (0: unknown) -> when last seen
        self._install = install  # puts hooks into config homes created since; returns problems
        self._problems: dict[str, str] = {}
        self._problems_lock = threading.Lock()
        try:
            (self.backup_root / STATUS_FILE).unlink(missing_ok=True)  # a previous run's
        except OSError:
            pass
        self._load()
        self._note_contested()  # a contested session stays without replies across a restart

    # --- status ----------------------------------------------------------------

    def note_problem(self, code: str, text: str | None) -> None:
        """Say (or, with None, stop saying) what keeps notices or replies from
        working, for Settings (``read_problems``)."""
        with self._problems_lock:
            if self._problems.get(code) == text:
                return
            if text is None:
                self._problems.pop(code, None)
            else:
                self._problems[code] = text
            self._write_problems()

    def _write_problems(self) -> None:
        path = self.backup_root / STATUS_FILE
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".attention-status-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"problems": sorted(self._problems.values())}, handle)
            os.replace(tmp, path)
        except OSError as exc:
            log_limited("status_save", "Could not save session notice status: %s", exc)

    def install(self) -> None:
        if self._install is None:
            return
        try:
            for problem in self._install():
                log_limited(f"install:{problem}", "Session notices: %s", problem)
        except Exception as exc:  # noqa: BLE001 - tried again on the next pass
            log_limited("install", "Session notice hooks could not be checked: %s", exc)

    def answering(self) -> bool:
        """A question or permission waits for its reply from the phone or watch,
        through what only this worker holds: a Claude Code hook's, a channel's
        permission request while a reply can come (the channel never sends it
        again), or a Codex prompt that only this worker's app-server connection
        can answer. Wake hooks don't count: every idle session has one, and it
        connects again to the next worker (#215)."""
        switches = self.switches()
        # Unreadable settings keep the hooks waiting too (``tick``).
        replies = not switches.readable or self._replies_on(switches)
        with self._lock:
            now = self.clock()
            relayed = bool(self._attached) or any(now - request.at <= REQUEST_SECONDS for request in self._requests)
            return (any(not waiter.done.is_set() for waiter in self._waiters) or (replies and relayed)
                    or any(item.entrypoint == "codex-rpc" for item in self._items))

    def open_ids(self) -> set[str]:
        with self._lock:
            return {item.id for item in self._items}

    def _ensure_ready(self) -> bool:
        if not self.ready:
            with self._lock:  # one load at a time, never over state built since
                if not self.ready:
                    self._load()
                    if self.ready:
                        self._note_contested()
        return self.ready

    # --- persistence -------------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
                raise ValueError("unknown attention state")
            secret = bytes.fromhex(data["secret"])
            items = [Item.from_dict(item) for item in data["items"]]
            closed = data["closed"]
            if len(secret) != 32 or not isinstance(closed, list) or not all(
                    isinstance(c, dict) and set(c) == {"id", "reason"} for c in closed):
                raise ValueError("invalid attention state")
            saved, handled, acks = data.get("channels", {}), data.get("handled", {}), data.get("acks", {})
            inflight, codex_seen = data.get("inflight", {}), data.get("codex_seen", {})
            held, suppressed, unread = data.get("held", []), data.get("suppressed", []), data.get("unread", [])
            hosted_closed = data.get("hosted_closed", [])
            prompted = _saved_times(data.get("prompted", []))
            local_prompted = _saved_times(data.get("local_prompted", []))
            stopped, stop_launch = _saved_times(data.get("stopped", [])), _saved_times(data.get("stop_launch", []))
            wake_saved = _saved_wakers(data.get("wakers", []))
            if (not isinstance(saved, dict) or not isinstance(handled, dict) or not isinstance(acks, dict)
                    or not isinstance(inflight, dict) or not all(isinstance(v, str) for v in inflight.values())
                    or not isinstance(codex_seen, dict)
                    or not all(isinstance(ids, list) and all(isinstance(i, str) for i in ids)
                               for ids in (held, suppressed, unread, hosted_closed))
                    or not all(type(v) in (int, float) for v in codex_seen.values())):
                raise ValueError("invalid attention state")
            channels = {int(pid): Channel.from_saved(int(pid), entry) for pid, entry in saved.items()}
            if not all(isinstance(v, list) and len(v) == 2 and v[0] in ACK_OUTCOMES
                       and type(v[1]) in (int, float) for v in handled.values()) or not all(
                    v in ACK_OUTCOMES for v in acks.values()):
                raise ValueError("invalid attention state")
        except FileNotFoundError:
            self._secret, self.ready = secrets.token_bytes(32), True
            self.note_problem("state", None)
            return
        except (ValueError, KeyError, TypeError, AttributeError) as exc:  # UnicodeDecodeError included
            # Only a file that parses wrong is set aside. Starting empty only drops
            # notices; it never reports anything as answered.
            aside = self.path.with_name(f"{self.path.name}.unreadable-{int(time.time())}")
            try:
                os.replace(self.path, aside)
            except OSError as move:
                log_limited("state_unreadable", "Session attention state unreadable (%s) and could not be set "
                            "aside (%s); waiting", exc, move)
                self.note_problem("state", STATE_UNREADABLE)
                return
            logger.warning("Session attention state unreadable (%s); set aside as %s, starting empty", exc, aside)
            # Which replies were handled is lost with it: none issued before now is
            # delivered (a reply lives 10 minutes, and is kept HANDLED_KEEP_SECONDS more).
            self._secret, self.ready = secrets.token_bytes(32), True
            self._reset_until = self.clock() + REPLY_LIFE_SECONDS + HANDLED_KEEP_SECONDS
            self.note_problem("state", None)
            return
        except OSError as exc:
            # A passing read error: the per-Mac key and the open items stay on disk.
            log_limited("state_io", "Session attention state could not be read (%s); retrying", exc)
            self.note_problem("state", STATE_UNREADABLE)
            return
        self._secret, self._items, self._closed = secret, items, closed
        self._channels, self._handled, self._acks = channels, handled, acks
        # Marked sent before a restart, handed over or not: unknown. Never
        # reported refused or closed, and their items take no other reply;
        # once their item is gone, they stay "sent".
        open_ids = {item.id for item in items}
        self._inflight = {r: i for r, i in inflight.items() if i in open_ids}
        self._unknown, self._codex_seen = set(self._inflight.values()), dict(codex_seen)
        self._held = {i for i in held if i in open_ids}
        self._unread = self._held.intersection(unread)
        self._suppressed = {i for i in suppressed if i in open_ids}
        self._hosted_closed = set(hosted_closed).intersection(c["id"] for c in closed)
        self._prompted, self._local_prompted = prompted, local_prompted
        self._stopped, self._stop_launch, self._wake_saved = stopped, stop_launch, wake_saved
        self.ready = True
        self.note_problem("state", None)

    def _save(self) -> None:
        if not self.ready:
            return  # the file on disk is still the one to keep
        data = {"version": STATE_VERSION, "secret": self._secret.hex(),
                "items": [asdict(item) for item in self._items], "closed": self._closed,
                "channels": {str(pid): c.saved() for pid, c in self._channels.items()},
                "handled": self._handled, "inflight": self._inflight, "codex_seen": self._codex_seen,
                "held": sorted(self._held), "unread": sorted(self._unread), "suppressed": sorted(self._suppressed),
                "hosted_closed": sorted(self._hosted_closed),
                "prompted": _times_saved(self._prompted), "local_prompted": _times_saved(self._local_prompted),
                "stopped": _times_saved(self._stopped), "stop_launch": _times_saved(self._stop_launch),
                "wakers": self._wakers_saved()}
        with self._ack_lock:
            data["acks"] = dict(self._acks)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".attention-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _wakers_saved(self) -> list:
        """The wake hooks a restart must let back in: those waiting now and
        those a stopping worker let go, the newest ``MAX_WAKERS`` within their hour."""
        waiting = {(w.session, w.claude_pid, w.launch_pid, w.launched): (w.at, w.status_at)
                   for w in self._wakers if not w.done.is_set()}
        since = self.clock() - WAKE_SECONDS
        newest = sorted([entry for entry in {**self._wake_saved, **waiting}.items() if entry[1][0] > since],
                        key=lambda entry: entry[1][0])[-MAX_WAKERS:]
        return [[*identity, *times] for identity, times in newest]

    def _keep(self) -> None:
        """Save; a failure only loses restart survival."""
        try:
            self._save()
        except OSError as exc:
            log_limited("state_save", "Could not save session attention state: %s", exc)

    def _commit(self) -> None:
        """After a change: save and wake the reporter."""
        self._keep()
        self.changed.set()

    # --- lifecycle -----------------------------------------------------------

    def _close(self, items: list[Item], reason: str, *, won: tuple = ()) -> bool:
        """Close ``items`` for ``reason``; those in ``won`` were decided by the
        watch's own reply, which is then ``applied``. Any other reply still in
        flight for a closed item settles as not applied (it stays ``sent``)."""
        if not items:
            return False
        gone = {id(item) for item in items}
        self._items = [item for item in self._items if id(item) not in gone]
        won_ids = {item.id for item in won}
        for item in items:
            self._due.pop(item.id, None)
            self._due_exit.pop(item.id, None)
            self._attached.pop(item.id, None)
            self._tainted.discard(item.id)
            self._held.discard(item.id)
            self._unread.discard(item.id)
            self._suppressed.discard(item.id)
            self._offered.pop(item.id, None)
            if item.id in self._unknown:
                self._unknown.discard(item.id)
                # Its reply stays "sent" for good: whether it landed is not known.
                self._inflight = {r: i for r, i in self._inflight.items() if i != item.id}
            sent = self._sent.pop(item.id, None)
            if sent is not None and item.id in won_ids:
                self._record(sent.reply_id, "applied")
            # The service only ever saw published items; an unpublished one just ends.
            if item.published:
                self._closed.append({"id": item.id, "reason": reason if item.id not in won_ids else
                                     "answered_by_assistant" if sent is not None and sent.sender is not None
                                     else "answered_from_watch"})
                if item.job:
                    self._hosted_closed.add(item.id)
        del self._closed[:-MAX_PENDING_CLOSES]
        self._hosted_closed.intersection_update(c["id"] for c in self._closed)
        return True

    def _open(self, kind: str, provider: str, session: str, notice: dict, *, published: bool,
              tool_name: str = "", tool_key: str = "", detail: dict | None = None) -> None:
        pid = notice.get("pid", 0)
        if detail and detail.get("last_message") and notice.get("message_ref"):
            detail = {**detail, "message_ref": notice["message_ref"]}
        self._items.append(Item(_new_id(), kind, provider, session, notice["cwd"], self._at(notice), published,
                                tool_name, tool_key, {k: v for k, v in (detail or {}).items() if v},
                                pid, notice.get("entrypoint", ""), notice.get("agent_id", ""),
                                notice.get("preview_key", "") if kind == "permission" else "",
                                self._starts.get(pid, ""), title=self._titles.get(session, "")))

    # --- processes ---------------------------------------------------------------

    def _learn_start(self, pid: int) -> None:
        """Remember when ``pid``'s process began, read while it runs (outside the lock)."""
        if pid and pid not in self._starts:
            from openswap.worker import peers

            proc = peers.process(pid)
            if proc is not None:
                self._starts[pid] = proc.started

    def _alive(self, pid: int, started: str = "") -> bool:
        """Whether ``pid`` still runs the process that began at ``started``
        ("" when not known): a reused PID is not that process."""
        from openswap.process_detection import is_pid_alive

        if not is_pid_alive(pid):
            self._starts.pop(pid, None)
            return False
        if not started:
            return True
        known = self._starts.get(pid)  # read by ``refresh`` outside the lock
        return known is None or " ".join(known.split()) == " ".join(started.split())

    def _wrote(self, record: SessionRecord) -> bool:
        """Whether ``record`` was surely written by the process its PID runs now:
        both start times are known and agree."""
        known = self._starts.get(record.pid)
        return bool(record.proc_start) and known is not None and known.split() == record.proc_start.split()

    def _record_for(self, session: str, pid: int) -> SessionRecord | None:
        """The session file of ``session`` written by Claude Code process ``pid``;
        with ``pid`` 0 (unknown), the one record only when exactly one process
        runs the session."""
        records = self._records.get(session, [])
        if pid:
            return next((r for r in records if r.pid == pid), None)
        return records[0] if len(records) == 1 else None

    def _same_process(self, session: str, a: int, b: int) -> bool:
        """Whether a hook or item of process ``a`` speaks for one of ``b`` in
        ``session``. An unknown process (0) is any process only while no second
        process runs the session."""
        return a == b or ((not a or not b) and len(self._records.get(session, [])) <= 1)

    def _left_since(self, session: str, pid: int) -> float:
        """When ``pid``'s copy of the session last left ``waiting``; for an
        unknown process, the earliest of every live process's (each must agree)."""
        if pid:
            return self._left_waiting.get((session, pid), 0.0)
        pids = [r.pid for r in self._records.get(session, [])]
        return min((self._left_waiting.get((session, p), 0.0) for p in pids), default=0.0)

    def _at(self, notice: dict) -> float:
        """When the hook ran (its own clock reading), else now. Hooks are async and
        can arrive out of order; this is what orders them against each other and
        against a session file's ``statusUpdatedAt``."""
        now = self.clock()
        at = notice.get("at")
        return at if isinstance(at, (int, float)) and abs(at - now) <= MAX_HOOK_AGE_SECONDS else now

    def notice(self, notice: dict, launched: float | None = None) -> None:
        """Apply one validated notice (see ``validate_notice``) to the items; a
        Claude ``Stop`` notice's own hook began at ``launched`` (None: not known).

        Dropped while notices are off. While the settings cannot be read it is
        applied, but an item it makes due is decided only once they read again
        (``_settle``). A ``permission_prompt`` is applied against a fresh read of
        the session files, so only a prompt still waiting is published."""
        if not self._ensure_ready():
            return
        on = self.enabled()
        if on is False:
            return
        publishes = on is True
        self._learn_start(notice.get("pid", 0))
        if notice.get("provider") == "claude":
            with self._lock:
                self._seen.setdefault(notice["session_id"], {})[notice.get("pid", 0)] = self._at(notice)
        # A reply in flight is settled against what the session file says now, a Stop is told
        # from a newer turn's (``_unchanged_since``), and a prompt whose hook could not tell its
        # process is given to the one running its session now.
        if notice.get("event") == "Notification" or (notice.get("provider") == "claude" and (any(
                i.session == notice.get("session_id") for i in self._items
                if i.id in self._sent or (i.stopless and notice.get("event") == "Stop"))
                or (notice.get("event") == "UserPromptSubmit" and not notice.get("pid")))):
            self.refresh(for_notice=True)
        with self._lock:
            renamed = self._note_title(notice)
            if self._apply(notice, publishes, launched) or renamed:
                self._commit()
            elif notice["event"] in ("UserPromptSubmit", "Stop"):
                # The prompt's time: a turn ending with no Stop after a restart still opens its item.
                # The Stop's: a wake hook reconnecting after a restart still pairs with it.
                self._keep()
        if publishes:
            self._settle(enabled=True)

    def _shown(self, item: Item) -> bool:
        """Whether the item came due: published, held (``_held``), or kept from
        the phone for good (``_suppressed``)."""
        return item.published or item.id in self._held or item.id in self._suppressed

    def _owner_present(self) -> bool:
        """Outside the lock (it may run ``ioreg``): whether an item coming due now
        finds the owner at this Mac, with ``away`` on and keyboard or mouse input
        within ``AWAY_SECONDS``. While another user has this Mac's screen
        (``owns_console``) the owner is away, whatever the idle time says: it
        counts that user's input too. The switch, the screen and the idle time
        are read at most every ``IDLE_READ_SECONDS``, and a reading is used for
        no longer. An idle time that cannot be read counts as away."""
        if self._idle_seconds is None:
            return False
        now = self.clock()
        at, present = self._presence
        if 0 <= now - at < IDLE_READ_SECONDS:
            return present
        switches = self.switches()
        present = False
        if switches.away or not switches.readable:
            console = self._owns_console() if self._owns_console is not None else True
            if console is None:
                log_limited("console_unreadable", "Who has this Mac's screen cannot be read; session notices "
                            "follow its idle time alone")
            if console is not False:
                idle = self._idle_seconds()
                if idle is None:
                    log_limited("idle_unreadable", "This Mac's idle time cannot be read; session notices go out "
                                "as if the owner were away")
                present = idle is not None and idle < AWAY_SECONDS
        self._presence = (now, present)
        return present

    def _settle(self, *, enabled: bool = False) -> None:
        """Decide the items that came due (``_held``), outside the lock: with the
        owner away from this Mac they are published; with the owner here
        (``_owner_present``) a prompt or question stays held until they leave,
        and a finished or idle turn is kept from the phone for good
        (``_suppressed``). Nothing is decided while the settings cannot be read
        (``_unread``); a Claude idle item that waited for them, and whose session
        is no longer idle once they read again, is neither published nor kept
        back: it comes due again as one never published.
        ``enabled``: the caller's own read of the settings just found notices on."""
        with self._lock:
            # A held prompt already answered at the Mac (awaiting its close) never goes.
            if self._held <= self._due.keys():
                return
        if not enabled and self.enabled() is not True:
            with self._lock:
                if not self._held <= self._unread:
                    self._unread |= self._held
                    self._commit()
            return
        present = self._owner_present()
        with self._lock:
            decided = [i for i in self._items if i.id in self._held and i.id not in self._due
                       and not (present and i.kind in ("permission", "question"))]
            for item in decided:
                self._held.discard(item.id)
                if item.id in self._unread:
                    self._unread.discard(item.id)
                    if item.kind == "idle" and not self._still_idle(item):
                        continue
                if present:
                    self._suppressed.add(item.id)
                else:
                    item.published = True
            if decided:
                self._commit()

    def _note_title(self, notice: dict) -> bool:
        """Remember the conversation's name for its next items; whether an open item changed."""
        session, title = notice["session_id"], notice.get("title", "")
        if not title:
            return False  # not named yet, or not said: an earlier name stands
        self._titles.pop(session, None)
        self._titles[session] = title
        while len(self._titles) > MAX_TITLES:
            del self._titles[next(iter(self._titles))]
        stale = [i for i in self._items if i.session == session and i.title != title]
        for item in stale:
            item.title = title
        return any(i.published for i in stale)

    def _apply(self, notice: dict, publishes: bool, launched: float | None = None) -> bool:
        """One notice; an item it makes due is held (``_held``) for ``_settle``.
        ``publishes``: whether the settings read."""
        if notice["provider"] == "codex":
            return self._apply_codex(notice, publishes)
        event, session, at = notice["event"], notice["session_id"], self._at(notice)
        pid = notice.get("pid", 0)
        key = (session, pid)
        if pid and event != "SessionEnd" and at < self._left.get(key, -math.inf):
            return False  # a late hook of a turn its process has since left
        # Only this process's items: the same session may run in another process too.
        mine = [i for i in self._items if i.provider == "claude" and i.session == session
                and self._same_process(session, i.pid, pid)]
        prompts = [i for i in mine if i.kind in ("permission", "question")]
        tool_name = notice.get("tool_name", "")
        record = self._record_for(session, pid)
        if event == "PermissionRequest":
            # A subagent asking again has moved past a prompt the watch denied.
            moved_on = self._agent_moved_on(prompts, notice.get("agent_id", ""), at, notice.get("tool_key", ""))
            if at < self._left_since(session, pid):
                return moved_on  # its prompt was already answered (a decline faster than this hook)
            if tool_name == QUESTION_TOOL:
                self._open("question", "claude", session, notice, published=False, tool_name=tool_name,
                           tool_key=notice.get("tool_key", ""), detail={"questions": notice.get("questions", [])})
            else:
                self._open("permission", "claude", session, notice, published=False, tool_name=tool_name,
                           tool_key=notice.get("tool_key", ""),
                           detail={"tool_name": tool_name, "description": notice.get("description", "")})
                self._pair(session)
            self._take_shown(self._items[-1])
            return True
        if event == "Notification":
            kind = notice.get("notification_type")
            if kind == "permission_prompt":
                recorded = [i for i in prompts if not self._shown(i)]
                shown_at = at - PROMPT_NOTICE_SECONDS
                changed = False
                if record is not None and record.status in NOT_WAITING:
                    # The status answers only the calls recorded before it was set. A
                    # status set before this dialog showed is older than the dialog,
                    # which then still waits; one set since closed it.
                    answered = [i for i in recorded if i.created_at <= record.status_at]
                    changed = self._close(answered, "answered_on_mac")
                    recorded = [i for i in recorded if i not in answered]
                    if record.status_at >= shown_at - PROMPT_MATCH_SECONDS and not any(
                            abs(i.created_at - shown_at) <= PROMPT_MATCH_SECONDS for i in recorded):
                        return changed
                # A call whose own notice is overdue ended before it (answered fast).
                ended = [i for i in recorded if i.created_at < shown_at - PROMPT_MATCH_SECONDS]
                changed = self._close(ended, "answered_on_mac") or changed
                match = sorted((i for i in recorded if i not in ended
                                and abs(i.created_at - shown_at) <= PROMPT_MATCH_SECONDS),
                               key=lambda i: abs(i.created_at - shown_at))[:1]
                if match:
                    self._held.add(match[0].id)
                    return True
                if any(self._shown(i) for i in prompts):
                    # This prompt's notice again: a queued subagent dialog gets a
                    # second one when it finally shows. The owner already knows.
                    return changed
                # A prompt whose PermissionRequest never reached us (or a notice
                # delay other than Claude Code's default): a notice without detail.
                question = record is not None and record.waiting_for == "input needed"
                # Dated when its dialog showed, like a recorded call.
                self._open("question" if question else "permission", "claude", session,
                           {**notice, "at": shown_at}, published=False)
                self._held.add(self._items[-1].id)
                return True
            if kind == "idle_prompt":
                if at < self._prompted.get(key, 0.0):
                    return False
                said_at, said, ref = self._last_message.get(key, (0.0, "", ""))
                # A reply from before the latest prompt belongs to an older turn (an
                # Esc-interrupted turn has no Stop of its own).
                last = said if said_at > self._prompted.get(key, 0.0) else ""
                notice = {**notice, "message_ref": ref if last else ""}
                idle = next((i for i in mine if i.kind == "idle"), None)
                if idle is not None:
                    # Still idle: a new item only for a turn that ended since it opened.
                    return said_at > idle.created_at and self._idle_again(idle, notice, last)
                self._open("idle", "claude", session, notice, published=False, detail={"last_message": last})
                self._held.add(self._items[-1].id)
                return True
            return False
        if event == "Stop":
            changed = False
            if at > self._stopped.get(key, -math.inf):
                self._stopped.pop(key, None)
                self._stopped[key] = at
                self._stop_launch.pop(key, None)
                if launched is not None:
                    self._stop_launch[key] = launched
                for oldest in list(self._stopped)[:-MAX_LAST_MESSAGES]:
                    del self._stopped[oldest]
                    self._stop_launch.pop(oldest, None)
                # Those that can pair with no Stop from this one on (``_paired``).
                self._release([w for w in self._wakers_of(session, pid)
                               if w.at < at - PAIR_SECONDS or not self._started_for_stop(key, w.launched)])
                self.changed.set()
            if at > self._prompted.get(key, 0.0):
                if notice.get("last_message"):
                    self._last_message.pop(key, None)
                    self._last_message[key] = (at, notice["last_message"], notice.get("message_ref", ""))
                    for oldest in list(self._last_message)[:-MAX_LAST_MESSAGES]:
                        del self._last_message[oldest]
                changed = self._turn_ended({**notice, "at": at}, notice.get("last_message", ""))
            # The main thread's turn ended: its own prompts were answered. A
            # background subagent's prompt may still wait, and a late Stop of an
            # earlier turn says nothing about this turn's prompts.
            ended = self._await_allowed([i for i in prompts if not i.agent and i.created_at <= at])
            # A Stop follows a channel deny (a "No" at the Mac fires none).
            return self._close(ended, "answered_on_mac", won=self._won(ended, at, "deny")) or changed
        if event == "SubagentStop":
            # That subagent ended (a "No" or Esc on its prompt ends it too): its
            # prompts are gone. Another subagent's, or the main thread's, may still wait.
            agent = notice.get("agent_id", "")
            ended = self._await_allowed([i for i in prompts if agent and i.agent == agent and i.created_at <= at])
            return self._close(ended, "answered_on_mac", won=self._won(ended, at, "deny"))
        if event == "UserPromptSubmit":
            prompt = notice.get("prompt_kind")
            if prompt == "end":
                return False  # /clear or /exit: SessionEnd closes the items as session_ended
            self._note_prompt(key, at, local=prompt == "local")
            if not pid and record is not None and self._read_at:
                # A hook that could not tell its process speaks for the one process running the session.
                self._note_prompt((session, record.pid), at, local=prompt == "local")
            if prompt == "task":
                # A background task's result starting a turn: the owner did
                # nothing, and a subagent's prompt may still be waiting. Or the
                # turn a wake hook started with the watch's message, which names it.
                return self._woken(mine, notice.get("reply", ""), at)
            if prompt == "channel":
                # OpenSwap's own channel turn: the watch's message reached the idle
                # item it was sent to. It answers no subagent's prompt; a main-thread
                # prompt still open is stale.
                delivered = [i for i in mine if i.kind == "idle" and notice.get("reply")
                             and self._sent.get(i.id) is not None and self._sent[i.id].token == notice["reply"]]
                stale = [i for i in prompts if not i.agent and i.created_at <= at]
                changed = self._close(delivered, "answered_from_watch", won=delivered)
                return self._close(stale, "answered_on_mac") or changed
            # The owner typed (a slash command too): no text from the watch goes into it.
            # A hook paired with a Stop after it stays: this notice came late.
            paired = self._paired(session, pid)
            self._release([w for w in self._wakers_of(session, pid) if w is not paired])
            return self._close([i for i in mine if i.created_at <= at], "answered_on_mac")
        if event == "SessionEnd":
            self._forget(key, at)
            self._release(self._wakers_of(session, pid))
            return self._close(mine, "session_ended")
        # PostToolUse / PostToolUseFailure: the prompt for that call was answered.
        agent, call = notice.get("agent_id", ""), notice.get("tool_key", "")
        if tool_name == QUESTION_TOOL:
            # Its own question only: another agent's is still open. Among one
            # agent's, the questions decide (the answers join the input).
            mine = [i for i in prompts if i.kind == "question" and i.agent == agent]
            match = [i for i in mine if call and i.tool_key == call][:1]
            if not match:
                # Not provably this question: it closes, but no answer is claimed for it.
                return self._close(mine if len(mine) == 1 else [], "answered_on_mac")
            return self._close(match, "answered_on_mac", won=self._won(match, at, notice.get("answers") or None))
        same_tool = [i for i in prompts if i.kind == "permission" and i.tool_name == tool_name and i.agent == agent]
        # Another call of the same tool finishing (another agent, a parallel
        # call) says nothing about this prompt: only its own input matches.
        match = [i for i in same_tool if i.tool_key == call][:1] if call else same_tool[:1]
        moved_on = self._agent_moved_on(prompts, agent, at, call)
        # The call ran: an allow from the watch, if it decided the prompt (a
        # failing call was still allowed).
        return self._close(match, "answered_on_mac", won=self._won(match, at, "allow")) or moved_on

    def _await_allowed(self, ended: list[Item]) -> list[Item]:
        """``ended`` (prompts whose turn or subagent ended) without those whose
        outcome waits on the call's own PostToolUse, which may still be on its
        way. One the watch allowed closes ``SESSION_END_GRACE_SECONDS`` after this
        event unless it comes, whether or not an answer was already due; the
        session waiting again meanwhile is another dialog: it never keeps it
        open. One whose waiting hook took the watch's deny settles at the end of
        its own grace (``_hook_denied``)."""
        waiting = [i for i in ended if self._sent_action(i) == "allow"]
        for item in waiting:
            self._due[item.id] = self.clock() + SESSION_END_GRACE_SECONDS
            self._due_exit[item.id] = math.inf
        return [i for i in ended if i not in waiting and not self._hook_denied(i)]

    def _turn_ended(self, notice: dict, last: str) -> bool:
        """A turn of the notice's process ended at its ``at`` (its ``Stop``) while
        the session stays idle, with ``last`` its last message: a turn the owner
        did not start (a background task's result) makes what the owner saw out
        of date (``_idle_again``); on a surface without an idle notice, the
        session's idle item opens, and comes due (``tick``) once it has stayed
        idle for ``IDLE_NOTICE_SECONDS``. An idle item opened with no ``Stop``
        (``_open_stopless``), whose session file says what it said then, stands
        for this turn, whose ``Stop`` came late: it takes this turn's last
        message, and no new item opens."""
        session, pid, at = notice["session_id"], notice.get("pid", 0), notice["at"]
        mine = [i for i in self._items if i.provider == "claude" and i.kind == "idle" and i.session == session
                and self._same_process(session, i.pid, pid)]
        own = next((i for i in mine if i.stopless and self._unchanged_since(i)), None)
        if own is not None:
            own.stopless = False
            if last:
                own.detail = {"last_message": last}
                if notice.get("message_ref"):
                    own.detail["message_ref"] = notice["message_ref"]
            return True
        idle = next((i for i in mine if i.created_at < at), None)
        if idle is not None:
            return self._idle_again(idle, notice, last)
        if notice.get("entrypoint") in NO_IDLE_NOTICE and not mine:
            self._open("idle", "claude", session, notice, published=False, detail={"last_message": last})
            return True
        return False

    def _note_prompt(self, key: object, at: float, *, local: bool = False) -> None:
        """Record a prompt of ``key`` at ``at``, ``local`` for a built-in command
        that starts no turn. Only a newer one moves ``key`` last, so the cap
        forgets the least recently prompted first."""
        if at >= self._prompted.get(key, -math.inf):
            self._prompted.pop(key, None)
            self._prompted[key] = at
            if local:
                self._local_prompted[key] = at
            for oldest in list(self._prompted)[:-MAX_LAST_MESSAGES]:
                del self._prompted[oldest]
                self._local_prompted.pop(oldest, None)

    def _unchanged_since(self, item: Item) -> bool:
        """Whether no turn began in the item's process since it opened: no prompt
        seen since, and its session file still says the status the item opened at
        (``_open_stopless`` dates it by that status)."""
        record = self._record_for(item.session, item.pid)
        return (self._prompted.get((item.session, item.pid), 0.0) < item.created_at and record is not None
                and record.status == "idle" and record.status_at <= item.created_at)

    def _stop_again(self, item: Item) -> bool:
        """What the latest ``Stop`` of the item's process does now that the item
        no longer holds a wake hook's message: it ended a turn after the latest
        prompt that this item cannot stand for."""
        key = (item.session, item.pid)
        at = self._stopped.get(key)
        if at is None or at <= self._prompted.get(key, 0.0):
            return False
        said_at, said, ref = self._last_message.get(key, (0.0, "", ""))
        return self._turn_ended({"session_id": item.session, "pid": item.pid, "cwd": item.cwd,
                                 "entrypoint": item.entrypoint, "at": at, "message_ref": ref if said_at == at else ""}, said if said_at == at else "")

    def _woken(self, mine: list[Item], reply: str, at: float) -> bool:
        """A ``<task-notification>`` prompt of the items' process, at ``at``,
        naming the wake hook text ``reply`` ("" for none). Its idle item whose
        message that is closes from the watch. One whose message another text
        named, after it was handed over, holds it no longer: its turn's
        ``Stop``, or the latest one if that came first, supersedes it."""
        held = [i for i in mine if i.kind == "idle" and self._hook_message(i)]
        delivered = [i for i in held if reply and self._sent[i.id].token == reply and at >= self._sent[i.id].at]
        missed = [i for i in held if reply and i not in delivered and at >= self._sent[i.id].at]
        for item in missed:
            self._sent[item.id].mismatch = True
            log_limited("wake_mismatch", "A woken turn's prompt did not name the text its wake hook was given")
        changed = self._close(delivered, "answered_from_watch", won=delivered)
        for item in delivered + missed:
            changed = self._stop_again(item) or changed
        return changed

    def _holding(self, item: Item) -> bool:
        """Whether a wake hook's message to the item still waits for its own
        turn's prompt (``_woken``): not past the hour after it was handed over,
        and no other text named in its place."""
        sent = self._sent.get(item.id)
        return (self._hook_message(item) and not sent.mismatch
                and self.clock() - sent.at < WAKE_SECONDS)

    def _idle_again(self, idle: Item, notice: dict, last: str) -> bool:
        """The session is idle after another turn: the item the owner saw closes
        as ``superseded`` and a new one (a new ID) stands for this turn, so a
        message sent to the old one can never land after a turn it did not see.
        One whose message a wake hook took stays while it holds it (``_holding``):
        that turn's prompt can come after its ``Stop``. The new one comes due at
        once if the old one was published or held, and otherwise (one kept from
        the phone too) as any idle item does, ``IDLE_NOTICE_SECONDS`` after it opens."""
        if self._holding(idle):
            return False
        due = idle.published or idle.id in self._held
        self._close([idle], "superseded")
        self._open("idle", "claude", idle.session, {**notice, "cwd": idle.cwd, "pid": idle.pid,
                                                   "entrypoint": idle.entrypoint}, published=False,
                   detail={"last_message": last})
        if due:
            self._held.add(self._items[-1].id)
        return True

    def _apply_codex(self, notice: dict, publishes: bool) -> bool:
        """One Codex hook. ``Stop``, ``UserPromptSubmit`` and ``Interrupt`` run
        only for a thread the owner works in (Codex runs ``SubagentStop`` for a
        subagent and no hook for its own helper threads), so they open and
        close that thread's items only; a subagent's approval is its own."""
        event, thread, at = notice["event"], notice["session_id"], self._at(notice)
        mine = [i for i in self._items if i.provider == "codex" and i.session == thread and i.entrypoint != "codex-rpc"]
        own = [i for i in mine if i.agent == notice.get("agent_id", "")]
        prompts = [i for i in own if i.kind == "permission"]
        tool_name = notice.get("tool_name", "")
        if event == "PermissionRequest":
            # A native prompt can arrive before this async hook. Pair one hook with one request.
            key = notice.get("preview_key")
            if key and not notice.get("agent_id"):
                native = next((i for i in self._items if i.entrypoint == "codex-rpc" and i.session == thread
                               and i.preview_key == key and not i.tool_name), None)
                if native is not None:
                    native.tool_name = tool_name
                    return True
            self._open("permission", "codex", thread, notice, published=False, tool_name=tool_name,
                       tool_key=notice.get("tool_key", ""),
                       detail={"tool_name": tool_name, "description": notice.get("description", "")})
            return True
        if event == "PostToolUse":
            key = notice.get("tool_key", "")
            return self._close([i for i in prompts if i.tool_name == tool_name and i.tool_key == key][:1],
                               "answered_on_mac")
        if event == "SessionEnd":
            self._prompted.pop(thread, None)
            return self._close(mine, "session_ended")
        if event == "Stop":
            changed = self._close([i for i in prompts if i.created_at <= at], "answered_on_mac")
            if at < self._prompted.get(thread, 0.0) or any(i.kind == "finished" and i.created_at > at for i in own):
                return changed  # a late Stop of an earlier turn
            finished = [i for i in own if i.kind == "finished"]
            self._close(finished, "superseded")
            self._open("finished", "codex", thread, notice, published=False, tool_key=notice.get("tool_key", ""),
                       detail={"last_message": notice.get("last_message", "")})
            if not publishes and any(i.published for i in finished):
                # A turn replacing one the phone dropped is decided as soon as the settings read again.
                self._held.add(self._items[-1].id)
            return True
        if event == "UserPromptSubmit":
            self._note_prompt(thread, at)
            return self._close([i for i in own if i.created_at <= at], "answered_on_mac")
        # Interrupt: Esc or "No" at the prompt ends the turn.
        return self._close([i for i in prompts if i.created_at <= at], "answered_on_mac")

    def refresh(self, *, for_notice: bool = False) -> None:
        """Read the session files and Codex's log (outside the lock) and apply what they say.

        ``for_notice``: a notice the settings already let through needs this
        read, so the settings are not read again."""
        if not self._ensure_ready():
            return
        with self._lock:
            idle = not self._items and not self._channels
        if idle and not for_notice and not self.enabled():
            return  # notices off and nothing open: nothing to read for
        # One read at a time, so an older read is never applied after a newer one.
        with self._refresh_lock:
            if self._read_records is not None:
                read_at = self.clock()
                try:
                    records, complete = self._read_records()
                except Exception as exc:  # noqa: BLE001 - an unreadable folder must not stop notices
                    logger.debug("Session files unreadable: %s", exc)
                else:
                    records = list(records.values()) if isinstance(records, dict) else list(records)
                    with self._lock:
                        pids = {r.pid for r in records} | {i.pid for i in self._items if i.pid}
                    for pid in pids:
                        self._learn_start(pid)  # never under the lock: ``ps`` can stall
                    self.observe(records, complete, read_at)
            self._observe_codex_answers()

    def _observe_codex_answers(self) -> None:
        """Close the Codex approvals a person has answered since they were asked:
        each logged answer closes the oldest approval on its thread asked before
        it, once."""
        if self._read_codex_answers is None:
            return
        with self._lock:
            threads: dict[str, float] = {}
            for item in self._items:
                if item.provider == "codex" and item.kind == "permission" and item.entrypoint != "codex-rpc":
                    thread = item.agent or item.session
                    threads[thread] = min(item.created_at, threads.get(thread, math.inf))
            if not threads:
                self._codex_seen.clear()
                return
        try:
            answers = self._read_codex_answers(threads)
        except Exception as exc:  # noqa: BLE001 - without Codex's log, the thread's next event closes it
            logger.debug("Codex's log unreadable: %s", exc)
            return
        with self._lock:
            answered: list[Item] = []
            for thread, rows in answers.items():
                for row, at in sorted(rows, key=lambda r: r[1]):
                    if row in self._codex_seen:
                        continue
                    self._codex_seen[row] = at
                    asked = sorted((i for i in self._items if i.provider == "codex" and i.kind == "permission" and i.entrypoint != "codex-rpc"
                                    and (i.agent or i.session) == thread and i.created_at <= at
                                    and i not in answered), key=lambda i: i.created_at)
                    answered.extend(asked[:1])
            oldest = min(threads.values()) - 1
            self._codex_seen = {row: at for row, at in self._codex_seen.items() if at >= oldest}
            if self._close(answered, "answered_on_mac"):
                self._commit()

    def observe(self, records, complete: bool, read_at: float | None = None) -> None:
        """Apply the running sessions' records (a list, or a dict by session ID),
        as read from every managed config home at ``read_at`` (None: now). ``complete`` is False when a
        record could not be read: then no session counts as gone for want of
        its record. One session can run in several Claude Code processes; each
        process's record speaks only for that process's items.

        - A prompt whose session has left ``waiting`` since the prompt was
          recorded was answered at the Mac (Allow, No, Esc). It closes after
          ``SESSION_END_GRACE_SECONDS``, unless the session ends meanwhile (an
          exit or ``/clear`` is never an answer). An idle item is not closed
          here: a turn the owner did not type (OpenSwap's channel, a
          background task) also leaves ``idle``.
        - A session whose record went away, or whose Claude Code process
          ended, closes its items as ``session_ended``.
        """
        records = list(records.values()) if isinstance(records, dict) else list(records)
        with self._lock:
            now = self.clock()
            read_at = now if read_at is None else read_at
            self._read_at = now if complete else 0.0
            changed = False
            live: dict[str, list[SessionRecord]] = {}
            for record in records:
                if self._alive(record.pid, record.proc_start):  # a stale file whose PID now runs another process says nothing
                    live.setdefault(record.session_id, []).append(record)
            open_sessions = {i.session for i in self._items if i.provider == "claude"}
            open_procs = {(i.session, i.pid) for i in self._items if i.provider == "claude"}
            # Only running sessions and those with items are kept: nothing grows with every session ever seen.
            self._records = live
            if complete:
                self._first_status = {k: at for k, at in self._first_status.items() if k[0] in live}
            for record in [r for rs in live.values() for r in rs]:
                self._first_status.setdefault((record.session_id, record.pid), record.status_at)
            moved = False  # the status time a crash lets a waiting hook back in with (``_wakers_saved``)
            for waker in [w for w in self._wakers if not w.done.is_set()]:
                moved = self._follow_status(waker, self._record_for(waker.session, waker.claude_pid)) or moved
            keep = {r.pid for r in records} | {i.pid for i in self._items} | set(self._channels)
            # In place: IPC threads add to it without this lock.
            for pid in [pid for pid in list(self._starts) if pid not in keep]:
                self._starts.pop(pid, None)
            self._seen = {s: seen for s, seen in self._seen.items() if s in open_sessions}
            for record in [r for rs in live.values() for r in rs]:
                if record.session_id in open_sessions:
                    self._seen.setdefault(record.session_id, {})[record.pid] = now
            self._known = {s for s in self._known if s in open_sessions} | set(live)
            procs = {(r.session_id, r.pid) for rs in live.values() for r in rs}
            # A process that no longer runs a session it ran (it ended, or /clear moved it)
            # keeps nothing of that session's turns, open item or not, SessionEnd or not. A
            # read missing a record shows that only when the process runs another session or none.
            # A stale file whose start time is unknown may name a reused PID: no evidence.
            pids = {r.pid for rs in live.values() for r in rs if self._wrote(r)}
            left = {k for k in self._known_procs - procs if complete or k[1] in pids or not self._alive(k[1])}
            for key in left:
                self._forget(key, read_at)
            self._known_procs = {k for k in self._known_procs
                                 if k in open_procs or (not complete and k not in left)} | procs
            self._left_waiting = {k: t for k, t in self._left_waiting.items()
                                  if k[0] in live or k[0] in open_sessions}
            self._busy_at = {k: t for k, t in self._busy_at.items() if k[0] in live or k[0] in open_sessions}
            for record in [r for rs in live.values() for r in rs]:
                key = (record.session_id, record.pid)
                if record.status in NOT_WAITING and record.status_at:
                    self._left_waiting[key] = max(record.status_at, self._left_waiting.get(key, 0.0))
                if record.status == "busy":
                    self._busy_at[key] = max(record.status_at, self._busy_at.get(key, 0.0))
            # A channel request whose session has stopped waiting since lost its prompt.
            self._requests = [r for r in self._requests if r.at >= self._left_since(r.session, r.claude_pid)]
            for pid in [pid for pid in self._channels if not self._alive(pid)]:
                del self._channels[pid]  # that Claude Code process ended: its registration with it
                changed = True
            if changed:
                self._note_contested()
            won = []
            ended = []
            for item in [i for i in self._items if i.provider == "claude"]:
                mine = live.get(item.session, [])
                if item.pid:
                    record = next((r for r in mine if r.pid == item.pid), None)
                    gone = not self._alive(item.pid, item.started) or (item.session, item.pid) in left
                else:
                    record = None
                    gone = not mine and complete and item.session in self._known
                if gone:
                    ended.append(item)
                    continue
                if item.kind not in ("permission", "question"):
                    continue
                if item.pid:
                    answered = record is not None and record.status in NOT_WAITING and (
                        record.status_at > item.created_at)
                    exit_at = record.status_at if answered else 0.0
                else:
                    # No process recorded: every live process of the session must agree.
                    answered = bool(mine) and all(r.status in NOT_WAITING and r.status_at > item.created_at
                                                  for r in mine)
                    exit_at = min((r.status_at for r in mine), default=0.0) if answered else 0.0
                    record = mine[0] if answered and len(mine) == 1 else None
                if not answered:
                    continue
                sent = self._sent.get(item.id)
                if sent is not None and record is not None:
                    if sent.exit_at is None:
                        sent.exit_at = record.status_at
                        if self._hook_denied(item):
                            # Its grace runs from here too, if that ends later.
                            self._due[item.id] = max(self._due.get(item.id, 0.0), now + SESSION_END_GRACE_SECONDS)
                    if self._hook_denied(item):
                        continue
                    # The dialog closed: approved (busy) or declined (idle; a channel's deny).
                    if self._won([item], record.status_at, "allow" if record.status == "busy"
                                 else "" if sent.hook else "deny"):
                        won.append(item)
                        continue
                if not self._shown(item):
                    changed = self._close([item], "answered_on_mac") or changed
                elif item.id not in self._due:
                    self._due[item.id] = now + SESSION_END_GRACE_SECONDS
                    self._due_exit[item.id] = exit_at
            for item in ended:
                key = (item.session, item.pid)
                self._forget(key, read_at)
                self._known_procs.discard(key)
                if not live.get(item.session):
                    self._known.discard(item.session)
            changed = self._close(ended, "session_ended") or changed
            changed = self._close(won, "answered_from_watch", won=won) or changed
            if changed:
                self._commit()
            elif moved:
                self._keep()

    def _poll_codex(self):
        switches = self.switches()
        with self._lock:
            cutoff = self.clock() - CODEX_ITEM_SECONDS
            wanted = {s for s, at in self._prompted.items() if isinstance(s, str) and at > cutoff}
            wanted.update(i.session for i in self._items if i.provider == "codex" and not i.agent
                          and i.entrypoint != "codex-rpc" and i.created_at > cutoff)
        self.codex.poll(wanted if switches.readable and self._replies_on(switches) else set())
        with self._lock:
            native = {i.tool_key: i for i in self._items if i.entrypoint == "codex-rpc"}
            gone = [i for key, i in native.items() if key not in self.codex.prompts]
            disconnected = [i for i in gone if i.session not in self.codex.threads or i.id in self._sent]
            changed = self._close(disconnected, "unknown")
            changed = self._close([i for i in gone if i not in disconnected], "answered_on_mac") or changed
            for key, prompt in self.codex.prompts.items():
                if key not in native:
                    cwd = self.codex.threads[prompt.thread][0]
                    # If the hook has already announced this command, keep its public occurrence ID.
                    hook = next((i for i in self._items if prompt.hook_key and i.provider == "codex"
                                 and i.session == prompt.thread and not i.agent and i.kind == "permission"
                                 and i.entrypoint != "codex-rpc" and i.preview_key == prompt.hook_key), None)
                    if hook is None:
                        self._open(prompt.kind, "codex", prompt.thread,
                                   {"cwd": cwd, "entrypoint": "codex-rpc", "preview_key": prompt.hook_key},
                                   published=False, tool_key=key, detail=prompt.detail)
                    else:
                        hook.entrypoint, hook.tool_key, hook.detail = "codex-rpc", key, prompt.detail
                        # Mobile caches detail by item, kind and creation timestamp.
                        hook.created_at = max(self.clock(), hook.created_at + 0.001)
                    changed = True
            if changed:
                self._commit()

    def tick(self) -> None:
        """Close the answers whose grace has passed; end the Codex items whose
        process ended, and a hosted session's items once it is gone (a restart
        ends it), expire old ones, and decide (``_settle``) those still open
        after their wait along with those already held. Notices, or both reply
        switches, turned off release every waiting hook, without a reply."""
        if self.codex is not None:
            self._poll_codex()
        with self._lock:
            waiting = [w for w in self._waiters + self._wakers if not w.done.is_set()]
        if waiting:
            switches = self.switches()
            # Unreadable is not off: the hooks wait, and the gate refuses replies meanwhile.
            if switches.readable and not self._replies_on(switches):
                for waiter in waiting:
                    waiter.done.set()
        with self._lock:
            now = self.clock()
            due = [i for i in self._items if self._due.get(i.id, now + 1) <= now]
            for item in list(due):
                # Their own signals (PostToolUse, SubagentStop, Stop) close them.
                if self._waiting_again(item):
                    due.remove(item)
                    del self._due[item.id]
                    self._due_exit.pop(item.id, None)
            # A hook's deny the call's own signal did not answer within its grace, whose
            # dialog was seen to close as the watch's deny reached it, was the watch's.
            changed = self._close(due, "answered_on_mac", won=[
                i for i in due if self._hook_denied(i) and self._sent[i.id].exit_at is not None
                and self._won([i], now, "deny")])
            # A wake hook's message whose turn never named it within the hour holds it no longer.
            for item in [i for i in self._items if self._hook_message(i) and not self._holding(i)]:
                changed = self._stop_again(item) or changed
            codex = [i for i in self._items if i.provider == "codex"]
            ended = [i for i in codex if i.pid and not self._alive(i.pid, i.started)]
            ended += [i for i in self._items if i.job and (self.hosted is None or self.hosted.get(i.job) is None)]
            changed = self._close(ended, "session_ended") or changed
            expired = [i for i in codex if i not in ended and now - i.created_at >= CODEX_ITEM_SECONDS]
            changed = self._close(expired, "expired") or changed
            waited = [i for i in self._items if i.provider == "codex" and not self._shown(i)
                      and now - i.created_at >= (CODEX_FINISHED_SECONDS if i.kind == "finished"
                                                 else CODEX_PROMPT_SECONDS)]
            waited += [i for i in self._items if i.provider == "claude" and i.kind == "idle" and not self._shown(i)
                       and now - i.created_at >= IDLE_NOTICE_SECONDS and self._still_idle(i)]
            waited += self._open_stopless(now)
            self._held.update(i.id for i in waited)
            if changed or waited:
                self._commit()
        self._settle()

    def clear(self) -> None:
        """Notices were turned off: drop every item of the owner's own sessions,
        and their closes, without reporting them. A hosted session's items stay,
        unreported: its prompts still wait (it ends at its deadline), and they
        are reported again once notices are back on. Their closes stay too, and
        go out with their reasons, notices on or off."""
        with self._lock:
            hosted = [i for i in self._items if i.job]
            kept = [c for c in self._closed if c["id"] in self._hosted_closed]
            if len(self._items) > len(hosted) or len(self._closed) > len(kept) or self._last_message or self._prompted:
                self._items, self._closed, self._last_message, self._due = hosted, kept, {}, {}
                # Hooks are dropped while off: what is known of a turn goes stale.
                self._prompted, self._local_prompted, self._stopped, self._stop_launch = {}, {}, {}, {}
                self._due_exit = {}
                self._attached, self._requests = {}, []
                self._sent = {key: sent for key, sent in self._sent.items() if any(i.id == key for i in hosted)}
                # A reply whose hand-over is unknown stays "sent"; one in hand-over settles there.
                self._inflight = {r: i for r, i in self._inflight.items() if i not in self._unknown}
                self._unknown = set()
                self._tainted.clear()
                self._held.clear()
                self._unread.clear()
                self._suppressed.clear()
                self._commit()

    # --- sessions the worker hosts (plan 030) ----------------------------------

    def host_sessions(self, hub) -> None:
        """Take the events of the sessions ``hub`` (a ``SessionHub``) hosts, and deliver their replies."""
        self.hosted = hub
        hub.subscribe(self.session_event)

    def session_event(self, event) -> None:
        """One event of a hosted session (``claude_session``), in order. Its items
        open published at once (the away switch never holds them): an ``idle``
        item at each turn's end, one ``question`` or ``permission`` item per
        prompt, several at once. The ``idle`` item closes ``superseded`` when a
        turn starts without a message, a prompt's when Claude Code withdraws it
        (its reply, written but not acted on, is then ``item_closed``) or as
        answered once Claude Code acts on its reply (``applied``), and all of
        them ``session_ended`` when the session ends."""
        from openswap.worker.claude_session import (
            Ended, Idle, PromptApplied, PromptAsked, PromptWithdrawn, TurnStarted,
        )

        if isinstance(event, Idle):
            self._hosted_idle(event)
        elif isinstance(event, PromptAsked):
            self._hosted_prompt(event)
        else:
            with self._lock:
                items = [i for i in self._items if i.job == event.job_id]
                if isinstance(event, TurnStarted):
                    items = [i for i in items if i.kind == "idle"]
                elif isinstance(event, (PromptWithdrawn, PromptApplied)):
                    items = [i for i in items if i.kind != "idle" and i.tool_key == event.request_id]
                if isinstance(event, PromptApplied):
                    changed = self._close(items, "answered_from_watch", won=items)
                else:
                    if isinstance(event, PromptWithdrawn):
                        for item in items:
                            if item.id in self._sent:
                                self._record(self._sent[item.id].reply_id, "item_closed")
                    changed = self._close(items, "session_ended" if isinstance(event, Ended) else "superseded")
                if changed:
                    self._commit()

    def _hosted_idle(self, event) -> None:
        session = self.hosted.get(event.job_id) if self.hosted is not None else None
        if session is None or not self._ensure_ready():
            return  # it ends: nothing takes a message any more
        original = event.last_message or ""
        preview = masked_text(original, DETAIL_CAPS["last_message"])
        ref = ""
        if preview and original != preview:
            from openswap.worker.session_message import capture

            ref = secrets.token_hex(16)
            try:
                capture(self.backup_root, ref, original, preview)
            except OSError as exc:
                log_limited("message_capture", "A session's whole answer could not be kept: %s", exc)
        with self._lock:
            ended = [i for i in self._items if i.job == event.job_id and i.kind == "idle"]
            # Still open, an idle item's own message started the turn that just ended.
            self._close(ended, "superseded", won=[i for i in ended if i.id in self._sent])
            self._open("idle", "claude", event.job_id, {"cwd": session.cwd, "message_ref": ref}, published=True,
                       detail={"last_message": preview})
            self._items[-1].job = event.job_id
            self._commit()

    def _hosted_prompt(self, event) -> None:
        """A hosted session's prompt opens an item only while notices, details and
        the replies of whoever started it are on (an assistant's, or Slack's:
        ``_steered``) and a report will carry the item, whether or
        not the service can be reached now (``reports_session``: a pairing
        that is not final, a registration holding the service's acknowledgements of
        "attention", "attention_origin" and "hosted_sessions" whose reports the service
        takes, and the job bound in that pairing's journal). Otherwise it is denied at once
        and opens no item, even while the owner's own replies are on. Once open, it
        waits whatever goes off later, until it is answered or the session ends."""
        from openswap.redact import holds_credential

        session = self.hosted.get(event.job_id) if self.hosted is not None else None
        if session is None:
            return  # it ends, denying what waits
        switches = self.switches()
        if not (self.reports_session(event.job_id) and self._ensure_ready() and switches.readable and switches.notices
                and switches.details and self._steered(session, switches)):
            session.deny(event.request_id)
            return
        tool_input = event.tool_input
        if event.question:
            kind, tool_name = "question", QUESTION_TOOL
            detail = {"questions": shown_questions(tool_input.get("questions"))}
            whole = questions_whole(tool_input.get("questions"))
        else:
            kind, tool_name = "permission", clean_text(event.tool_name, DETAIL_CAPS["tool_name"])
            preview, exact = input_preview(tool_input)
            shown = clean_text(escape_hidden(preview), DETAIL_CAPS["input_preview"], multiline=True)
            whole = exact and bool(shown) and shown == preview and reads_as_is(shown)
            description = (PREVIEW_WITHHELD if holds_credential(tool_input) else
                           masked_text(tool_input.get("description"), DETAIL_CAPS["description"])
                           if event.tool_name == "Bash" else "")
            detail = {"tool_name": tool_name, "description": description, "input_preview": shown}
        with self._lock:
            self._open(kind, "claude", event.job_id, {"cwd": session.cwd}, published=True, tool_name=tool_name,
                       tool_key=event.request_id, detail=detail)
            self._items[-1].job, self._items[-1].whole = event.job_id, whole
            self._commit()

    def _from_slack(self, session) -> bool:
        """Whether the owner started this hosted session in Slack and answers it there as such: only
        once the service took "slack_replies" (``slack_acknowledged``). Before, what they send there
        comes as their app's (``_maybe_slack``)."""
        return session is not None and session.origin == "slack" and self.slack_acknowledged

    def _steered(self, session, switches) -> bool:
        """Whether the switches for whoever started the hosted session are on: Slack's for one
        started there, and the assistants' too until the service took "slack_replies"."""
        if session.origin == "slack":
            return switches.slack_replies and (self.slack_acknowledged or switches.assistant_replies)
        return switches.assistant_replies

    def _maybe_slack(self, item: Item, sender: str | None) -> bool:
        """Whether a reply that comes as the owner's app's may have been sent in Slack: one to a
        session started there, from a service that hasn't taken "slack_replies"."""
        session = self.hosted.get(item.job) if item.job and self.hosted is not None else None
        return sender is None and session is not None and session.origin == "slack" and not self.slack_acknowledged

    # --- replies: channels, prompts and questions ------------------------------

    def _queued_with(self, item: Item, before: float) -> bool:
        """Whether another prompt of the item's process, recorded before
        ``before``, is open: queued dialogs. One whose hook took the watch's
        deny left the screen when its session left ``waiting``: it is queued
        only with prompts recorded before then."""
        return any(i.id != item.id and i.provider == "claude" and i.session == item.session
                   and i.kind in ("permission", "question") and self._same_process(i.session, i.pid, item.pid)
                   and i.created_at < before
                   and not (self._hook_denied(i) and item.created_at >= (self._sent[i.id].exit_at or math.inf))
                   for i in self._items)

    def _forget(self, key: tuple[str, int], at: float) -> None:
        """Drop what is known of the turns of process ``key[1]`` in session ``key[0]``,
        which it was seen to leave at ``at``."""
        for table in (self._last_message, self._prompted, self._local_prompted, self._left_waiting, self._stopped,
                      self._stop_launch, self._busy_at):
            table.pop(key, None)
        if not key[1]:
            return  # every process its hooks could not tell shares the key: one leaving says nothing of the others
        self._left[key] = max(at, self._left.pop(key, -math.inf))
        for oldest in list(self._left)[:-MAX_LAST_MESSAGES]:
            del self._left[oldest]

    def _open_stopless(self, now: float) -> list[Item]:
        """On a surface without an idle notice, open the idle item of each turn
        that ended with no ``Stop`` (Esc, an API error) and has been idle for
        ``IDLE_NOTICE_SECONDS``: its session file went ``idle`` after the
        latest prompt, and no idle item is open. A usage limit or a 400 can
        end a turn before its prompt's hook reads its clock, so an ``idle`` up
        to ``HOOK_START_SECONDS`` before the prompt counts too, unless that
        prompt was a built-in command that starts no turn (``/cost`` leaves
        the earlier turn's ``idle`` as it was). A turn's ``Stop`` within the
        wait opens the item itself, with the turn's last message."""
        opened = []
        for record in [r for rs in self._records.values() for r in rs]:
            key = (record.session_id, record.pid)
            prompted, at = self._prompted.get(key), record.status_at
            if (record.entrypoint in NO_IDLE_NOTICE and record.status == "idle" and prompted is not None
                    and at <= now - IDLE_NOTICE_SECONDS
                    and (prompted < at or (prompted - HOOK_START_SECONDS < at
                                           and self._local_prompted.get(key) != prompted))
                    and not any(i.provider == "claude" and i.kind == "idle" and i.session == record.session_id
                                and self._same_process(record.session_id, i.pid, record.pid) for i in self._items)):
                self._open("idle", "claude", record.session_id, {"cwd": record.cwd, "pid": record.pid,
                                                                 "entrypoint": record.entrypoint,
                                                                 "at": record.status_at}, published=False)
                self._items[-1].stopless = True
                opened.append(self._items[-1])
        return opened

    def _still_idle(self, item: Item) -> bool:
        """Whether the session file, if one is read and says, still says ``idle``:
        not a dialog on screen or a turn the owner did not start. A process now
        recorded under another session left this one (``/clear``)."""
        record = self._record_for(item.session, item.pid)
        if record is None:
            return not item.pid or not any(r.pid == item.pid for rs in self._records.values() for r in rs)
        return record.status in ("", "idle")

    def _waiting_again(self, item: Item) -> bool:
        """Whether the item's session, having left ``waiting`` (its answer is
        due), waits again while another prompt recorded before then is open:
        queued dialogs, and the one answered cannot be told from the one now
        shown."""
        record = self._record_for(item.session, item.pid)
        exit_at = self._due_exit.get(item.id, 0.0)
        return (record is not None and record.status == "waiting" and record.status_at > exit_at
                and self._queued_with(item, exit_at))

    def _unsure(self, item: Item) -> bool:
        """Whether the item is one of several queued prompts of its process
        recorded before its session last left ``waiting``: one of them was
        answered at the Mac, and which one shows only on its own signal."""
        left = self._left_since(item.session, item.pid)
        return item.kind in ("permission", "question") and left > item.created_at and self._queued_with(item, left)

    def _sent_action(self, item: Item) -> str:
        sent = self._sent.get(item.id)
        return sent.action if sent is not None else ""

    def _hook_denied(self, item: Item) -> bool:
        """Whether the item's own waiting hook took the watch's deny. Claude goes
        on after it as after a Yes or a No at the Mac, so it settles at the end
        of its grace (``tick``): the call's own PostToolUse meanwhile means the
        Mac's Yes won."""
        sent = self._sent.get(item.id)
        return sent is not None and sent.hook and sent.action == "deny"

    def _won(self, items: list[Item], at: float, effect) -> list[Item]:
        """The items whose prompt the watch's reply decided: what happened
        (``effect``: allow, deny or the answer's positions), seen at ``at``, is
        what the watch sent, after it was sent, and the dialog closed within
        ``CONFIRM_SECONDS`` of it when the session file shows when it closed."""
        won = []
        for item in items:
            sent = self._sent.get(item.id)
            if sent is None or sent.shared or at < sent.at:
                continue
            if sent.exit_at is not None and not sent.at <= sent.exit_at <= sent.at + CONFIRM_SECONDS:
                continue
            if (sent.answers if sent.action == "answer" else sent.action) == effect:
                won.append(item)
        return won

    def _agent_moved_on(self, prompts: list[Item], agent: str, at: float, key: str) -> bool:
        """A subagent's next call shows its earlier prompt is gone: one the watch
        denied through its channel closes now (a subagent's prompt has no Stop
        of its own)."""
        if not agent:
            return False
        gone = [i for i in prompts if i.agent == agent and i.tool_key != key and self._sent_action(i) == "deny"
                and not self._hook_denied(i) and i.created_at < at]
        return self._close(gone, "answered_on_mac", won=self._won(gone, at, "deny"))

    def _pair(self, session: str) -> bool:
        """Attach each channel request of ``session`` to the one recorded call it
        previews. Only an exact, unambiguous pairing counts: the same tool, the
        same input (the preview's digest), within PAIR_SECONDS, one request and
        one call. Calls that share a preview with another open call or request
        can never be told apart and stay notices; so does every other call."""
        now = self.clock()
        self._requests = [r for r in self._requests if now - r.at <= REQUEST_SECONDS]
        open_calls = [i for i in self._items if i.session == session and i.kind == "permission"
                      and i.preview_key and i.id not in self._due]
        changed = False
        for key in {(i.tool_name, i.preview_key) for i in open_calls}:
            calls = [i for i in open_calls if (i.tool_name, i.preview_key) == key]
            requests = [r for r in self._requests if r.session == session and (r.tool_name, r.preview_key) == key]
            attached = [i for i in calls if i.id in self._attached]
            if len(calls) > 1 or len(requests) + len(attached) > 1:
                for item in calls:
                    self._tainted.add(item.id)
                    if item.id not in self._sent and self._attached.pop(item.id, None) is not None:
                        changed = True
                continue
            item = calls[0]
            if attached or not requests or item.id in self._tainted:
                continue
            request = requests[0]
            if abs(item.created_at - request.at) > PAIR_SECONDS or (item.pid and item.pid != request.claude_pid):
                continue
            self._requests.remove(request)
            self._attached[item.id] = request
            if not _withheld(item):
                # Shown as Claude Code relays it, so Allow names exactly what was shown.
                item.detail = {k: v for k, v in (("tool_name", request.tool_name),
                                                 ("description", request.description),
                                                 ("input_preview", request.preview)) if v}
            changed = True
        return changed

    def session_home(self, claude_pid: int) -> str | None:
        """The managed config home whose session file lists ``claude_pid``, or None."""
        for home in self.homes():
            record = read_session(str(home), claude_pid)
            if record is not None:
                return str(home)
        return None

    def register_channel(self, channel, claude, link) -> bool:
        """Register ``link`` as the OpenSwap channel of Claude Code process
        ``claude`` (both ``peers.Process``). The caller checked that ``channel`` is
        that process's direct child, started as OpenSwap's channel, and that
        Claude Code was started with the channel named.

        The first channel of a Claude Code process holds it. Another candidate
        while the holder runs (another MCP server, a command the session ran,
        whatever its command line says) cannot be told from the real one: the
        session then gets no replies for that process's life, and status says
        why. A new channel takes over only once the holder's process is gone
        (``/mcp`` → Reconnect starts a new one, which Claude Code 2.1.311 still
        relays to and obeys: measured). Only while that process runs from a
        managed config home."""
        from openswap.worker import peers

        if not self._ensure_ready():
            return False
        home = self.session_home(claude.pid)
        if home is None:
            return False
        with self._lock:
            full = len(self._channels) >= MAX_CHANNELS and claude.pid not in self._channels
            idle = [c for c in self._channels.values() if c.link is None] if full else []
            held = self._channels.get(claude.pid)
        if idle:
            self._evict(idle)
        holder_gone, checked = False, None
        if held is not None and held.claude_started == claude.started and (held.pid, held.started) != (
                channel.pid, channel.started):
            checked = (held.pid, held.started)
            proc = peers.process(held.pid)  # outside the lock: ``ps`` can stall
            holder_gone = (proc is None and not self._alive(held.pid)) or (
                proc is not None and proc.started != held.started)
        with self._lock:
            held = self._channels.get(claude.pid)
            if held is not None and held.claude_started == claude.started:
                if held.contested:
                    return False
                if (held.pid, held.started) != (channel.pid, channel.started):
                    # Gone only as checked: another candidate may have taken it since.
                    if not holder_gone or (held.pid, held.started) != checked:
                        held.contested = True
                        logger.warning("Session replies off for Claude Code process %d: another process tried to "
                                       "register as its OpenSwap channel", claude.pid)
                        self._commit()
                        self._note_contested()
                        if held.link is not None:
                            held.link.close()
                        return False
                    held.pid, held.started = channel.pid, channel.started  # the holder is gone: reconnected
            elif len(self._channels) >= MAX_CHANNELS and held is None:
                logger.warning("Session replies: %d channels are registered; refusing another", MAX_CHANNELS)
                return False
            else:
                held = self._channels[claude.pid] = Channel(claude.pid, claude.started, channel.pid, channel.started,
                                                            home)
                self._note_contested()  # a blocked registration of an ended process may be gone now
            old, held.link = held.link, link
            self._commit()
        if old is not None and old is not link:
            old.close()
        return True

    def _note_contested(self) -> None:
        count = sum(1 for c in self._channels.values() if c.contested)
        self.note_problem("contested", None if not count else (
            f"Replies are off for {count} Claude Code session{'s' if count > 1 else ''}: another process tried to "
            "act as OpenSwap's channel there. Start the session again with openswap claude to answer it."))

    def _evict(self, idle: list[Channel]) -> None:
        """Drop registrations whose Claude Code process is gone, even where its PID
        now names another process (after a restart of the Mac)."""
        from openswap.worker import peers

        from openswap.process_detection import is_pid_alive

        gone = []
        for held in idle:
            proc = peers.process(held.claude_pid)
            # Unreadable is not gone: a live process keeps its registration.
            if (proc is None and not is_pid_alive(held.claude_pid)) or (
                    proc is not None and proc.started != held.claude_started):
                gone.append(held.claude_pid)
        with self._lock:
            for held in [h for h in idle if h.claude_pid in gone]:
                if self._channels.get(held.claude_pid) is held and held.link is None:
                    del self._channels[held.claude_pid]
            if gone:
                self._note_contested()
                self._commit()

    def unregister_channel(self, claude_pid: int, link) -> None:
        """The channel's connection ended; its registration stays for the process's life."""
        with self._lock:
            held = self._channels.get(claude_pid)
            if held is not None and held.link is link:
                held.link = None
                self.changed.set()

    def channel_request(self, claude_pid: int, link, data: object) -> None:
        """A permission prompt relayed by a registered channel."""
        if (not self._ensure_ready() or not isinstance(data, dict)
                or not set(data) <= {"request_id", "tool_name", "description", "input_preview"}):
            return
        request_id, tool_name = data.get("request_id"), data.get("tool_name")
        description, preview = data.get("description", ""), data.get("input_preview", "")
        try:
            attention_id(request_id)
        except ProtocolError:
            return
        if (not isinstance(tool_name, str) or clean_text(tool_name, DETAIL_CAPS["tool_name"]) != tool_name
                or not isinstance(description, str) or not isinstance(preview, str)
                or len(preview) > DETAIL_CAPS["input_preview"]):
            return
        with self._lock:
            held = self._channels.get(claude_pid)
            relayed = held is not None and held.link is link and not held.contested
            home, channel = (held.home, (held.pid, held.started)) if relayed else (None, ())
        record = read_session(home, claude_pid) if home is not None else None
        if record is None:
            return
        at = self.clock()
        with self._lock:
            self._requests.append(ChannelRequest(
                record.session_id, claude_pid, request_id, tool_name,
                clean_text(description, DETAIL_CAPS["description"], multiline=True),
                clean_text(preview, DETAIL_CAPS["input_preview"], multiline=True), preview_key(preview), at,
                channel))
            del self._requests[:-MAX_REQUESTS]
            if self._pair(record.session_id):
                self._commit()

    def _live_channel(self, item: Item) -> Channel | None:
        """The connected, uncontested channel of the process the item belongs to."""
        held = self._channels.get(item.pid) if item.pid else None
        if held is None or held.link is None or held.contested:
            return None
        record = self._record_for(item.session, item.pid)
        return held if record is not None else None

    def _alone(self, item: Item) -> bool:
        """Whether nothing but the item's own Claude Code process has been seen
        for its session since the item opened (a hook of another process, of an
        unknown one, another session file): only then can a reply be sure to
        reach the session the owner saw."""
        if not item.pid:
            return False
        return all(pid == item.pid for pid, at in self._seen.get(item.session, {}).items()
                   if at >= item.created_at)

    def waiter(self, kind: str, claude, session: str, tool_key: str, agent: str = "", *,
               tool_name: str = QUESTION_TOOL, shown: object = None, whole: bool = False) -> Waiter | None:
        """A waiter for the synchronous ``kind`` hook (``question`` or
        ``permission``) of ``session`` running under Claude Code process
        ``claude`` (a ``peers.Process``), or None (the hook then leaves the dialog
        to the Mac): replies off, that process's session file not found or naming
        another session, ``MAX_WAITERS`` waiting already (or
        ``MAX_WAITERS_PER_PROCESS`` for that process), or:

        - OpenSwap's channel is registered for that process: the channel answers
          its permission prompts, and a question waits only while the channel is
          connected and uncontested;
        - no channel: a surface outside ``HOOK_REPLY_SURFACES``.

        ``shown`` is the hook's own prompt as the phone and watch would show it
        (a call's preview, a question's questions), and ``whole`` the hook's
        word that it is that prompt exactly or whole, taken only while the
        worker's own cleaning changes nothing in it and it reads as it is
        (``reads_as_is``, ``questions_whole``). Unreadable settings are
        not "off": such a hook waits, and replies are refused until they read
        again. A registration for an earlier Claude Code process with the same
        PID (its start time differs from the hook's own) is gone with it.

        Any command the session runs can connect as such a hook too. It gains
        nothing: a reply reaches a waiter only while exactly one waits for that
        prompt, and a prompt waited for with two previews or two sets of
        questions takes no reply at all, so an extra one only keeps the prompt
        from taking a reply. Allow and an answer reach only the hook whose own
        preview or questions the watch showed, and a hook that is not the
        prompt's own approves nothing. Such commands can also take all
        ``MAX_WAITERS_PER_PROCESS`` places, and that process's prompts then take
        no reply until they leave."""
        from openswap.worker.protocol import DETAIL_CAPS as caps

        switches = self.switches()
        if (not self._ensure_ready() or (switches.readable and not self._replies_on(switches))
                or kind not in SHOWN_DETAIL
                or not all(isinstance(v, str) for v in (session, tool_key, agent, tool_name))
                or not tool_key or (tool_name == QUESTION_TOOL) != (kind == "question")
                or not tool_name or clean_text(tool_name, caps["tool_name"]) != tool_name
                or not isinstance(shown, (type(None), list if kind == "question" else str))
                or (kind == "permission" and shown is not None and len(shown) > caps["input_preview"])):
            return None
        if kind == "question":
            cleaned = clean_questions(shown)
        else:
            cleaned = clean_text(escape_hidden(shown or ""), caps["input_preview"], multiline=True)
        held = self._registered(claude)
        if held is not None and (kind != "question" or held.link is None or held.contested):
            return None
        home = held.home if held is not None else self.session_home(claude.pid)
        if not self._serves(home, claude, session, channel=held is not None):
            return None
        with self._lock:
            if (len(self._waiters) >= MAX_WAITERS
                    or sum(w.claude_pid == claude.pid for w in self._waiters) >= MAX_WAITERS_PER_PROCESS):
                return None
            whole = whole is True and bool(cleaned) and cleaned == shown and (
                questions_whole(cleaned) if kind == "question" else reads_as_is(cleaned))
            waiter = Waiter(kind, session, tool_key, agent, claude.pid, self.clock(), home, tool_name, cleaned, whole)
            self._waiters.append(waiter)
            for item in [i for i in self._items if self._waits_for(waiter, i)]:
                waiter.item_id = item.id
                self._take_shown(item)
            self.changed.set()
        return waiter

    def _registered(self, claude) -> Channel | None:
        """The channel registered for Claude Code process ``claude``. One for an
        earlier process with the same PID (its start time differs) is gone with it."""
        with self._lock:
            held = self._channels.get(claude.pid)
            if held is None or held.claude_started == claude.started:
                return held
            del self._channels[claude.pid]
            self._note_contested()
            self._commit()
        if held.link is not None:
            held.link.close()
        return None

    def _serves(self, home: str | None, claude, session: str, *, channel: bool) -> SessionRecord | None:
        """The session file, read now, that serves a hook of ``session`` under
        Claude Code process ``claude``; or None. It is that process's file in
        ``home``, names the session and, without a channel, runs on a surface in
        ``HOOK_REPLY_SURFACES`` and is that very process."""
        record = read_session(home, claude.pid) if home is not None else None
        if record is None or record.session_id != session:
            return None
        served = channel or (record.entrypoint in HOOK_REPLY_SURFACES and (
            not record.proc_start or record.proc_start == " ".join(claude.started.split())))
        return record if served else None

    def wake_waiter(self, claude, session: str, launched: float | None, launch_pid: int) -> Waiter | None:
        """A waiter for the wake hook of ``session`` under Claude Code process
        ``claude`` (a ``peers.Process``), run at a turn's ``Stop``, whose process
        Claude Code started (``launch_pid``) began at ``launched`` (None: not
        known). A hook a stopping worker let go (``_wake_saved``) connecting again
        from that same process keeps the time it first registered, so it pairs as
        it did before the restart. Or None
        (the hook then exits at once): replies off, a channel registered for
        that process (it takes messages), the session not served there as for
        the other hooks (``waiter``), a hook that can pair with no ``Stop`` from
        the latest on (``_paired``), or past the cap.

        Any command the session runs can connect as such a hook, so only the
        one hook paired with the process's latest ``Stop`` takes a message
        (``_waker``), and the others never hold its place: a newcomer past
        ``MAX_UNPAIRED_WAKERS`` lets the oldest one go."""
        switches = self.switches()
        if (not self._ensure_ready() or (switches.readable and not self._replies_on(switches))
                or not isinstance(session, str) or self._registered(claude) is not None):
            return None
        home = self.session_home(claude.pid)
        served = self._serves(home, claude, session, channel=False)
        if served is None:
            return None
        with self._lock:
            key = (session, claude.pid)
            if launched is None or (key in self._stopped and not self._started_for_stop(key, launched)):
                return None
            paired = self._paired(session, claude.pid)
            others = [w for w in self._wakers if not w.done.is_set() and w.claude_pid == claude.pid and w is not paired]
            self._release(others[:max(0, len(others) - MAX_UNPAIRED_WAKERS + 1)])
            if sum(not w.done.is_set() for w in self._wakers) >= MAX_WAKERS:
                return None
            saved = self._wake_saved.pop((session, claude.pid, launch_pid, launched), None)
            at, status_at = saved or (self.clock(), 0.0)
            waker = Waiter("wake", session, "", "", claude.pid, at, home, "", launched=launched,
                           launch_pid=launch_pid, status_at=status_at, restored=saved is not None)
            self._follow_status(waker, served)
            self._wakers.append(waker)
            self._keep()  # a worker that crashes still lets it back in
            self.changed.set()
        return waker

    def _wakers_of(self, session: str, pid: int) -> list[Waiter]:
        """The wake hooks still waiting for ``session`` in Claude Code process ``pid``."""
        return [w for w in self._wakers if not w.done.is_set() and w.session == session and w.claude_pid == pid]

    def _paired(self, session: str, pid: int) -> Waiter | None:
        """The wake hook paired with the latest ``Stop`` of ``session`` in Claude
        Code process ``pid``, whichever came first: that ``Stop`` is dated after
        the latest prompt, and exactly one waiting hook registered within
        PAIR_SECONDS of it, from a process Claude Code started for it
        (``_started_for_stop``), and not one a restart let back in that has yet
        to pair again (``_follow_status``). With two such hooks, neither: which one
        ran with the ``Stop`` is not known."""
        key = (session, pid)
        at = self._stopped.get(key)
        if at is None or at <= self._prompted.get(key, 0.0):
            return None
        hooks = [w for w in self._wakers_of(session, pid)
                 if abs(w.at - at) <= PAIR_SECONDS and self._started_for_stop(key, w.launched) and not w.restored]
        return hooks[0] if len(hooks) == 1 else None

    def _follow_status(self, waker: Waiter, record: SessionRecord | None) -> bool:
        """Bring a waiting wake hook up to ``record``, a read of its session
        file; whether its status time changed. One a restart let back in pairs
        again (``_paired``) when this worker's first read of that file
        (``_first_status``) showed the status time the worker before saw: every
        change after that read, this worker heard. A different one is a change
        no worker heard, perhaps a turn whose notices found none listening, so
        the saved ``Stop`` may not be the latest and the hook pairs with
        nothing. A file with no status time shows neither. Any other hook takes
        a later status time from ``record`` (status times only move on, and
        reads can land out of order): the one a restart lets it back in with
        (``_wakers_saved``)."""
        first = self._first_status.get((waker.session, waker.claude_pid), 0.0)
        if first > 0 and first == waker.status_at:
            waker.restored = False
        if waker.restored or record is None or record.status_at <= waker.status_at:
            return False
        waker.status_at = record.status_at
        return True

    def _started_for_stop(self, key: tuple[str, int], launched: float) -> bool:
        """Whether a wake hook whose process under Claude Code began at
        ``launched`` may have been started for the latest ``Stop`` of ``key``:
        it began no earlier than the second before that ``Stop``'s own hook
        did (both read from ``ps``, in whole seconds), or, when that is not
        known, no earlier than ``LAUNCH_SECONDS`` before the ``Stop``'s time."""
        stop_launch = self._stop_launch.get(key)
        # A Stop hook started long before the Stop it reports is not the turn's own (a session's
        # command sending one): its launch vouches for nothing.
        if stop_launch is not None and self._stopped[key] - stop_launch <= HOOK_START_SECONDS:
            return stop_launch - launched <= 1
        return launched >= self._stopped[key] - LAUNCH_SECONDS

    def _turned_since(self, item: Item) -> bool:
        """Whether a turn began in the item's process after its latest ``Stop``:
        a prompt dated after it, or a ``busy`` status set after it. A
        ``waiting`` one is not (a background subagent's dialog), and the first
        ``idle`` after it belongs to the turn it ended, however late."""
        key = (item.session, item.pid)
        at = self._stopped.get(key)
        return at is not None and max(self._prompted.get(key, 0.0), self._busy_at.get(key, 0.0)) > at

    @staticmethod
    def _release(wakers: list[Waiter]) -> None:
        for waker in wakers:
            waker.done.set()

    def _waker(self, item: Item) -> Waiter | None:
        """The wake hook that can take a message to the idle item now: the one
        paired with its process's latest ``Stop`` (``_paired``), still within its
        offer, with no turn begun since (``_turned_since``)."""
        waker = self._paired(item.session, item.pid)
        if waker is None or self.clock() - waker.at >= WAKE_OFFER_SECONDS or self._turned_since(item):
            return None
        return waker

    def _hook_message(self, item: Item) -> bool:
        """Whether a wake hook was given a message to the item."""
        sent = self._sent.get(item.id)
        return sent is not None and sent.hook and sent.action == "message"

    def waiter_over(self, waiter: Waiter) -> bool:
        """Whether a waiting hook should stop: its reply came (or replies were
        turned off), its prompt closed, or was answered at the Mac while no other
        prompt of its process waited beside it (queued dialogs: which of them was
        answered shows only on its own signal), its Claude Code process ended,
        or the wait passed HOOK_WAIT_SECONDS. A hook whose prompt is not
        recorded yet waits for it until its session is idle past PAIR_SECONDS
        (that prompt was answered before its notice came)."""
        with self._lock:
            if waiter.done.is_set():
                return True
            if waiter.kind == "wake":
                return self._wake_over(waiter)
            if self.clock() - waiter.at >= HOOK_WAIT_SECONDS or not self._alive(waiter.claude_pid):
                return True
            item = self._waited(waiter)
            if item is None:
                if waiter.item_id:
                    return True
                record = self._record_for(waiter.session, waiter.claude_pid)
                return (self.clock() - waiter.at > PAIR_SECONDS and record is not None and record.status == "idle"
                        and record.status_at > waiter.at)
            waiter.item_id = item.id
            return item.id in self._due and not self._queued_with(item, self._due_exit.get(item.id, 0.0))

    def _wake_over(self, waker: Waiter) -> bool:
        """Whether a wake hook should stop (beyond a release): its hour passed,
        its Claude Code process ended, or that process's session file names
        another session (``/clear``) or is gone from a whole read made since it
        registered. Never because no idle item is recorded for it yet: a
        terminal's comes a minute after its ``Stop``."""
        records = [r for rs in self._records.values() for r in rs if r.pid == waker.claude_pid]
        return (self.clock() - waker.at >= WAKE_SECONDS or not self._alive(waker.claude_pid)
                or any(r.session_id != waker.session for r in records)
                or (not records and self._read_at > waker.at))

    def _waited(self, waiter: Waiter) -> Item | None:
        return next((i for i in self._items if self._waits_for(waiter, i)), None)

    def _waiters_for(self, item: Item) -> list[Waiter]:
        """The hooks still waiting for a reply to this very prompt."""
        return [w for w in self._waiters if not w.done.is_set() and self._waits_for(w, item)]

    @staticmethod
    def _waits_for(waiter: Waiter, item: Item) -> bool:
        """Whether ``waiter`` is the synchronous hook of this very occurrence: the
        same kind, process, session, agent, tool and input (a question's: its
        questions), run with the item's own ``PermissionRequest`` (the
        synchronous and the async hook start together)."""
        return (item.kind == waiter.kind and item.session == waiter.session and item.tool_key == waiter.tool_key
                and item.tool_name == waiter.tool_name and item.agent == waiter.agent
                and item.pid == waiter.claude_pid and abs(item.created_at - waiter.at) <= PAIR_SECONDS)

    def _hook_replies(self, item: Item) -> bool:
        """Whether replies to the item go to its own waiting hooks: no OpenSwap
        channel is registered for its running Claude Code process. Only a
        surface in ``HOOK_REPLY_SURFACES`` gets such hooks (``waiter``)."""
        return item.pid not in self._channels and self._record_for(item.session, item.pid) is not None

    def _take_shown(self, item: Item) -> None:
        """Show a hook-answered prompt what its own waiting hook sent of it (a
        permission's call, R1a; a question's questions), so a reply names
        exactly what receives it. What is shown first stays: a hook that sent
        something else, or a notice whose questions differ from the hook's,
        cannot be told from the real one, so the prompt then takes no reply for
        good."""
        detail = SHOWN_DETAIL.get(item.kind)
        if detail is None or (item.kind == "permission" and item.pid in self._channels) or _withheld(item):
            return
        sent = []
        for waiter in self._waiters_for(item):
            if waiter.shown not in sent:
                sent.append(waiter.shown)
        shown = item.detail.get(detail)
        if len(sent) > 1 or (shown and any(s != shown for s in sent)):
            self._tainted.add(item.id)
        elif sent and sent[0] and not shown:
            item.detail[detail] = sent[0]

    def _shows(self, item: Item, waiter: Waiter) -> bool:
        """Whether the item shows exactly what ``waiter`` sent of its prompt, and
        the hook says that is its call exactly or its questions whole: only then
        can Allow or an answer reach it."""
        return (item.id not in self._tainted and waiter.whole and bool(waiter.shown)
                and item.detail.get(SHOWN_DETAIL[item.kind]) == waiter.shown)

    def end_waiter(self, waiter: Waiter, *, handed: bool = False, detached: bool = False) -> None:
        """A waiting hook's connection ended. A reply set for it that never
        reached the hook settles as not delivered, and its item takes a reply again.
        ``detached``: a stopping worker let a wake hook go unanswered, to connect
        to the next worker and keep its place there (``wake_waiter``), with the
        status time its session file shows now (``_follow_status``). A change
        since this worker's last read is one with no turn, or a turn this worker
        heard or the next one sees running (``_turned_since``): only a whole turn
        in the half second between this worker's socket closing and this read
        goes unseen."""
        fresh = read_session(waiter.home, waiter.claude_pid) if detached and waiter.kind == "wake" else None
        with self._lock:
            for waiters in (self._waiters, self._wakers):
                if waiter in waiters:
                    waiters.remove(waiter)
                    self.changed.set()
            if detached and waiter.kind == "wake":
                self._follow_status(waiter, fresh)
                identity = (waiter.session, waiter.claude_pid, waiter.launch_pid, waiter.launched)
                self._wake_saved[identity] = (waiter.at, waiter.status_at)
                self._keep()
            if waiter.reply_id and not handed:
                self._not_handed_over(waiter.reply_id)

    def _not_handed_over(self, reply_id: str) -> None:
        """A reply known not to have reached its session (under the lock)."""
        item_id = self._inflight.pop(reply_id, None)
        if item_id is None:
            return
        sent = self._sent.get(item_id)
        if sent is not None and sent.reply_id == reply_id:
            if sent.hook and sent.action == "deny":
                self._due.pop(item_id, None)
                self._due_exit.pop(item_id, None)
            del self._sent[item_id]
        still_open = any(i.id == item_id for i in self._items)
        self._record(reply_id, "refused" if still_open else "item_closed")
        self._commit()

    # --- replies: the gate ------------------------------------------------------

    def _replies_on(self, switches) -> bool:
        """Whether any reply can come now: notices on, and the owner's switch, or
        the assistants' once the service took "attention_origin" (``origin_acknowledged``)."""
        return switches.notices and (switches.replies or (switches.assistant_replies and self.origin_acknowledged))

    def _hosted_replies_on(self, item: Item, switches) -> bool:
        """``_replies_on`` for a hosted session's item, which Slack's replies reach too when it
        was started there."""
        return self._replies_on(switches) or (
            switches.notices and switches.slack_replies and self.hosted is not None
            and self._from_slack(self.hosted.get(item.job)))

    def _actions(self, item: Item, switches) -> list[str]:
        """The replies an item takes now, and only while nothing but its own
        Claude Code process has been seen for its session since it opened. A
        session with a live channel: a permission prompt paired with the
        channel's own request, a question shown whole whose one question hook
        waits for it, an idle session. A session without one, on a surface in
        ``HOOK_REPLY_SURFACES`` (plan 028), through its own reply hooks: a
        permission prompt whose one permission hook waits for it, a question
        shown whole whose one question hook waits for it, an idle session whose
        file says ``idle`` while its one wake hook can take a message
        (``_waker``). Allow only while details are on and show the very call it
        would allow, never for a withheld call (``_withheld``). A hosted
        session's: a message to its idle item; deny on its prompts, and allow
        or an answer too while details are on and show the whole prompt."""
        if item.job:
            if not self._hosted_replies_on(item, switches) or not item.published or item.id in self._sent:
                return []
            if item.kind == "idle":
                return ["message"]
            if switches.details and item.whole:
                return ["answer" if item.kind == "question" else "allow", "deny"]
            return ["deny"]
        if item.provider == "codex":
            if (self.codex is None or not self._replies_on(switches) or not item.published
                    or item.id in self._sent or item.id in self._unknown):
                return []
            return [a for a in self.codex.actions(item) if switches.details or
                    a == "deny" or (a == "message" and item.kind == "finished")]
        if (not self._replies_on(switches) or item.provider != "claude" or not item.published
                or item.id in self._unknown or not self._alone(item) or self._unsure(item)):
            return []
        channel = self._live_channel(item)
        if channel is None and not self._hook_replies(item):
            return []
        if item.kind == "permission":
            if channel is None:
                waiters = self._waiters_for(item)
                if len(waiters) != 1 or item.id in self._tainted:
                    return []
                return (["allow", "deny"] if switches.details and self._shows(item, waiters[0])
                        and not _withheld(item) else ["deny"])
            request = self._attached.get(item.id)
            # Only the channel that relayed the request can answer it.
            if request is None or item.id in self._tainted or request.channel != (channel.pid, channel.started):
                return []
            return ["allow", "deny"] if switches.details and not _withheld(item) else ["deny"]
        if item.kind == "question":
            waiters = self._waiters_for(item)
            return ["answer"] if switches.details and len(waiters) == 1 and self._shows(item, waiters[0]) else []
        if item.kind != "idle":
            return []
        if channel is not None:
            # A channel too old to name an assistant takes only the owner's messages.
            return ["message"] if switches.replies or channel.link.names_sender else []
        record = self._record_for(item.session, item.pid)
        return ["message"] if (record.status == "idle" and item.id not in self._sent
                               and self._waker(item) is not None) else []

    def queue_replies(self, replies: object, source: object = None, *, origin: bool = False,
                      slack: bool = False) -> None:
        """From the heartbeat thread: keep the replies for the attention thread,
        with the registration (``source``) that received them and whether it
        had "attention_origin" acknowledged (``origin``: each reply names its source)
        and "slack_replies" (``slack``: which may be the owner's Slack)."""
        if not isinstance(replies, list) or not replies:
            return
        with self._ack_lock:
            self._incoming.extend((source, raw, origin, slack) for raw in replies[:MAX_INCOMING])
            del self._incoming[:-MAX_INCOMING]
        self.changed.set()

    def _record(self, reply_id: str, outcome: str, until: float | None = None, *, queue: bool = True) -> None:
        """A reply's outcome, kept for answering it again and (unless ``queue`` is
        False) queued for the service."""
        entry = self._handled.get(reply_id)
        self._handled[reply_id] = [outcome, until if until is not None else entry[1] if entry else self.clock()]
        if queue:
            with self._ack_lock:
                self._acks[reply_id] = outcome
        for oldest in list(self._handled)[:-MAX_HANDLED]:
            del self._handled[oldest]

    def apply_replies(self, now: float | None = None, source: object = None) -> None:
        """Apply the queued replies ``source`` received, each at most once; ``now``
        is its service's clock (replies expire by it). Replies another
        registration received stay queued, for that registration only, until
        newer ones push them out. Nothing is applied while the record of handled
        replies cannot be read (the service sends them again)."""
        if not self._ensure_ready() or not self._reported:
            return  # kept: what this start offered is known only once a report was accepted
        with self._ack_lock:
            incoming = [entry[1:] for entry in self._incoming if entry[0] is source]
            others = [entry for entry in self._incoming if entry[0] is not source]
            self._incoming = others
        for raw, origin, slack in incoming:
            try:
                self._apply_reply(raw, self.clock() if now is None else now, origin, slack)
            except Exception:  # noqa: BLE001 - one bad reply must not stop the others
                logger.warning("Session reply could not be applied", exc_info=True)
        with self._lock:
            clock = self.clock()
            with self._ack_lock:
                owed = set(self._acks)
            stale = [r for r, (_, until) in self._handled.items()
                     if until < clock and r not in self._inflight and r not in owed]
            for reply_id in stale:
                del self._handled[reply_id]
            if stale:
                self._commit()

    def _again(self, reply_id: str) -> bool:
        """A reply already handled came back (its acknowledgement was lost): the
        same outcome again, never applied twice; nothing for one whose hand-over
        is unknown after a restart (under the lock)."""
        handled = self._handled.get(reply_id)
        if handled is None:
            return False
        if reply_id not in self._inflight:
            with self._ack_lock:
                self._acks[reply_id] = handled[0]
        return True

    def _apply_reply(self, raw: object, now: float, origin: bool = False, slack: bool = False) -> None:
        try:
            reply = attention_reply(raw, origin=origin, slack=slack)
            expires = timestamp(reply["expires_at"]).timestamp()
        except ProtocolError:
            reply_id = raw.get("id") if isinstance(raw, dict) else None
            try:
                attention_id(reply_id)
            except ProtocolError:
                return
            with self._lock:
                if not self._again(reply_id):
                    self._record(reply_id, "refused", self.clock() + HANDLED_KEEP_SECONDS)
                    self._commit()
            return
        reply_id, until = reply["id"], self.clock() + max(0.0, expires - now) + HANDLED_KEEP_SECONDS
        sender = reply_sender(reply)
        switches = self.switches()
        with self._lock:
            if self._again(reply_id):
                return
            outcome, target = self._gate(reply, now, expires, switches, sender)
        if outcome is None:
            outcome = self._deliver(reply, target, until, sender)
        if outcome is not None:
            with self._lock:
                self._record(reply_id, outcome, until)
                self._commit()

    def _gate(self, reply: dict, now: float, expires: float, switches, sender: str | None = None):
        """The outcome of a reply that cannot be delivered, or (None, item) for one
        that can, judged now (under the lock). A reply is taken only for an
        action the last report the service accepted offered for that item, and
        only while the switch for its source (``sender``) is on. One from Slack
        reaches only a session the owner started there, and one that may be from
        Slack (``_maybe_slack``) needs that switch too."""
        slack = _sent_in_slack(reply)
        if expires <= now:
            return "expired", None
        if not takes_reply(switches, sender, slack):
            return "refused", None
        item = next((i for i in self._items if i.id == reply["item_id"]), None)
        if item is None:
            # After the saved state was set aside, a reply may predate this start.
            return ("refused" if self.clock() < self._reset_until else "item_closed"), None
        if slack and not (item.job and self.hosted is not None and self._from_slack(self.hosted.get(item.job))):
            return ("item_closed" if item.job and (self.hosted is None or self.hosted.get(item.job) is None)
                    else "refused"), None
        if not slack and self._maybe_slack(item, sender) and not switches.slack_replies:
            return "refused", None
        if (sender is not None and reply["action"] == "message" and item.provider == "claude"
                and poses_as_wrapper(reply["text"])):
            return "refused", None
        if item.id in self._due:
            # Answered at the Mac (it closes after its grace), unless queued dialogs hide which.
            return ("refused" if self._waiting_again(item) else "item_closed"), None
        if reply["action"] == "message" and item.kind == "idle" and self._hook_replies(item):
            if item.id in self._sent:
                return "refused", None
            if self._turned_since(item):
                return "item_closed", None  # a turn the owner did not see began since
            if not wakes_with(reply["text"]):
                return "refused", None
        if (reply["action"] not in self._offered.get(item.id, ()) or reply["action"] not in self._actions(item, switches)
                or item.id in self._sent):
            return "refused", None
        if reply["action"] == "answer":
            questions = item.detail.get("questions", [])
            answers = reply["answers"]
            if (len(answers) != len(questions) or any(a["question"] >= len(questions)
                                                      or a["option"] >= len(questions[a["question"]]["options"])
                                                      for a in answers)):
                return "refused", None
        return None, item

    def _deliver(self, reply: dict, item: Item, until: float, sender: str | None = None) -> str | None:
        """Hand a reply to its session. The prompt must still be waiting in that
        very session (read now from its session file), nothing but the item's
        own process may have been seen for it, and the record that the reply
        was handled must be saved first; returns the outcome, or None once
        ``sent`` was recorded here. An assistant's (``sender``) message reaches
        a session only where its sender is named: never through a channel that
        started before channels could name one."""
        if item.provider == "codex":
            return self._deliver_codex(reply, item, until, sender)
        if item.job:
            return self._deliver_hosted(reply, item, until, sender)
        action = reply["action"]
        with self._lock:
            hook = self._hook_replies(item)
            if hook:
                # The prompt's own waiting hook takes it (a message: the session's wake
                # hook), through that hook's config home.
                waker = self._waker(item) if action == "message" else None
                chosen = ([waker] if waker is not None else []) if action == "message" else self._waiters_for(item)
                request, link = None, None
                home, pid = (chosen[0].home, item.pid) if len(chosen) == 1 else (None, 0)
            else:
                request = self._attached.get(item.id) if action in ("allow", "deny") else None
                # A verdict goes only to the channel of the process that relayed its request.
                held = self._channels.get(request.claude_pid) if request is not None else self._live_channel(item)
                if held is not None and (held.contested or (request is not None and (
                        request.channel != (held.pid, held.started) or request.claude_pid != item.pid))):
                    held = None
                home, pid, link = (held.home, held.claude_pid, held.link) if held is not None else (None, 0, None)
        record = read_session(home, pid) if home is not None else None
        with self._lock:
            if item not in self._items or item.id in self._due or (
                    hook and action == "message" and self._turned_since(item)):
                return "item_closed"
            if item.id in self._sent or item.id in self._unknown or not self._alone(item):
                return "refused"
            if hook and action == "message":
                waker = self._waker(item)
                waiters = [waker] if waker is not None else []
            else:
                waiters = self._waiters_for(item) if hook or action == "answer" else []
            if hook:
                # The hook that would take it changed, or would allow a call not shown.
                if (len(waiters) != 1 or waiters != chosen
                        or (action == "allow" and not self._shows(item, waiters[0]))):
                    return "refused"
            elif link is None or (action in ("allow", "deny") and request is None):
                return "refused"  # the channel went away, or the prompt's pairing did
            if record is None or record.session_id != item.session:
                return "item_closed"  # that session ended or was cleared
            if action == "message":
                if record.status != "idle":
                    return "refused"  # typed into, running a turn, or a dialog waits: never typed into
                # A turn ended since (a newer item stands for it). The slack: an item
                # opened at a turn's own Stop may be dated just before its status. A
                # wake hook's item is superseded at every later Stop instead.
                if not hook and record.status_at > item.created_at + SESSION_END_GRACE_SECONDS:
                    return "item_closed"
            elif record.status != "waiting":
                return "item_closed"  # the prompt was answered at the Mac
            elif self._unsure(item):
                return "refused"  # queued dialogs: which was answered is not known yet
            if not hook and action == "message" and sender is not None and not link.names_sender:
                return "refused"
            sent = Sent(reply["id"], action, self.clock(), shared=action != "message" and any(
                i is not item and i.session == item.session and i.kind in ("permission", "question")
                for i in self._items), hook=hook and action != "answer", sender=sender)
            message = None
            if action == "answer":
                sent.answers = sorted([a["question"], a["option"]] for a in reply["answers"])
                if len(waiters) != 1 or not self._shows(item, waiters[0]):
                    return "refused"
                result = sent.answers
            elif hook and action == "message":
                result = reply["text"] if sender is None else quoted(reply["text"])
                sent.token = woken_key(wake_note(sender), result)
            elif hook:
                result = action
            elif action == "message":
                sent.token = secrets.token_hex(8)
                message = {"message": {"content": reply["text"], "reply": sent.token} if sender is None else
                           {"content": quoted(reply["text"]), "reply": sent.token, "from": sender or UNNAMED}}
            else:
                message = {"verdict": {"request_id": request.request_id, "behavior": action}}
            # Recorded and saved before the session can act on it, so the answer's
            # own signal (PostToolUse, Stop, the channel turn) finds it, and so a
            # restart never hands it over twice. The service hears "sent" only
            # once it went out.
            self._sent[item.id] = sent
            self._inflight[reply["id"]] = item.id
            self._record(reply["id"], "sent", until, queue=False)
            try:
                self._save()
            except OSError as exc:
                log_limited("state_save", "Session reply refused: its record could not be saved (%s)", exc)
                del self._sent[item.id]
                del self._inflight[reply["id"]]
                return "refused"
            if self._hook_denied(item):
                # Settles once the confirm window and its grace from now pass (``tick``), or its grace from
                # when its dialog is seen to close if that is later: a close seen late still counts.
                self._due[item.id] = sent.at + CONFIRM_SECONDS + SESSION_END_GRACE_SECONDS
                self._due_exit[item.id] = math.inf
            self.changed.set()
            for waiter in waiters:
                waiter.result, waiter.reply_id, waiter.sender = result, reply["id"], sender
                waiter.done.set()
        if message is not None:
            if link.send(message):
                self.handed_over(reply["id"])
            else:
                with self._lock:
                    self._not_handed_over(reply["id"])
        return None

    def _deliver_codex(self, reply, item, until, sender=None):
        reply_id = reply["id"]
        if sender is not None and reply["action"] == "message" and item.entrypoint != "codex-rpc":
            # A follow-up turn; a question's typed answer is the tool's answer alone.
            reply = {**reply, "text": f"{wake_note(sender)}\n{quoted(reply['text'])}"}
        with self._lock:
            if item not in self._items or reply["action"] not in self._actions(item, self.switches()):
                return "item_closed"
            self._sent[item.id] = Sent(reply_id, reply["action"], self.clock(), sender=sender)
            self._inflight[reply_id] = item.id
            self._record(reply_id, "sent", until, queue=False)
            try:
                self._save()
            except OSError:
                self._not_handed_over(reply_id)
                return "refused"

        def completed(accepted):
            if accepted is None:
                self.handed_over(reply_id)
                return
            with self._lock:
                if accepted:
                    self._inflight.pop(reply_id, None)
                    self._record(reply_id, "applied")
                    if item in self._items:
                        self._close([item], "answered_from_watch", won=[item])
                    self._commit()
                else:
                    self._not_handed_over(reply_id)
        def can_send():
            switches = self.switches()
            with self._lock:
                return (switches.readable and takes_reply(switches, sender) and item in self._items
                        and self.clock() < until - HANDLED_KEEP_SECONDS)
        try:
            sent = self.codex.send(item, reply, completed, can_send)
        except OSError:
            # A socket write can fail after delivery. Keep the durable reservation.
            completed(None)
            return None
        except (ValueError, KeyError, IndexError):
            sent = False
        if not sent:
            completed(False)
        elif item.entrypoint == "codex-rpc":
            completed(None)  # JSON-RPC replies themselves receive no acknowledgment
        # A turn/start will acknowledge, or close() will settle its uncertain delivery.
        return None

    def _deliver_hosted(self, reply, item, until, sender=None):
        """Hand a reply to the hosted session through its input: a message after
        its sender's note (an assistant's quoted), a verdict or the answers for
        the prompt the item stands for (allow: the call as Claude Code asked it).
        One its session no longer takes (it ended or ends, a turn began, the
        prompt went) is ``item_closed``; never one that extends the session. A
        message is ``applied`` once written. A verdict or answer is ``sent``
        until Claude Code acts on it (``session_event``), and stays ``sent``
        when the session ends first."""
        session = self.hosted.get(item.job) if self.hosted is not None else None
        if session is None:
            return "item_closed"
        action = reply["action"]
        with self._lock:
            if item not in self._items:
                return "item_closed"
            self._sent[item.id] = Sent(reply["id"], action, self.clock(), sender=sender)
            self._record(reply["id"], "sent", until, queue=False)
        if action == "message":
            applied = session.message(f"{SLACK_NOTE if _sent_in_slack(reply) else wake_note(sender)}\n"
                                      + (reply["text"] if sender is None else quoted(reply["text"])))
        elif action == "answer":
            applied = session.answer(item.tool_key, sorted([a["question"], a["option"]] for a in reply["answers"]))
        elif action == "allow":
            applied = session.allow(item.tool_key)
        else:
            applied = session.deny(item.tool_key)
        with self._lock:
            if not applied:
                if self._sent.get(item.id) is not None and self._sent[item.id].reply_id == reply["id"]:
                    del self._sent[item.id]
                return "item_closed"
            if action == "message":
                self._record(reply["id"], "applied")
                if item in self._items:
                    self._close([item], "answered_from_watch", won=[item])
            elif self._handled.get(reply["id"], [""])[0] == "sent":
                # Claude Code has not settled it yet: the service learns it was handed over, so that
                # stands if the session ends first.
                self._record(reply["id"], "sent")
            self._commit()
        return None

    def handed_over(self, reply_id: str) -> None:
        """A reply reached its session (the channel or a waiting hook took it)."""
        with self._lock:
            self._inflight.pop(reply_id, None)
            if self._handled.get(reply_id, [""])[0] == "sent":
                with self._ack_lock:
                    if reply_id not in self._acks:  # not applied meanwhile
                        self._acks[reply_id] = "sent"
                self._commit()

    def take_acks(self) -> list[dict]:
        """Up to MAX_ATTENTION_ACKS outcomes for the next heartbeat (its own small
        lock, never the store's). After the service refused a batch, its entries
        go one at a time, after ``ACK_RETRY_SECONDS``, and the others go on."""
        with self._ack_lock:
            suspects = [r for r in self._suspects if r in self._acks]
            self._suspects = suspects
            if suspects and time.monotonic() >= self._ack_retry_at:
                return [{"id": suspects[0], "outcome": self._acks[suspects[0]]}]
            return [{"id": rid, "outcome": outcome} for rid, outcome in self._acks.items()
                    if rid not in suspects][:MAX_ATTENTION_ACKS]

    def acks_sent(self, acks: list[dict]) -> None:
        """The service accepted a heartbeat carrying ``acks``."""
        with self._ack_lock:
            for ack in acks:
                if self._acks.get(ack["id"]) == ack["outcome"]:
                    del self._acks[ack["id"]]
        if acks:
            # Saved with the store's next change: outcomes taken just before a
            # restart may go again, which the service ignores.
            self.changed.set()

    def acks_refused(self, acks: list[dict]) -> None:
        """The service refused a heartbeat for carrying ``acks``. One tried alone
        is given up (logged); a batch is tried again an entry at a time."""
        with self._ack_lock:
            if len(acks) == 1 and acks[0]["id"] in self._suspects:
                logger.warning("Session reply outcome %s refused by the control service; given up", acks[0]["id"])
                self._suspects.remove(acks[0]["id"])
                if self._acks.get(acks[0]["id"]) == acks[0]["outcome"]:
                    del self._acks[acks[0]["id"]]
            else:
                self._suspects.extend(a["id"] for a in acks if a["id"] not in self._suspects)
            self._ack_retry_at = time.monotonic() + ACK_RETRY_SECONDS

    # --- the report ----------------------------------------------------------

    def folder_id(self, cwd: str) -> str:
        return hmac.new(self._secret, b"folder\0" + cwd.encode("utf-8", "surrogatepass"),
                        hashlib.sha256).hexdigest()[:32]

    def session_id(self, item: Item) -> str:
        """An opaque per-Mac ID for the item's session (Claude session ID or Codex thread ID)."""
        raw = f"session\0{item.provider}\0{item.session}".encode("utf-8", "surrogatepass")
        return hmac.new(self._secret, raw, hashlib.sha256).hexdigest()[:32]

    def _session_label(self, item: Item, details: bool) -> str:
        """The conversation's name while details are on; without one, the surface
        and a short tag from the opaque ``session_id``, never from the session's
        own ID."""
        if details and item.title:
            return item.title
        surface = "Codex" if item.provider == "codex" else SURFACES.get(item.entrypoint, "Claude Code")
        return clean_text(f"{surface} · {self.session_id(item)[:4]}", MAX_SESSION_LABEL)

    def requested_message_block(self, item_ref: str, ref: str, block: int) -> dict:
        from openswap.worker.session_message import read_block

        def available():
            switches = self.switches()
            with self._lock:
                return switches.readable and switches.notices and switches.details and any(
                    item.id == item_ref and item.published and item.kind in ("idle", "finished")
                    and item.detail.get("message_ref") == ref for item in self._items)

        if not available():
            return {}
        part = read_block(self.backup_root, ref, block)
        return part if available() else {}

    def report(self, *, notices: bool, details: bool, folder_label, replies: bool = False,
               assistant_replies: bool | None = None, slack_replies: bool | None = None,
               budget: int = REPORT_BUDGET, plain: frozenset = frozenset(),
               bare: frozenset = frozenset(), closes_only: bool = False,
               job_ids=None) -> tuple[dict, list[str]]:
        """The ``attention`` body (without ``worker_epoch``) and the close IDs it carries.

        ``assistant_replies`` is None for a registration without
        "attention_origin" acknowledged: the body is then as before it (no
        assistant switch, actions only with ``replies``, and an assistant's
        answer closes as ``answered_from_watch``, the only such reason it knows).
        ``slack_replies`` is likewise None without "slack_replies" acknowledged.

        ``job_ids(job)`` is the remote ID of a hosted session's local job (None
        when it has none), and ``job_ids`` None for a registration without
        "hosted_sessions" acknowledged: the body then has no ``details_enabled``.
        A hosted session's item goes only with its remote job's ``job_id``, and
        is withheld otherwise.

        ``folder_label(cwd)`` returns an approved Remote tasks folder's label,
        or None. Pass the close IDs to ``acknowledge`` once the service accepts.
        The body fits ``budget`` bytes: the oldest items' detail goes first,
        then the oldest items. Items in ``plain`` go without detail, those in
        ``bare`` with generic labels, and with ``closes_only`` no item goes
        (each a way past a service that refuses the report). An item the
        protocol would refuse is sent without detail or with generic labels,
        or not at all, never holding back the rest or the closes.
        """
        from openswap.settings import AttentionSettings
        from openswap.worker.session_message import ready

        switches = AttentionSettings(notices=notices, details=details, replies=replies,
                                     assistant_replies=bool(assistant_replies), slack_replies=bool(slack_replies))
        with self._lock:
            jobs = {i.job for i in self._items if i.job}
        # The remote IDs come from a database: never under the lock.
        remote = {job: job_ids(job) for job in jobs} if job_ids is not None else {}
        with self._lock:
            published = sorted((i for i in self._items if i.published and (not i.job or remote.get(i.job))),
                               key=lambda i: i.created_at)
            chosen = [replace(item, detail=dict(item.detail)) for item in published[-MAX_ATTENTION_ITEMS:]]
            actions = {item.id: self._actions(item, switches) for item in chosen}
            closed = [dict(c) for c in self._closed[:MAX_ATTENTION_CLOSED]]
        if assistant_replies is None:
            for close in closed:
                if close["reason"] == "answered_by_assistant":
                    close["reason"] = "answered_from_watch"
        # Labels may touch the file system (a stalled network folder): never under the lock.
        items = []
        for item in chosen if notices and not closes_only else []:
            label = folder_label(item.cwd)
            if label is None:
                name = clean_text(folder_name(item.cwd), MAX_FOLDER_LABEL) if details else ""
                label = name or GENERIC_FOLDER_LABEL
            entry = {"id": item.id, "kind": item.kind, "provider": item.provider,
                     "session_label": self._session_label(item, details), "session_id": self.session_id(item),
                     "folder_id": self.folder_id(item.cwd),
                     "folder_label": label, "created_at": _stamp(item.created_at), "actions": actions[item.id]}
            if item.job:
                entry["job_id"] = remote[item.job]
            if details and item.detail and item.id not in plain:
                entry["detail"] = scrub(item.detail)  # saved by a build that kept lone surrogates
                ref = entry["detail"].get("message_ref")
                if ref and not ready(self.backup_root, ref):
                    entry["detail"].pop("message_ref")
            if item.id in bare:
                self._generic_labels(entry)
            entry = self._valid_entry(entry)
            if entry is not None:
                items.append(entry)
        body = {"notices_enabled": notices, "replies_enabled": notices and switches.replies, "items": items,
                "closed": closed}
        if assistant_replies is not None:
            body["assistant_replies_enabled"] = notices and switches.assistant_replies
        if slack_replies is not None:
            body["slack_replies_enabled"] = notices and switches.slack_replies
        if job_ids is not None:
            body["details_enabled"] = notices and details
        # Escaped non-ASCII text can exceed the protocol's size limit: drop the
        # oldest items' detail, then the oldest items, until the request fits.
        for entry in items:
            if len(json.dumps(body, allow_nan=False).encode()) <= budget:
                break
            self._drop_detail(entry)
        while items and len(json.dumps(body, allow_nan=False).encode()) > budget:
            items.pop(0)
        for entry in items:
            if "detail" not in entry:
                self._drop_detail(entry)  # details off: nothing shows what Allow or an answer would do
        return body, [c["id"] for c in closed]

    @staticmethod
    def _drop_detail(entry: dict) -> None:
        """Without its detail, an item takes no Allow and no answer: the owner
        would approve or answer something not shown."""
        entry.pop("detail", None)
        entry["actions"] = [a for a in entry["actions"] if a not in ("allow", "answer")]

    def _valid_entry(self, entry: dict) -> dict | None:
        """``entry`` as the protocol takes it: without its detail, or with generic
        labels, when that is what the protocol would refuse; None when even
        that is refused (logged)."""
        from openswap.worker.protocol import attention_item

        for repair in (None, self._drop_detail, self._generic_labels):
            if repair is not None:
                repair(entry)
            try:
                attention_item(entry)
                return entry
            except ProtocolError:
                continue
        log_limited("item_refused", "Session notice %s left out of the report: the protocol refuses it", entry["id"])
        return None

    @staticmethod
    def _generic_labels(entry: dict) -> None:
        entry["session_label"], entry["folder_label"] = "Session", GENERIC_FOLDER_LABEL

    def acknowledge(self, closed_ids: list[str], items: list[dict] | None = None) -> None:
        """The service accepted a report carrying these closes (never sent again)
        and these ``items``: a reply is taken only for an action they offered."""
        if items is not None:
            with self._lock:
                self._offered = {entry["id"]: list(entry["actions"]) for entry in items}
                self._reported = True
        if not closed_ids:
            return
        with self._lock:
            sent = set(closed_ids)
            self._closed = [c for c in self._closed if c["id"] not in sent]
            self._hosted_closed -= sent
            self._keep()
            if self._closed:
                self.changed.set()  # more closes wait: the next report carries them at once


def read_problems(backup_root: Path) -> list[str]:
    """What the running worker says keeps session notices or replies from working."""
    try:
        data = json.loads((Path(backup_root) / STATUS_FILE).read_text(encoding="utf-8"))
        problems = data.get("problems") if isinstance(data, dict) else None
        return [p for p in problems if isinstance(p, str)] if isinstance(problems, list) else []
    except (OSError, ValueError):
        return []


def folder_name(cwd: str) -> str:
    """The folder's own name, or in a git worktree its repository's: Claude Code
    and Codex name the worktrees they make at random."""
    folder = Path(cwd)
    for path in (folder, *folder.parents) if folder.is_absolute() else ():
        link = path / ".git"
        try:
            if link.is_dir():
                break
            with open(link, encoding="utf-8") as handle:
                target = handle.read(MAX_PATH + 16)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            break
        # "gitdir: <repository>/.git/worktrees/<name>"; a submodule's says "modules".
        git = Path(target.removeprefix("gitdir:").strip()).parent
        if git.name == "worktrees":
            git = git.parent
            return (git.parent.name if git.name == ".git" else git.name.removesuffix(".git")) or folder.name
        break
    return folder.name


def approved_folder_label(workspaces, cwd: str) -> str | None:
    """The Remote tasks label of the approved folder ``cwd`` is in, or None.

    A folder of repos is labeled by the repo directly inside it, as its
    Remote tasks entries are; anything else inside it by the folder's own label."""
    from openswap import pathid
    from openswap.settings import valid_account_label

    if not cwd:
        return None
    for workspace in workspaces:
        root = workspace.work_root if workspace.work_root is not None else workspace.output_root
        try:
            if not pathid.inside(cwd, root):
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        if workspace.repos:
            try:
                relative = pathid.canonical(cwd).relative_to(pathid.canonical(root)).parts
            except ValueError:  # inside by identity, not by spelling
                relative = ()
            name = relative[0] if relative else ""
            if name and valid_account_label(name) and (Path(root) / name / ".git").exists():
                return clean_text(name, MAX_FOLDER_LABEL) or None
        return clean_text(workspace.display_label, MAX_FOLDER_LABEL) or None
    return None
