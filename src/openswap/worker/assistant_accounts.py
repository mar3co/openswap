"""Whether the owner's assistants may choose the account a task runs on.

The switch belongs to the backend (OpenTag's Your Macs page); a paired Mac
reads and sets it for itself with the optional ``assistant_accounts``
operation (docs/worker-protocol.md). Nothing is stored here, so the web, the
phone and this Mac always show one value.
"""
from pathlib import Path

from openswap.settings import load_worker_settings
from openswap.worker.pairing import load_enrollment
from openswap.worker.protocol import ProtocolError, fields
from openswap.worker.remote import Transport

# How often Settings › Remote asks again while it is open.
REFRESH_SECONDS = 30.0
# An answer older than this isn't shown: one refresh and its request may still be running.
STALE_SECONDS = 45.0


def pairing_ended(exc: Exception) -> bool:
    """Whether OpenTag refused this Mac's key (expired, or the Mac was removed)."""
    return isinstance(exc, ProtocolError) and exc.status in {401, 403}


def assistant_accounts(root: Path, enabled: bool | None = None, *, transport=None) -> bool | None:
    """Read the switch, or set it to ``enabled``; the value the backend answers.

    None when the backend has no such switch (an unknown operation's 404).
    Raises ``ProtocolError`` when this Mac isn't paired or the backend can't
    be reached.
    """
    url = load_worker_settings(Path(root)).control_service_url
    enrollment = load_enrollment(url) if url else None
    if enrollment is None:
        raise ProtocolError("device_not_paired")
    client = transport or Transport(url, enrollment.device_key)
    try:
        answer = client.request("assistant_accounts", {} if enabled is None else {"enabled": enabled})
    except ProtocolError as exc:
        if exc.status == 404 and exc.code in {"unsupported_version", "not_found"}:
            return None
        raise
    value = fields(answer, {"enabled"})["enabled"]
    if type(value) is not bool:
        raise ProtocolError("invalid_response")
    return value
