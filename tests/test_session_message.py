import json
import os
import time

import pytest

from openswap import attention
from openswap.settings import load_attention_settings, write_attention_settings
from openswap.worker.attention import AttentionStore, validate_notice
from openswap.worker.session_message import BLOCK, LIFETIME, capture, clean_cache, read_block


pytestmark = pytest.mark.skipif(os.name != "posix", reason="the worker and its hooks are POSIX-only")


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_read_exact_stop_only_after_request(tmp_path, provider):
    write_attention_settings(tmp_path, notices=True, details=True)
    raw = "🙂" * (BLOCK + 2) + " Bearer " + "z" * 32 + "\nLast line."
    hook = attention._hook_notice if provider == "claude" else attention._codex_notice
    captures = []
    notice = validate_notice(hook("Stop", json.dumps({"session_id": "a", "cwd": "/tmp",
                             "last_assistant_message": raw}).encode(), captures=captures))
    ref = notice["message_ref"]
    store = AttentionStore(tmp_path, switches=lambda: load_attention_settings(tmp_path))
    store._open("idle" if provider == "claude" else "finished", provider, "a", notice,
                published=True, detail={"last_message": notice["last_message"]})
    waiting, _ = store.report(notices=True, details=True, folder_label=lambda _: "Test")
    assert waiting["items"][0]["detail"] == {"last_message": "🙂" * 1000}
    capture(tmp_path, *captures[0])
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
    other = "1" * 32
    capture(tmp_path, other, raw, notice["last_message"])
    assert not read_block(tmp_path, other, 0)
    path = tmp_path / "worker" / "session-messages" / ref
    assert path.stat().st_mode & 0o777 == 0o600
    old = time.time() - LIFETIME - 1
    os.utime(path, (old, old))
    assert not read_block(tmp_path, ref, 0)
    clean_cache(tmp_path)
    assert not path.exists()


def test_masking_a_short_message_can_push_its_last_line_past_the_preview(tmp_path):
    write_attention_settings(tmp_path, notices=True, details=True)
    original = "Cookie: x\n" * 80 + "Last line."
    assert len(original) < 1000
    captures = []
    notice = attention._hook_notice("Stop", json.dumps({
        "session_id": "a", "cwd": "/tmp", "last_assistant_message": original}).encode(), captures=captures)
    assert "Last line." not in notice["last_message"]
    capture(tmp_path, *captures[0])
    assert read_block(tmp_path, notice["message_ref"], 0)["text"].endswith("Last line.")


def test_hook_delivers_notice_before_deferred_writer(tmp_path, monkeypatch):
    from openswap import paths
    from openswap.worker import session_message

    raw = "first line\n" * 1000
    monkeypatch.setattr(attention, "_read_stdin", lambda: json.dumps({
        "session_id": "a", "cwd": "/tmp", "last_assistant_message": raw}).encode())
    monkeypatch.setattr(paths, "get_backup_root", lambda: tmp_path)
    events = []

    def deliver(notice):
        events.append(("notice", notice["message_ref"]))
        return True

    def fail_to_start(root, ref, original, preview):
        events.append(("capture", ref))
        raise OSError("no child available")

    monkeypatch.setattr(attention, "send_notice", deliver)
    monkeypatch.setattr(session_message, "defer_capture", fail_to_start)
    assert attention.main(["Stop"]) == 0
    assert [name for name, _ in events] == ["notice", "capture"]
    assert events[0][1] == events[1][1]


def test_sequential_and_backward_reads_seek_to_known_unicode_blocks(tmp_path, monkeypatch):
    write_attention_settings(tmp_path, notices=True, details=True)
    ref = "9" * 32
    original = "é" * (BLOCK - 1) + "\r\n" + "🙂" * (BLOCK * 2)
    capture(tmp_path, ref, original, "preview")
    block_reads = []
    fdopen = os.fdopen

    def counting_open(*args, **kwargs):
        stream = fdopen(*args, **kwargs)
        read = stream.read

        def counted(size):
            if size == BLOCK:
                block_reads.append(size)
            return read(size)

        stream.read = counted
        return stream

    monkeypatch.setattr(os, "fdopen", counting_open)
    for index in (0, 1, 2, 1, 3):
        assert read_block(tmp_path, ref, index)["text"] == original[index * BLOCK:(index + 1) * BLOCK]
    assert len(block_reads) == 5
