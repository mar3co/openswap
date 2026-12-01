"""Local, private copies of the longer text explicitly requested by an owner's app."""

from __future__ import annotations

import os
import re
import signal
import stat
import time
from functools import lru_cache
from pathlib import Path

from openswap.redact import mask_shapes
from openswap.settings import load_attention_settings

REF = re.compile(r"[0-9a-f]{32}")
BLOCK = 65536  # Unicode code points, matching the relay.
LIFETIME = 24 * 3600
CACHE_BYTES = 64 * 1024 * 1024


def clean_cache(root: Path) -> None:
    folder = root / "worker" / "session-messages"
    if not folder.is_dir():
        return
    now = time.time()
    entries = []
    for path in folder.iterdir():
        try:
            info = path.lstat()
            if REF.fullmatch(path.name):
                entries.append((info.st_mtime, path, info.st_size))
            elif path.name.startswith(".part-") and REF.fullmatch(path.name[6:]) and info.st_mtime < now - 300:
                path.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
    total = 0
    for mtime, path, size in sorted(entries, reverse=True):
        total += size
        if mtime < now - LIFETIME or total > CACHE_BYTES:
            path.unlink(missing_ok=True)


def defer_capture(root: Path, ref: str, original: str, preview: str) -> None:
    """After delivery, let a detached child sanitize the inherited text without spooling raw input."""
    if os.fork() != 0:
        return
    try:
        os.setsid()
        with open(os.devnull, "r+b", buffering=0) as sink:
            for fd in (0, 1, 2):
                os.dup2(sink.fileno(), fd)
        os.closerange(3, os.sysconf("SC_OPEN_MAX"))
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, 30)
        capture(root, ref, original, preview)
    finally:
        os._exit(0)


def capture(root: Path, ref: str, original: str, preview: str) -> None:
    from openswap.worker.attention import clean_text

    settings = load_attention_settings(root)
    if not (settings.readable and settings.notices and settings.details):
        return
    text = mask_shapes(clean_text(original, len(original), multiline=True)).strip()
    if not text or text == preview:
        return
    folder = root / "worker" / "session-messages"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = folder / (".part-" + ref)
    try:
        with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(partial, folder / ref)
        clean_cache(root)
    finally:
        partial.unlink(missing_ok=True)


def _readable(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_mtime > time.time() - LIFETIME


def ready(root: Path, ref: str) -> bool:
    if not REF.fullmatch(ref):
        return False
    try:
        return _readable((root / "worker" / "session-messages" / ref).lstat())
    except OSError:
        return False


@lru_cache(maxsize=64)
def _positions(device: int, inode: int, modified: int, size: int, ref: str) -> dict[int, int]:
    """Text stream seek positions in one immutable file. Never retain the message itself."""
    return {0: 0}


def read_block(root: Path, ref: str, block: int) -> dict:
    if not REF.fullmatch(ref) or type(block) is not int or not 0 <= block < 1024:
        return {}
    path = root / "worker" / "session-messages" / ref
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8", newline="") as f:
            info = os.fstat(f.fileno())
            if not _readable(info):
                return {}
            positions = _positions(info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, ref)
            start = next(i for i in range(block, -1, -1) if i in positions)
            f.seek(positions[start])
            for i in range(start, block):
                if len(f.read(BLOCK)) < BLOCK:
                    return {}
                positions[i + 1] = f.tell()
            part = f.read(BLOCK)
            if len(part) == BLOCK:
                positions[block + 1] = f.tell()
            return {"text": part, "more": bool(f.read(1))} if part else {}
    except (OSError, UnicodeError):
        return {}
