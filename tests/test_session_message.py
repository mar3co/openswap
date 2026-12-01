import json
import os
import time

import pytest

from openswap import attention
from openswap.settings import load_attention_settings, write_attention_settings
from openswap.worker.attention import AttentionStore, validate_notice
from openswap.worker.session_message import BLOCK, LIFETIME, clean_cache, read_block


pytestmark = pytest.mark.skipif(os.name != "posix", reason="the worker and its hooks are POSIX-only")


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_read_exact_stop_only_after_request(tmp_path, provider):
    write_attention_settings(tmp_path, notices=True, details=True)
    raw = "🙂" * (BLOCK + 2) + " Bearer " + "z" * 32 + "\nLast line."
    hook = attention._hook_notice if provider == "claude" else attention._codex_notice
    notice = validate_notice(hook("Stop", json.dumps({"session_id": "a", "cwd": "/tmp",
                             "last_assistant_message": raw}).encode(), capture_root=tmp_path))
    ref = notice["message_ref"]
    store = AttentionStore(tmp_path, switches=lambda: load_attention_settings(tmp_path))
    store._open("idle" if provider == "claude" else "finished", provider, "a", notice,
                published=True, detail={"last_message": notice["last_message"]})
    body, _ = store.report(notices=True, details=True, folder_label=lambda _: "Test")
    entry = body["items"][0]
    assert entry["detail"] == {"last_message": "🙂" * 1000, "message_ref": ref}
    assert "Last line" not in str(body)
    first = store.requested_message_block(entry["id"], ref, 0)
    last = store.requested_message_block(entry["id"], ref, 1)
    assert first == {"text": "🙂" * BLOCK, "more": True}
    assert last["text"].endswith("\nLast line.") and "z" * 32 not in last["text"] and not last["more"]
    assert store.requested_message_block("another-occurrence", ref, 0) == {}
    assert store.requested_message_block(entry["id"], "0" * 32, 0) == {}
    write_attention_settings(tmp_path, details=False)
    assert store.requested_message_block(entry["id"], ref, 0) == {}
    assert "message_ref" not in hook("Stop", json.dumps({"session_id": "a", "cwd": "/tmp",
                                     "last_assistant_message": raw}).encode(), capture_root=tmp_path)
    path = tmp_path / "worker" / "session-messages" / ref
    assert path.stat().st_mode & 0o777 == 0o600
    old = time.time() - LIFETIME - 1
    os.utime(path, (old, old))
    assert not read_block(tmp_path, ref, 0)
    clean_cache(tmp_path)
    assert not path.exists()
