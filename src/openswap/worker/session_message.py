"""Local, private copies of the longer text explicitly requested by an owner's app."""

from __future__ import annotations

import os
import re
import stat
import time
import uuid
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
        if REF.fullmatch(path.name):
            try:
                stat = path.stat()
                entries.append((stat.st_mtime, path, stat.st_size))
            except FileNotFoundError:
                pass
    total = 0
    for mtime, path, size in sorted(entries, reverse=True):
        total += size
        if mtime < now - LIFETIME or total > CACHE_BYTES:
            path.unlink(missing_ok=True)


def capture(root: Path, original: str, preview: str) -> str | None:
    from openswap.worker.attention import clean_text

    settings = load_attention_settings(root)
    if not (settings.readable and settings.notices and settings.details):
        return None
    text = mask_shapes(clean_text(original, len(original), multiline=True)).strip()
    if not text or text == preview:
        return None
    folder = root / "worker" / "session-messages"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    ref = uuid.uuid4().hex
    path = folder / ref
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="") as f:
            f.write(text)
        clean_cache(root)
    except OSError:
        path.unlink(missing_ok=True)
        return None
    return ref


def read_block(root: Path, ref: str, block: int) -> dict:
    if not REF.fullmatch(ref) or type(block) is not int or not 0 <= block < 1024:
        return {}
    path = root / "worker" / "session-messages" / ref
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8", newline="") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mtime <= time.time() - LIFETIME:
                return {}
            for _ in range(block):
                if len(f.read(BLOCK)) < BLOCK:
                    return {}
            part = f.read(BLOCK)
            return {"text": part, "more": bool(f.read(1))} if part else {}
    except (OSError, UnicodeError):
        return {}
