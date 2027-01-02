"""Durable single-owner protocol service, independent of provider accounts."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from uuid import uuid4
from datetime import datetime, timezone
from contextlib import closing

from openswap.worker.models import SESSION_MODE, SafeEventKind
from openswap.worker.protocol import (
    Artifact, DEVICE_TTL_SECONDS, FEATURES, HEARTBEAT_SECONDS, LEASE_SECONDS, MAX_ARTIFACTS, MAX_CHAT_WAKES,
    MAX_ATTENTION_REPLIES, MISSED_HEARTBEATS, PREVIOUS_KEY_GRACE_SECONDS, ProtocolError, ROTATION_INTERVAL_SECONDS,
    Submission, TERMINAL, advertised_accounts, attention_acks, attention_reply, attention_report,
    capability_features, chat_wake, chat_wake_result, event_from_dict, execution_mode, fields, integer, reply_origin, reported_folders,
    reset_event_report, text,
    stamp as wire_stamp,
)

# Jobs whose cancel flag a reconnecting worker must still enforce.
ENFORCE_CANCEL = ("claimed", "starting", "running", "cancel_requested", "interrupted")
# Heartbeat lists at most this many: live jobs first, then the newest unconfirmed interruptions.
MAX_CANCEL_IDS = 100
# Attention replies expire this long after they are sent; a first acknowledgement
# is still taken this long after that.
REPLY_SECONDS = 600
REPLY_ACK_GRACE_SECONDS = 600


def stamp(seconds: float) -> str:
    return wire_stamp(datetime.fromtimestamp(seconds, timezone.utc))


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class ControlStore:
    # How long a request waits for its turn. Shorter than the client's 5 s request
    # timeout, so a request whose caller has given up is refused, not run late.
    request_wait_seconds = 2.5

    def __init__(self, path: Path, *, clock=time.time):
        self.path, self.clock = Path(path), clock
        # Requests from this process queue here instead of in SQLite's busy handler,
        # which polls with growing sleeps: under steady writes from several threads
        # one waiter can lose the lock for its whole busy timeout, and a client whose
        # socket timeout is just as long then gives up first.
        self._requests = threading.Lock()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink() or self.path.parent.is_symlink():
            raise ValueError("unsafe database path")
        if os.name != "nt":
            info = self.path.parent.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("database needs an owner-private directory")
            if self.path.exists() and (self.path.stat().st_uid != os.getuid() or self.path.stat().st_mode & 0o077):
                raise ValueError("database needs owner-private permissions")
        if not self.path.exists():
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        with closing(self.connect()) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS codes (hash TEXT PRIMARY KEY, expiry REAL NOT NULL, device TEXT);
                CREATE TABLE IF NOT EXISTS devices (
                    id TEXT PRIMARY KEY, key_hash TEXT UNIQUE NOT NULL, expiry REAL NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0, epoch INTEGER NOT NULL DEFAULT 0, seen REAL);
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, device TEXT NOT NULL, idem TEXT NOT NULL, payload TEXT NOT NULL,
                    state TEXT NOT NULL, expiry REAL NOT NULL, epoch INTEGER NOT NULL DEFAULT 0,
                    lease REAL, cursor INTEGER NOT NULL DEFAULT 0, cancel INTEGER NOT NULL DEFAULT 0,
                    confirmed INTEGER NOT NULL DEFAULT 0, interrupted_by TEXT, readmitted_at REAL,
                    UNIQUE(device,idem));
                CREATE TABLE IF NOT EXISTS events (
                    job TEXT NOT NULL, cursor INTEGER NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(job,cursor));
                CREATE TABLE IF NOT EXISTS artifacts (
                    job TEXT NOT NULL, name TEXT NOT NULL, hash TEXT NOT NULL, content BLOB NOT NULL,
                    PRIMARY KEY(job,name));
                CREATE TABLE IF NOT EXISTS advertised_accounts (
                    device TEXT NOT NULL, account_ref TEXT NOT NULL, label TEXT NOT NULL,
                    is_default INTEGER NOT NULL, position INTEGER NOT NULL,
                    PRIMARY KEY(device,account_ref));
                CREATE TABLE IF NOT EXISTS account_choice_epochs (
                    device TEXT PRIMARY KEY, epoch INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS readiness (
                    device TEXT PRIMARY KEY, folders TEXT NOT NULL, execution TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS capabilities (
                    device TEXT PRIMARY KEY, epoch INTEGER NOT NULL, features TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS reset_events (
                    device TEXT NOT NULL, id TEXT NOT NULL, event TEXT NOT NULL, PRIMARY KEY(device,id));
                CREATE TABLE IF NOT EXISTS chat_wakes (
                    id TEXT PRIMARY KEY, device TEXT NOT NULL, chat TEXT NOT NULL, session TEXT NOT NULL, outcome TEXT);
                CREATE TABLE IF NOT EXISTS attention (
                    device TEXT PRIMARY KEY, notices INTEGER NOT NULL, replies INTEGER NOT NULL,
                    items TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attention_closed (
                    device TEXT NOT NULL, id TEXT NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(device,id));
                CREATE TABLE IF NOT EXISTS attention_known (
                    device TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY(device,id));
                CREATE TABLE IF NOT EXISTS attention_replies (
                    id TEXT PRIMARY KEY, device TEXT NOT NULL, item TEXT NOT NULL, payload TEXT NOT NULL,
                    expiry REAL NOT NULL, outcome TEXT);
            ''')
            columns = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
            if "confirmed" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN confirmed INTEGER NOT NULL DEFAULT 0")
            # Hosted sessions extension: why a running job was interrupted ('unseen' or
            # 'registration'), and when a renew last re-admitted it.
            if "interrupted_by" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN interrupted_by TEXT")
            if "readmitted_at" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN readmitted_at REAL")
            if "device" not in {r[1] for r in db.execute("PRAGMA table_info(codes)")}:
                db.execute("ALTER TABLE codes ADD COLUMN device TEXT")
            # Key rotation extension: one pending key (current once first used), and the
            # key it replaced, still accepted until previous_until. promoted_at rate-limits.
            columns = {r[1] for r in db.execute("PRAGMA table_info(devices)")}
            for column, kind in (("pending_hash", "TEXT"), ("pending_expiry", "REAL"), ("previous_hash", "TEXT"),
                                 ("previous_until", "REAL"), ("promoted_at", "REAL")):
                if column not in columns:
                    db.execute(f"ALTER TABLE devices ADD COLUMN {column} {kind}")
            # Attention origin extension: the assistants' switch, Slack's (NULL: a report without it) and
            # each reply's origin (NULL: the owner's app). Hosted sessions: the details switch.
            columns = {r[1] for r in db.execute("PRAGMA table_info(attention)")}
            if "assistant_replies" not in columns:
                db.execute("ALTER TABLE attention ADD COLUMN assistant_replies INTEGER")
            if "slack_replies" not in columns:
                db.execute("ALTER TABLE attention ADD COLUMN slack_replies INTEGER")
            if "details" not in columns:
                db.execute("ALTER TABLE attention ADD COLUMN details INTEGER")
            if "origin" not in {r[1] for r in db.execute("PRAGMA table_info(attention_replies)")}:
                db.execute("ALTER TABLE attention_replies ADD COLUMN origin TEXT")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS devices_pending_hash ON devices(pending_hash)")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS devices_previous_hash ON devices(previous_hash)")
        if os.name != "nt":
            os.chmod(self.path, 0o600)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def issue_code(self, worker_id: str | None = None) -> str:
        """A one-use pairing code; with ``worker_id``, a renewal code for that worker.

        Pairing with a renewal code rotates the existing worker's key and expiry and
        keeps its ID, so its jobs, events and artifacts stay reachable; the old key
        stops working. A revoked worker cannot be renewed.
        """
        code = "pair_" + secrets.token_urlsafe(24)
        with closing(self.connect()) as db, db:
            if worker_id is not None:
                device = db.execute("SELECT revoked FROM devices WHERE id=?", (worker_id,)).fetchone()
                if device is None:
                    raise ProtocolError("not_found", 404)
                if device["revoked"]:
                    raise ProtocolError("revoked", 403)
            db.execute("DELETE FROM codes WHERE expiry<=?", (self.clock(),))
            db.execute("INSERT INTO codes VALUES (?,?,?)", (digest(code), self.clock() + 600, worker_id))
        return code

    def advertised_accounts(self, worker_id: str) -> list[dict]:
        """The worker's advertised accounts, in the order it sent them (for the operator and tests)."""
        with closing(self.connect()) as db:
            rows = db.execute("SELECT account_ref,label,is_default FROM advertised_accounts WHERE device=? "
                              "ORDER BY position", (worker_id,)).fetchall()
        return [{"account_ref": r[0], "label": r[1], "default": bool(r[2])} for r in rows]

    def readiness(self, worker_id: str) -> dict | None:
        """The worker's readiness report (folders in sent order and execution mode), or None
        when its current registration has not reported (for the operator and tests)."""
        with closing(self.connect()) as db:
            row = db.execute("SELECT folders,execution FROM readiness WHERE device=?", (worker_id,)).fetchone()
        return None if row is None else {"folders": json.loads(row[0]), "execution": row[1]}

    def capabilities(self, worker_id: str) -> list[str] | None:
        """The features the worker's current registration advertised and this service
        accepted, or None when it has not sent `capabilities` (for the operator and tests)."""
        with closing(self.connect()) as db:
            row = db.execute("SELECT c.features FROM capabilities c JOIN devices d ON d.id=c.device "
                             "WHERE c.device=? AND c.epoch=d.epoch", (worker_id,)).fetchone()
        return None if row is None else json.loads(row[0])

    def reset_events(self, worker_id: str) -> list[dict]:
        """The latest reset events the worker sent, oldest first, each once (for the operator and tests)."""
        with closing(self.connect()) as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT event FROM reset_events WHERE device=? ORDER BY rowid", (worker_id,))]

    def chat_wake(self, worker_id: str, chat_id: str, session_id: str) -> str:
        """Offer the worker one of the owner's Claude chats to wake (for the operator and tests)."""
        wake = chat_wake({"id": str(uuid4()), "chat_id": chat_id, "session_id": session_id})
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO chat_wakes VALUES (?,?,?,?,NULL)", (wake["id"], worker_id, chat_id, session_id))
        return wake["id"]

    def chat_wake_outcome(self, wake_id: str) -> str | None:
        """What the worker said came of a wake; None until it did."""
        with closing(self.connect()) as db:
            row = db.execute("SELECT outcome FROM chat_wakes WHERE id=?", (wake_id,)).fetchone()
        return row[0] if row is not None else None

    def attention(self, worker_id: str) -> dict | None:
        """The worker's latest attention report (open items in sent order, the
        switches, and the close reasons it reported for items it had listed),
        or None when it has never reported (for the operator and tests)."""
        with closing(self.connect()) as db:
            row = db.execute("SELECT notices,replies,items,assistant_replies,details,slack_replies FROM attention WHERE device=?",
                             (worker_id,)).fetchone()
            closed = db.execute("SELECT id,reason FROM attention_closed WHERE device=? ORDER BY rowid",
                                (worker_id,)).fetchall()
            replies = db.execute("SELECT id,item,payload,outcome,origin FROM attention_replies WHERE device=? "
                                 "ORDER BY rowid", (worker_id,)).fetchall()
        if row is None:
            return None
        report = {"notices_enabled": bool(row[0]), "replies_enabled": bool(row[1]), "items": json.loads(row[2]),
                  "closed": {r[0]: r[1] for r in closed},
                  "replies": [{**json.loads(r[2]), "origin": json.loads(r[4] or '{"kind": "app"}'), "outcome": r[3]}
                              for r in replies]}
        if row[3] is not None:
            report["assistant_replies_enabled"] = bool(row[3])
        if row[4] is not None:
            report["details_enabled"] = bool(row[4])
        if row[5] is not None:
            report["slack_replies_enabled"] = bool(row[5])
        return report

    def attention_reply(self, worker_id: str, item_id: str, action: str, *, answers=None, text_value=None,
                        assistant: str | None = None, slack: bool = False) -> str:
        """Queue a reply to one of the worker's open items, as the owner's phone or
        watch would, with ``assistant`` (its label) as an assistant acting for
        the owner, or with ``slack`` as the owner in Slack, only to a session
        started there (for the operator and tests). Refused (ProtocolError) unless
        the worker's latest report lists the item open with that action and
        replies from that source on (an assistant's also needs the worker's
        current registration to have "attention_origin" accepted, Slack's
        "slack_replies" too), and the item has no reply yet."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT replies,items,assistant_replies,slack_replies FROM attention WHERE device=?",
                             (worker_id,)).fetchone()
            item = next((i for i in json.loads(row[1]) if i["id"] == item_id), None) if row is not None else None
            if item is None:
                raise ProtocolError("item_closed", 409)
            origin = None
            device = db.execute("SELECT id,epoch FROM devices WHERE id=?", (worker_id,)).fetchone()
            if slack:
                origin = reply_origin({"kind": "slack"}, slack=True)
                if not row[3] or not (self._advertised(db, device, "attention_origin")
                                      and self._advertised(db, device, "slack_replies")):
                    raise ProtocolError("replies_off", 409)
                if db.execute("SELECT 1 FROM jobs WHERE id=? AND json_extract(payload,'$.origin.kind')='slack'",
                              (item.get("job_id"),)).fetchone() is None:
                    raise ProtocolError("action_not_offered")
            elif assistant is not None:
                origin = reply_origin({"kind": "assistant", "label": assistant})
                if not row[2] or not self._advertised(db, device, "attention_origin"):
                    raise ProtocolError("replies_off", 409)
            elif not row[0]:
                raise ProtocolError("replies_off", 409)
            if action not in item["actions"]:
                raise ProtocolError("action_not_offered")
            if db.execute("SELECT 1 FROM attention_replies WHERE device=? AND item=?",
                          (worker_id, item_id)).fetchone() is not None:
                raise ProtocolError("reply_exists", 409)
            now = self.clock()
            reply = {"id": secrets.token_urlsafe(12), "item_id": item_id, "action": action,
                     "expires_at": stamp(now + REPLY_SECONDS)}
            if action == "answer":
                reply["answers"] = answers
            if action == "message":
                reply["text"] = text_value
            attention_reply({**reply, "origin": origin or {"kind": "app"}}, origin=True, slack=slack)
            db.execute("INSERT INTO attention_replies (id,device,item,payload,expiry,origin) VALUES (?,?,?,?,?,?)",
                       (reply["id"], worker_id, item_id, json.dumps(reply), now + REPLY_SECONDS,
                        json.dumps(origin) if origin is not None else None))
            return reply["id"]

    def attention_workers(self) -> list[str]:
        """Workers with a current attention report, for the operator's listing."""
        with closing(self.connect()) as db:
            return [r[0] for r in db.execute("SELECT device FROM attention ORDER BY device")]

    @staticmethod
    def _advertised(db, device, feature) -> bool:
        """Whether the worker's current registration advertised ``feature`` (and it was accepted)."""
        row = db.execute("SELECT features FROM capabilities WHERE device=? AND epoch=?",
                         (device["id"], device["epoch"])).fetchone()
        return row is not None and feature in json.loads(row[0])

    @classmethod
    def _origin_advertised(cls, db, device) -> bool:
        return cls._advertised(db, device, "origin")

    def revoke(self, worker_id: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # Revocation also drops a pending key and the grace of a previous one.
            if not db.execute("UPDATE devices SET revoked=1,pending_hash=NULL,pending_expiry=NULL,"
                              "previous_hash=NULL,previous_until=NULL WHERE id=?", (worker_id,)).rowcount:
                raise ProtocolError("not_found", 404)
            db.execute("DELETE FROM advertised_accounts WHERE device=?", (worker_id,))
            db.execute("DELETE FROM account_choice_epochs WHERE device=?", (worker_id,))
            db.execute("DELETE FROM readiness WHERE device=?", (worker_id,))
            db.execute("DELETE FROM capabilities WHERE device=?", (worker_id,))
            db.execute("DELETE FROM reset_events WHERE device=?", (worker_id,))
            db.execute("DELETE FROM chat_wakes WHERE device=?", (worker_id,))
            db.execute("DELETE FROM attention WHERE device=?", (worker_id,))
            db.execute("DELETE FROM attention_closed WHERE device=?", (worker_id,))
            db.execute("DELETE FROM attention_known WHERE device=?", (worker_id,))
            db.execute("DELETE FROM attention_replies WHERE device=?", (worker_id,))
            db.execute("UPDATE jobs SET state='interrupted' WHERE device=? AND state NOT IN "
                       "('queued','succeeded','failed','cancelled','interrupted','expired')", (worker_id,))

    def _sweep(self, db, now):
        db.execute("UPDATE jobs SET state='expired' WHERE state='queued' AND expiry<=?", (now,))
        # A session job its worker renews comes back (renew, below).
        db.execute("UPDATE jobs SET state='interrupted',interrupted_by='unseen' WHERE state IN "
                   "('claimed','starting','running','cancel_requested') "
                   "AND device IN (SELECT id FROM devices WHERE seen IS NULL OR seen<=?)",
                   (now - HEARTBEAT_SECONDS * MISSED_HEARTBEATS,))

    @classmethod
    def _device(cls, db, key, now):
        """Authenticate a device key; read-only, so it runs before any write lock or sweep."""
        return cls._authenticate(db, key, now)[0]

    @staticmethod
    def _authenticate(db, key, now):
        """``(device, slot)`` for a device key: its ``current`` key, a ``pending`` rotated
        key (promoted by the caller before the operation runs), or the ``previous`` key
        inside its grace after a promotion. Read-only."""
        if not key or len(key) > 200:
            raise ProtocolError("unauthorized", 401)
        hashed = digest(key)
        slot = "current"
        device = db.execute("SELECT * FROM devices WHERE key_hash=?", (hashed,)).fetchone()
        if device is None:
            slot = "pending"
            device = db.execute("SELECT * FROM devices WHERE pending_hash=? AND pending_expiry>?",
                                (hashed, now)).fetchone()
        if device is None:
            slot = "previous"
            device = db.execute("SELECT * FROM devices WHERE previous_hash=? AND previous_until>?",
                                (hashed, now)).fetchone()
        if device is None:
            raise ProtocolError("unauthorized", 401)
        if device["revoked"]:
            raise ProtocolError("revoked", 403)
        if slot == "current" and device["expiry"] <= now:
            raise ProtocolError("device_expired", 401)
        return device, slot

    @staticmethod
    def _promote(db, key, now):
        """Make a pending key current. The key it replaces stays accepted for the grace
        period, never past its own expiry, and not at all once it has expired. Never
        registers or touches the worker epoch, claims or leases."""
        device = db.execute("SELECT * FROM devices WHERE pending_hash=? AND pending_expiry>? AND revoked=0",
                            (digest(key), now)).fetchone()
        if device is None:
            return
        live = device["expiry"] > now
        db.execute("UPDATE devices SET previous_hash=?,previous_until=?,key_hash=pending_hash,"
                   "expiry=pending_expiry,pending_hash=NULL,pending_expiry=NULL,promoted_at=? WHERE id=?",
                   (device["key_hash"] if live else None,
                    min(now + PREVIOUS_KEY_GRACE_SECONDS, device["expiry"]) if live else None,
                    now, device["id"]))

    def request(self, operation: str, value: object, key: str | None = None) -> dict:
        # A refused request has not touched the database, so a retry is safe.
        if not self._requests.acquire(timeout=self.request_wait_seconds):
            raise ProtocolError("service_unavailable", 503)
        try:
            return self._request(operation, value, key)
        finally:
            self._requests.release()

    def _request(self, operation: str, value: object, key: str | None = None) -> dict:
        db = self.connect()
        try:
            now = self.clock()
            if operation != "pair":
                if self._authenticate(db, key, now)[1] == "pending":
                    # The first request with a rotated key promotes it, whatever it asks.
                    db.execute("BEGIN IMMEDIATE")
                    self._promote(db, key, now)
                    db.commit()
            self._sweep(db, now)
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            if operation == "pair":
                data = fields(value, {"code"})
                hashed = digest(text(data["code"]))
                row = db.execute("SELECT expiry,device FROM codes WHERE hash=?", (hashed,)).fetchone()
                if row is None or row[0] <= now:
                    raise ProtocolError("invalid_code")
                db.execute("DELETE FROM codes WHERE hash=?", (hashed,))
                device_key = secrets.token_urlsafe(32)
                if row[1] is not None:
                    # Renewal: rotate the key in place; a worker revoked since the code was issued stays revoked.
                    worker_id = row[1]
                    # Like registration, rotation clears liveness: only a heartbeat with the new key restores it.
                    # It replaces every key: a pending or previous key must not outlive it.
                    if not db.execute("UPDATE devices SET key_hash=?,expiry=?,seen=NULL,pending_hash=NULL,"
                                      "pending_expiry=NULL,previous_hash=NULL,previous_until=NULL,promoted_at=NULL "
                                      "WHERE id=? AND revoked=0",
                                      (digest(device_key), now + DEVICE_TTL_SECONDS, worker_id)).rowcount:
                        raise ProtocolError("invalid_code")
                else:
                    worker_id = uuid4().hex
                    db.execute("INSERT INTO devices(id,key_hash,expiry) VALUES (?,?,?)",
                               (worker_id, digest(device_key), now + DEVICE_TTL_SECONDS))
                result = {"worker_id": worker_id, "device_key": device_key, "expires_at": stamp(now + DEVICE_TTL_SECONDS)}
            else:
                # Re-read inside the write transaction so a concurrent revocation cannot race the check.
                device = self._device(db, key, now)
                result = self._authorized(db, operation, value, device, now)
            db.commit()
            return result
        finally:
            db.close()

    @staticmethod
    def _take_acks(db, device_id, acks, now):
        """Record a heartbeat's acknowledgements, in order. Never refuses the
        heartbeat: a malformed entry, one for an unknown or another worker's
        reply, or one after the grace past its expiry is ignored. A reply's first
        outcome is final, except that ``sent`` may become ``applied``; an ID may
        appear more than once."""
        for ack in acks if isinstance(acks, list) else []:
            try:
                attention_acks([ack])
            except ProtocolError:
                continue
            row = db.execute("SELECT outcome,expiry FROM attention_replies WHERE id=? AND device=?",
                             (ack["id"], device_id)).fetchone()
            if row is None or now > row[1] + REPLY_ACK_GRACE_SECONDS:
                continue
            if row[0] is None or (row[0] == "sent" and ack["outcome"] == "applied"):
                db.execute("UPDATE attention_replies SET outcome=? WHERE id=?", (ack["outcome"], ack["id"]))

    @classmethod
    def _owed_replies(cls, db, device, now):
        """The replies still owed: unacknowledged, unexpired, their item still listed.
        Each names its origin for a registration with "attention_origin" accepted;
        any other gets the owner's own replies only, and one from Slack goes only with
        "slack_replies" accepted too."""
        slack = cls._advertised(db, device, "slack_replies")
        origins = cls._advertised(db, device, "attention_origin")
        report = db.execute("SELECT items FROM attention WHERE device=?", (device["id"],)).fetchone()
        open_items = {item["id"] for item in json.loads(report[0])} if report is not None else set()
        rows = db.execute("SELECT item,payload,origin FROM attention_replies WHERE device=? AND outcome IS NULL "
                          "AND expiry>? ORDER BY rowid", (device["id"], now)).fetchall()
        owed = []
        for item, payload, origin in rows:
            if item not in open_items or (origin is not None and not origins):
                continue
            if origin is not None and json.loads(origin)["kind"] == "slack" and not slack:
                continue
            owed.append({**json.loads(payload), **({"origin": json.loads(origin or '{"kind": "app"}')}
                                                   if origins else {})})
        return owed[:MAX_ATTENTION_REPLIES]

    @staticmethod
    def _epoch(data, device):
        if integer(data["worker_epoch"], 1) != device["epoch"]:
            raise ProtocolError("stale_epoch", 409)

    @staticmethod
    def _job(db, job_id, device):
        job = db.execute("SELECT * FROM jobs WHERE id=?", (text(job_id),)).fetchone()
        if job is None or job["device"] != device["id"]:
            raise ProtocolError("not_found", 404)  # another owner's job is indistinguishable from none
        return job

    def _fence(self, data, job, device):
        self._epoch(data, device)
        if integer(data["epoch"], 1) != job["epoch"]:
            raise ProtocolError("stale_epoch", 409)

    @staticmethod
    def _summary(job):
        return {"job_id": job["id"], "state": job["state"], "epoch": job["epoch"],
                "event_cursor": job["cursor"], "expires_at": stamp(job["expiry"]),
                "cancel_requested": bool(job["cancel"])}

    def _authorized(self, db, op, value, device, now):
        if op == "register":
            fields(value, set())
            epoch = device["epoch"] + 1
            # Only heartbeat counts as liveness; a registration alone leaves the worker offline,
            # even when the previous incarnation's heartbeat is still fresh.
            db.execute("UPDATE devices SET epoch=?,seen=NULL WHERE id=?", (epoch, device["id"]))
            # A new registration starts with no advertised accounts; the worker resends them.
            db.execute("DELETE FROM advertised_accounts WHERE device=?", (device["id"],))
            db.execute("DELETE FROM account_choice_epochs WHERE device=?", (device["id"],))
            # ...and has not reported its folders or execution mode either.
            db.execute("DELETE FROM readiness WHERE device=?", (device["id"],))
            # ...nor advertised any capability. Its attention report stays: a restarted
            # worker reports the same open items again, which are not new.
            db.execute("DELETE FROM capabilities WHERE device=?", (device["id"],))
            # A restarted worker ran nothing on, so no session comes back either (renew: stale_epoch).
            db.execute("UPDATE jobs SET state='interrupted',interrupted_by='registration' WHERE device=? AND "
                       "(state IN ('claimed','starting','running','cancel_requested') OR interrupted_by='unseen')",
                       (device["id"],))
            return {"worker_id": device["id"], "worker_epoch": epoch,
                    "heartbeat_seconds": HEARTBEAT_SECONDS, "lease_seconds": LEASE_SECONDS}
        if op in {"heartbeat", "poll"}:
            data = fields(value, {"worker_epoch"}, {"attention_acks"} if op == "heartbeat" else set())
            self._epoch(data, device)
            if op == "heartbeat":
                db.execute("UPDATE devices SET seen=? WHERE id=?", (now, device["id"]))
                canceled = db.execute(
                    "SELECT id FROM jobs WHERE device=? AND cancel=1 AND confirmed=0 AND state IN (?,?,?,?,?) "
                    "ORDER BY state='interrupted', rowid DESC LIMIT ?", (device["id"], *ENFORCE_CANCEL, MAX_CANCEL_IDS))
                result = {"last_seen_at": stamp(now), "cancel_job_ids": [r[0] for r in canceled]}
                # Outcomes count from any registration of this worker; replies go
                # only to one that advertised the extension.
                self._take_acks(db, device["id"], data.get("attention_acks"), now)
                if self._advertised(db, device, "attention"):
                    result["attention_replies"] = self._owed_replies(db, device, now)
                if self._advertised(db, device, "chat_wakes"):
                    result["chat_wakes"] = [
                        {"id": r[0], "chat_id": r[1], "session_id": r[2]} for r in db.execute(
                            "SELECT id,chat,session FROM chat_wakes WHERE device=? AND outcome IS NULL "
                            "ORDER BY rowid LIMIT ?", (device["id"], MAX_CHAT_WAKES))]
                return result
            if device["seen"] is None or device["seen"] <= now - HEARTBEAT_SECONDS * MISSED_HEARTBEATS:
                raise ProtocolError("offline_worker", 409)
            active = db.execute("SELECT * FROM jobs WHERE device=? AND epoch>0 AND state NOT IN "
                                "('succeeded','failed','cancelled','interrupted','expired')", (device["id"],)).fetchone()
            if active is not None:
                if active["lease"] <= now:
                    raise ProtocolError("lease_lost", 409)
                job = active
            else:
                # A job carrying account_ref is offered only once this registration has
                # sent `accounts`, so a worker without the extension never receives it.
                sent = db.execute("SELECT 1 FROM account_choice_epochs WHERE device=? AND epoch=?",
                                  (device["id"], device["epoch"])).fetchone() is not None
                # Likewise a job carrying origin (mode), only while this registration advertises
                # "origin" ("hosted_sessions").
                origin = self._origin_advertised(db, device)
                sessions = self._advertised(db, device, "hosted_sessions")
                job = db.execute("SELECT * FROM jobs WHERE device=? AND state='queued'"
                                 + ("" if sent else " AND json_extract(payload,'$.account_ref') IS NULL")
                                 + ("" if origin else " AND json_extract(payload,'$.origin') IS NULL")
                                 + ("" if sessions else " AND json_extract(payload,'$.mode') IS NULL")
                                 + " ORDER BY rowid LIMIT 1", (device["id"],)).fetchone()
                if job is None:
                    return {"claim": None}
                db.execute("UPDATE jobs SET state='claimed',epoch=epoch+1,lease=? WHERE id=?",
                           (now + LEASE_SECONDS, job["id"]))
                job = self._job(db, job["id"], device)
            return {"claim": {"job_id": job["id"], "epoch": job["epoch"], "lease_until": stamp(job["lease"]),
                              "submission": json.loads(job["payload"])}}
        if op == "accounts":
            # Optional account choice extension: atomically replace the advertised set.
            data = fields(value, {"worker_epoch", "accounts"})
            self._epoch(data, device)
            entries = advertised_accounts(data["accounts"])
            db.execute("DELETE FROM advertised_accounts WHERE device=?", (device["id"],))
            db.executemany("INSERT INTO advertised_accounts VALUES (?,?,?,?,?)",
                           [(device["id"], e.account_ref, e.label, int(e.default), i) for i, e in enumerate(entries)])
            db.execute("INSERT OR REPLACE INTO account_choice_epochs VALUES (?,?)", (device["id"], device["epoch"]))
            return {"account_count": len(entries)}
        if op == "readiness":
            # Optional readiness report extension: atomically replace the report.
            data = fields(value, {"worker_epoch", "folders", "execution"})
            self._epoch(data, device)
            folders = reported_folders(data["folders"])
            mode = execution_mode(data["execution"])
            db.execute("INSERT OR REPLACE INTO readiness VALUES (?,?,?)",
                       (device["id"], json.dumps([f.to_dict() for f in folders]), mode))
            return {"folder_count": len(folders)}
        if op == "capabilities":
            # Optional capabilities extension: atomically replace the advertised set;
            # unknown features are ignored, the answer is the subset accepted here.
            data = fields(value, {"worker_epoch", "features"})
            self._epoch(data, device)
            accepted = [feature for feature in capability_features(data["features"]) if feature in FEATURES]
            db.execute("INSERT OR REPLACE INTO capabilities VALUES (?,?,?)",
                       (device["id"], device["epoch"], json.dumps(accepted)))
            return {"features": accepted}
        if op == "reset_events":
            # Optional reset events extension: this service only records them, each once.
            data = fields(value, {"worker_epoch", "events"})
            self._epoch(data, device)
            events = reset_event_report(data["events"])
            if not self._advertised(db, device, "reset_events"):
                raise ProtocolError("invalid_request")
            if device["seen"] is None or device["seen"] <= now - HEARTBEAT_SECONDS * MISSED_HEARTBEATS:
                raise ProtocolError("offline_worker", 409)
            db.executemany("INSERT OR IGNORE INTO reset_events VALUES (?,?,?)",
                           [(device["id"], event["id"], json.dumps(event)) for event in events])
            db.execute("DELETE FROM reset_events WHERE device=? AND rowid NOT IN (SELECT rowid FROM reset_events "
                       "WHERE device=? ORDER BY rowid DESC LIMIT 100)", (device["id"], device["id"]))
            return {"event_count": len(events)}
        if op == "chat_wake_result":
            # Optional chat wakes extension: the first answer counts.
            data = chat_wake_result(value)
            self._epoch(data, device)
            if not self._advertised(db, device, "chat_wakes"):
                raise ProtocolError("invalid_request")
            recorded = db.execute("UPDATE chat_wakes SET outcome=? WHERE id=? AND device=? AND outcome IS NULL",
                                  (data["outcome"], data["id"], device["id"])).rowcount
            return {"recorded": bool(recorded)}
        if op == "attention":
            # Optional session attention extension: atomically replace the open items
            # and record each close once, with its reason.
            origins = self._advertised(db, device, "attention_origin")
            slack = origins and self._advertised(db, device, "slack_replies")
            data = attention_report(value, origin=origins, slack=slack,
                                    sessions=self._advertised(db, device, "hosted_sessions"))
            self._epoch(data, device)
            if not self._advertised(db, device, "attention"):
                raise ProtocolError("invalid_request")
            # A hosted session's item names a session job of this worker, in any state.
            for item in data["items"]:
                if "job_id" in item and db.execute(
                        "SELECT 1 FROM jobs WHERE id=? AND device=? AND json_extract(payload,'$.mode')=?",
                        (item["job_id"], device["id"], SESSION_MODE)).fetchone() is None:
                    raise ProtocolError("invalid_request")
            details = data.get("details_enabled")
            db.execute("INSERT OR REPLACE INTO attention "
                       "(device,notices,replies,items,assistant_replies,details,slack_replies) VALUES (?,?,?,?,?,?,?)",
                       (device["id"], int(data["notices_enabled"]), int(data["replies_enabled"]),
                        json.dumps(data["items"]), int(data["assistant_replies_enabled"]) if origins else None,
                        None if details is None else int(details),
                        int(data["slack_replies_enabled"]) if slack else None))
            # A close is kept for any item this service listed since the worker
            # paired (a close can arrive reports after the item left the list);
            # one for an item it never listed is ignored.
            db.executemany("INSERT OR IGNORE INTO attention_known VALUES (?,?)",
                           [(device["id"], item["id"]) for item in data["items"]])
            db.execute("DELETE FROM attention_known WHERE device=? AND rowid NOT IN (SELECT rowid FROM "
                       "attention_known WHERE device=? ORDER BY rowid DESC LIMIT 5000)", (device["id"], device["id"]))
            known = {r[0] for r in db.execute("SELECT id FROM attention_known WHERE device=?", (device["id"],))}
            db.executemany("INSERT OR IGNORE INTO attention_closed VALUES (?,?,?)",
                           [(device["id"], c["id"], c["reason"]) for c in data["closed"] if c["id"] in known])
            return {"item_count": len(data["items"])}
        if op == "rotate_key":
            # Optional key rotation extension: a new pending key, current once first used.
            data = fields(value, {"worker_epoch"})
            self._epoch(data, device)
            if not self._advertised(db, device, "key_rotation"):
                raise ProtocolError("invalid_request")
            # Replacing a pending key (a retry after a lost response) is always allowed;
            # a new rotation within an hour of the last promotion is not.
            if (device["pending_hash"] is None and device["promoted_at"] is not None
                    and now < device["promoted_at"] + ROTATION_INTERVAL_SECONDS):
                raise ProtocolError("rotation_too_soon", 409)
            device_key = secrets.token_urlsafe(32)
            expiry = now + DEVICE_TTL_SECONDS
            db.execute("UPDATE devices SET pending_hash=?,pending_expiry=? WHERE id=?",
                       (digest(device_key), expiry, device["id"]))
            return {"worker_id": device["id"], "device_key": device_key, "expires_at": stamp(expiry)}
        if op == "submit":
            submission = Submission.from_dict(value, allow_account_ref=True, allow_origin=True, allow_mode=True)
            if submission.worker_id != device["id"]:
                raise ProtocolError("forbidden", 403)
            # account_ref, origin and mode, when present, are part of the normalized idempotency payload.
            payload = json.dumps(submission.to_dict(), sort_keys=True)
            prior = db.execute("SELECT * FROM jobs WHERE device=? AND idem=?",
                               (device["id"], submission.job.idempotency_key)).fetchone()
            if prior is not None:
                if payload != prior["payload"]:
                    raise ProtocolError("idempotency_conflict", 409)
                return {"job_id": prior["id"], "state": prior["state"]}
            # A new admission may name only an account the worker currently advertises.
            if submission.account_ref is not None and db.execute(
                    "SELECT 1 FROM advertised_accounts WHERE device=? AND account_ref=?",
                    (device["id"], submission.account_ref)).fetchone() is None:
                raise ProtocolError("invalid_request")
            # ...and carry an origin only for a worker whose current registration advertised it.
            if submission.origin is not None and not self._origin_advertised(db, device):
                raise ProtocolError("invalid_request")
            # ...and be a session only for one whose current registration advertised "hosted_sessions".
            if submission.mode is not None and not self._advertised(db, device, "hosted_sessions"):
                raise ProtocolError("invalid_request")
            if device["seen"] is None or device["seen"] <= now - HEARTBEAT_SECONDS * MISSED_HEARTBEATS:
                raise ProtocolError("offline_worker", 409)
            expiry = submission.job.expires_at.timestamp()
            if not now < expiry <= now + 86400:
                raise ProtocolError("invalid_request")
            count = db.execute("SELECT count(*) FROM jobs WHERE device=? AND state='queued'", (device["id"],)).fetchone()[0]
            if count >= 20:
                raise ProtocolError("queue_full", 409)
            job_id = uuid4().hex
            db.execute("INSERT INTO jobs(id,device,idem,payload,state,expiry) VALUES (?,?,?,?,'queued',?)",
                       (job_id, device["id"], submission.job.idempotency_key, payload, expiry))
            return {"job_id": job_id, "state": "queued"}
        schemas = {
            "job": ({"job_id"}, set()), "cancel": ({"job_id"}, set()),
            "renew": ({"worker_epoch", "job_id", "epoch"}, set()),
            "reconcile": ({"worker_epoch", "job_id", "epoch", "state", "execution_stopped", "unlaunched"}, set()),
            "events": ({"job_id", "after_cursor"}, {"worker_epoch", "epoch", "events"}),
            "upload": ({"worker_epoch", "job_id", "epoch", "artifact"}, set()),
            "artifacts": ({"job_id"}, {"name"}),
        }
        if op not in schemas:
            raise ProtocolError("unsupported_version", 404)  # an unknown operation
        data = fields(value, *schemas[op])
        job = self._job(db, data["job_id"], device)
        if op == "job":
            return self._summary(job)
        if op == "cancel":
            state = job["state"]
            if state not in TERMINAL or (state == "interrupted" and not job["confirmed"]):
                state = "interrupted" if state == "interrupted" else "cancelled" if state == "queued" else "cancel_requested"
                db.execute("UPDATE jobs SET state=?,cancel=1 WHERE id=?", (state, job["id"]))
            return {"job_id": job["id"], "state": state}
        if op in {"renew", "reconcile", "upload"}:
            self._fence(data, job, device)
        if op == "renew":
            # Hosted sessions extension: a session keeps running while its Mac is unseen, so one
            # interrupted only for that is re-admitted (cancel_requested after a cancel), unless
            # another job took the Mac's one admission meanwhile. That renew counts as a sighting
            # of the Mac. Once re-admitted, it comes back only after a heartbeat: while heartbeats
            # fail and renews get through, it stays interrupted. One interrupted for a new
            # registration ran on a worker that is gone.
            session = json.loads(job["payload"]).get("mode") == SESSION_MODE
            if session and job["interrupted_by"] == "registration":
                raise ProtocolError("stale_epoch", 409)
            readmit = (session and job["state"] == "interrupted" and job["interrupted_by"] == "unseen"
                       and (job["readmitted_at"] is None or (device["seen"] or 0) > job["readmitted_at"]))
            if readmit and db.execute(
                    "SELECT 1 FROM jobs WHERE device=? AND id<>? AND epoch>0 AND state NOT IN "
                    "('succeeded','failed','cancelled','interrupted','expired')",
                    (device["id"], job["id"])).fetchone() is not None:
                raise ProtocolError("lease_lost", 409)
            if not readmit and (job["lease"] is None or job["lease"] <= now or job["state"] in TERMINAL):
                raise ProtocolError("lease_lost", 409)
            state = ("cancel_requested" if job["cancel"] else "running") if readmit else job["state"]
            db.execute("UPDATE jobs SET state=?,interrupted_by=NULL,readmitted_at=?,lease=? WHERE id=?",
                       (state, now if readmit else job["readmitted_at"], now + LEASE_SECONDS, job["id"]))
            if readmit:
                db.execute("UPDATE devices SET seen=? WHERE id=?", (now, device["id"]))
            return {"lease_until": stamp(now + LEASE_SECONDS), "state": state,
                    "cancel_requested": bool(job["cancel"])}
        if op == "reconcile":
            state = data["state"]
            stopped, unlaunched = data["execution_stopped"], data["unlaunched"]
            if (not isinstance(state, str) or state not in TERMINAL or type(stopped) is not bool
                    or type(unlaunched) is not bool or (state == "succeeded" and (not stopped or unlaunched))
                    or (state != "interrupted" and not (stopped or unlaunched))):
                raise ProtocolError("invalid_state")
            # A provisional interruption (heartbeat loss, re-registration, revocation) still yields to the
            # journal's true outcome; once a worker confirms any outcome with proof it is final.
            if job["state"] in TERMINAL and (job["state"] != "interrupted" or job["confirmed"]) and state != job["state"]:
                raise ProtocolError("invalid_state")
            db.execute("UPDATE jobs SET state=?,confirmed=max(confirmed,?),interrupted_by=NULL WHERE id=?",
                       (state, int(stopped or unlaunched), job["id"]))
            return {"job_id": job["id"], "state": state}
        if op == "events":
            after = integer(data["after_cursor"])
            if (set(data) & {"worker_epoch", "epoch", "events"}) and not {"worker_epoch", "epoch", "events"} <= data.keys():
                raise ProtocolError("invalid_request")
            if "events" in data:
                self._fence(data, job, device)
                events = data["events"]
                if not isinstance(events, list) or len(events) > 200:
                    raise ProtocolError("invalid_request")
                cursor = job["cursor"]
                for raw in events:
                    event = event_from_dict(raw)
                    if event.job_id != job["id"]:
                        raise ProtocolError("invalid_request")
                    payload = json.dumps(event.to_dict(), sort_keys=True)
                    prior = db.execute("SELECT payload FROM events WHERE job=? AND cursor=?", (job["id"], event.cursor)).fetchone()
                    if prior is not None:
                        if prior[0] != payload:
                            raise ProtocolError("cursor_conflict", 409)
                        continue
                    if event.cursor != cursor + 1:
                        raise ProtocolError("cursor_conflict", 409)
                    db.execute("INSERT INTO events VALUES (?,?,?)", (job["id"], event.cursor, payload))
                    cursor = event.cursor
                    # Only state_changed moves the service-side job; other kinds merely record a state.
                    # An unconfirmed job takes it, never reviving an interrupted one or erasing a
                    # requested cancel (whose flag the event can still set).
                    if (event.kind == SafeEventKind.STATE_CHANGED and event.state is not None
                            and event.state.value in {"starting", "running", "cancel_requested"}):
                        cancel = int(event.state.value == "cancel_requested")
                        db.execute("UPDATE jobs SET cancel=max(cancel,?),state=CASE WHEN state='interrupted' THEN "
                                   "state WHEN cancel OR ? THEN 'cancel_requested' ELSE ? END "
                                   "WHERE id=? AND confirmed=0", (cancel, cancel, event.state.value, job["id"]))
                db.execute("UPDATE jobs SET cursor=? WHERE id=?", (cursor, job["id"]))
            rows = db.execute("SELECT payload,cursor FROM events WHERE job=? AND cursor>? ORDER BY cursor LIMIT 200", (job["id"], after)).fetchall()
            return {"events": [json.loads(r[0]) for r in rows], "next_cursor": rows[-1][1] if rows else after}
        if op == "upload":
            if job["state"] != "succeeded":
                raise ProtocolError("invalid_state")
            artifact = Artifact.from_dict(data["artifact"])
            content_hash = digest_bytes(artifact.content)
            prior = db.execute("SELECT hash FROM artifacts WHERE job=? AND name=?", (job["id"], artifact.name)).fetchone()
            if prior is not None:
                if prior[0] != content_hash:
                    raise ProtocolError("artifact_conflict", 409)
            else:
                if db.execute("SELECT count(*) FROM artifacts WHERE job=?", (job["id"],)).fetchone()[0] >= MAX_ARTIFACTS:
                    raise ProtocolError("artifact_limit", 413)
                db.execute("INSERT INTO artifacts VALUES (?,?,?,?)", (job["id"], artifact.name, content_hash, artifact.content))
            return {"name": artifact.name, "size": len(artifact.content), "sha256": content_hash}
        if "name" in data:
            row = db.execute("SELECT name,content FROM artifacts WHERE job=? AND name=?", (job["id"], text(data["name"], 100))).fetchone()
            if row is None:
                raise ProtocolError("not_found", 404)
            return {"artifact": Artifact(row[0], row[1]).to_dict()}
        rows = db.execute("SELECT name,hash,length(content) FROM artifacts WHERE job=? ORDER BY name", (job["id"],))
        return {"artifacts": [{"name": r[0], "sha256": r[1], "size": r[2]} for r in rows]}


def digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()
