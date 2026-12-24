"""Reset events the menu bar handed over for OpenTag, held until OpenTag takes them.

In memory only: an event says that quota is about to be lost, so after a worker
restart, or once its window has reset, it is worth nothing.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from openswap.reset_events import load_destinations
from openswap.worker.protocol import ProtocolError, reset_event, timestamp

MAX_HELD = 100
# ``started`` and ``reset`` are news, not a deadline: they go stale this soon.
NEWS_SECONDS = 600
_IDENTITY = re.compile(r"(claude|codex):[0-9a-f]{64}")


def opentag_enabled(backup_root: Path) -> bool:
    """Whether the owner turned on Settings › Automation › Reset events › Send to OpenTag."""
    return any(d.kind == "opentag" and d.enabled for d in load_destinations(Path(backup_root)))


class ResetEventQueue:
    def __init__(self, enabled: Callable[[], bool]):
        self.enabled = enabled
        self._events: dict[str, dict] = {}
        self._lock = threading.Lock()

    def add(self, value: object) -> None:
        """Hold one event (``openswap.reset_events.worker_event``); ProtocolError when malformed."""
        identity = value.get("identity") if isinstance(value, dict) else None
        if not isinstance(identity, str) or not _IDENTITY.fullmatch(identity):
            raise ProtocolError("invalid_request")
        event = {name: item for name, item in value.items() if name != "identity"}
        if "account_ref" in event or not identity.startswith(f"{event.get('provider')}:"):
            raise ProtocolError("invalid_request")
        reset_event({**event, "account_ref": identity})
        with self._lock:
            self._events[event["id"]] = {**event, "identity": identity}
            while len(self._events) > MAX_HELD:
                del self._events[next(iter(self._events))]

    def pending(self, now: datetime) -> list[dict]:
        """The events still worth sending, oldest first; the others are dropped, and all once the switch is off."""
        enabled = self.enabled()
        with self._lock:
            self._events = {key: e for key, e in self._events.items() if enabled and _expires(e) > now}
            return list(self._events.values())

    def drop(self, events: list[dict]) -> None:
        with self._lock:
            for event in events:
                if self._events.get(event["id"]) is event:
                    del self._events[event["id"]]


def _expires(event: dict) -> datetime:
    if event["type"] == "window.ending_soon":
        return timestamp(event["resets_at"])
    return timestamp(event["observed_at"]) + timedelta(seconds=NEWS_SECONDS)
