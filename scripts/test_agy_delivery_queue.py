"""Targeted tests for L2 Neon delivery queue and packet-u3u9-seam retained_body (all 11 locked IDs)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import time

import pytest

from claude_headless import agy_delivery, agy_result_codec
from claude_headless.agy_delivery import DeliveryQueue
from claude_headless.agy_result_codec import retained_body, result_frame


def _make_step_output(tmp_path: Path, conv_id: str, step_idx: int, body: bytes) -> Path:
    artifact_dir = tmp_path / "brains" / conv_id
    step_file = artifact_dir / ".system_generated" / "steps" / str(step_idx) / "output.txt"
    step_file.parent.mkdir(parents=True, exist_ok=True)
    step_file.write_bytes(body)
    return artifact_dir


def _post_payload(
    artifact_dir: Path,
    conv_id: str,
    step_idx: int,
    call_id: str,
    result_text: str,
) -> dict:
    return {
        "conversationId": conv_id,
        "artifactDirectoryPath": str(artifact_dir),
        "stepIdx": step_idx,
        "toolCall": {"id": call_id, "name": "mcp_workflowy_node", "args": {}},
        "result": result_text,
    }


def test_inject_unemitted_in_seq_order(tmp_path: Path) -> None:
    conv = "conv-seq-order"
    run_dir = tmp_path / "run"
    art = _make_step_output(tmp_path, conv, 1, b"FIRST-BODY-ALPHA")
    _make_step_output(tmp_path, conv, 2, b"SECOND-BODY-BETA")
    _make_step_output(tmp_path, conv, 3, b"THIRD-BODY-GAMMA")

    q = DeliveryQueue(run_dir, conv)
    r1 = q.post_tool_use_sync(_post_payload(art, conv, 1, "call-a", "[truncated]"))
    r2 = q.post_tool_use_sync(_post_payload(art, conv, 2, "call-b", "[truncated]"))
    r3 = q.post_tool_use_sync(_post_payload(art, conv, 3, "call-c", "[truncated]"))
    assert [r1["seq"], r2["seq"], r3["seq"]] == [1, 2, 3]

    out = q.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 5})
    assert out["status"] == "injected"
    assert out["emitted"] == ["call-a", "call-b", "call-c"]
    steps = out["response"]["injectSteps"]
    assert len(steps) == 3
    texts = [s["userMessage"] for s in steps]
    assert "FIRST-BODY-ALPHA" in texts[0]
    assert "SECOND-BODY-BETA" in texts[1]
    assert "THIRD-BODY-GAMMA" in texts[2]
    for msg in texts:
        assert result_frame(msg, conv) is not None


def test_repeat_or_regress_injects_nothing_keeps_entries_not_known(tmp_path: Path) -> None:
    conv = "conv-watermark"
    run_dir = tmp_path / "run"
    art = _make_step_output(tmp_path, conv, 1, b"BODY-1")
    _make_step_output(tmp_path, conv, 2, b"BODY-2")
    q = DeliveryQueue(run_dir, conv)

    q.post_tool_use_sync(_post_payload(art, conv, 1, "call-1", "preview"))
    first = q.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 10})
    assert first["emitted"] == ["call-1"]

    # Retain another entry, then send repeat (== 10) and regress (< 10) PreInvocation.
    q.post_tool_use_sync(_post_payload(art, conv, 2, "call-2", "preview"))
    rep = q.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 10})
    reg = q.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 9})
    for res in (rep, reg):
        assert res["status"] == "not_known"
        assert res["reason"] == "watermark_not_advanced"
        assert res["response"] == {}
        assert res["emitted"] == []
    assert q.read_queue()["pending"] == [{"seq": 2, "tool_call_id": "call-2"}]

    # Advancing watermark past 10 injects the kept pending row cleanly.
    adv = q.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 11})
    assert adv["emitted"] == ["call-2"]
    assert "BODY-2" in adv["response"]["injectSteps"][0]["userMessage"]


def test_adopter_never_injects_emitted_twice(tmp_path: Path) -> None:
    conv = "conv-adopt"
    run_dir = tmp_path / "run"
    art = _make_step_output(tmp_path, conv, 1, b"EMITTED-ONCE")
    original = DeliveryQueue(run_dir, conv)
    original.post_tool_use_sync(_post_payload(art, conv, 1, "call-once", "preview"))
    first = original.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 4})
    assert first["emitted"] == ["call-once"]

    # Adopting host constructs a fresh DeliveryQueue over the same run_dir.
    adopter = DeliveryQueue(run_dir, conv)
    # Replaying PostToolUse for the already-retained call-id must not re-add it.
    dup = adopter.post_tool_use_sync(_post_payload(art, conv, 1, "call-once", "preview"))
    assert dup["status"] == "duplicate"
    # Advancing watermark emits nothing because call-once already left queue.json.
    second = adopter.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 8})
    assert second["emitted"] == []
    assert second["response"] == {}


def test_entries_leave_only_with_run_dir_retention(tmp_path: Path) -> None:
    conv = "conv-keep-entries"
    run_dir = tmp_path / "run"
    art = _make_step_output(tmp_path, conv, 0, b"KEEP-ME-ON-DISK")
    q = DeliveryQueue(run_dir, conv)
    q.post_tool_use_sync(_post_payload(art, conv, 0, "call-keep", "preview"))
    q.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 3})

    # Entry file MUST NOT be unlinked by the hook after emission.
    entry_file = run_dir / "retained" / "call-keep"
    assert entry_file.is_file()
    assert retained_body(run_dir, "call-keep") == b"KEEP-ME-ON-DISK"


def test_full_bytes_from_hook_named_step_file_no_banner_read(tmp_path: Path) -> None:
    conv = "conv-no-banner"
    run_dir = tmp_path / "run"
    real_body = b"AUTHORITATIVE-STEP-BYTES-\xe2\x9c\x85"
    decoy = tmp_path / "decoy.txt"
    decoy.write_bytes(b"DECOY-BANNER-FILE")
    art = _make_step_output(tmp_path, conv, 7, real_body)

    # Banner points at a decoy file:// URI; delivery MUST ignore banners and read stepIdx=7.
    banner_result = f"Truncated! Full output at file://{decoy} (200000 bytes)"
    q = DeliveryQueue(run_dir, conv)
    res = q.post_tool_use_sync(_post_payload(art, conv, 7, "call-7", banner_result))
    assert res["status"] == "retained"
    assert retained_body(run_dir, "call-7") == real_body
    assert not hasattr(agy_delivery, "_banner_uri_fallback")


def test_inline_when_step_bytes_contained_in_result(tmp_path: Path) -> None:
    conv = "conv-inline"
    run_dir = tmp_path / "run"
    small = b"complete small payload"
    art = _make_step_output(tmp_path, conv, 2, small)
    q = DeliveryQueue(run_dir, conv)
    res = q.post_tool_use_sync(
        _post_payload(art, conv, 2, "call-small", "Header: complete small payload\nFooter")
    )
    assert res["status"] == "inline"
    assert res["retained"] is False
    assert retained_body(run_dir, "call-small") is None
    assert not (run_dir / "queue.json").exists()


def test_missing_step_file_not_known_nothing_retained(tmp_path: Path) -> None:
    conv = "conv-missing"
    run_dir = tmp_path / "run"
    art = tmp_path / "brains" / conv
    art.mkdir(parents=True)
    q = DeliveryQueue(run_dir, conv)

    # Missing step file -> not_known, nothing retained.
    res = q.post_tool_use_sync(_post_payload(art, conv, 99, "call-miss", "preview"))
    assert res["status"] == "not_known"
    assert res["reason"] == "step_file_missing"
    assert res["retained"] is False
    assert retained_body(run_dir, "call-miss") is None

    # Symlink step file -> refused, nothing retained.
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    sym_step = art / ".system_generated" / "steps" / "3" / "output.txt"
    sym_step.parent.mkdir(parents=True, exist_ok=True)
    sym_step.symlink_to(outside)
    sym_res = q.post_tool_use_sync(_post_payload(art, conv, 3, "call-sym", "preview"))
    assert sym_res["status"] == "not_known"
    assert sym_res["reason"] == "step_file_symlink_refused"
    assert retained_body(run_dir, "call-sym") is None

    # Invalid UTF-8 step file -> not_known, nothing retained.
    bad_art = _make_step_output(tmp_path, conv, 4, b"\xff\xfe\xfd")
    utf_res = q.post_tool_use_sync(_post_payload(bad_art, conv, 4, "call-badutf", "preview"))
    assert utf_res["status"] == "not_known"
    assert utf_res["reason"] == "step_file_not_utf8"
    assert retained_body(run_dir, "call-badutf") is None


def test_record_holds_only_unemitted_rows(tmp_path: Path) -> None:
    conv = "conv-compact-record"
    run_dir = tmp_path / "run"
    art = _make_step_output(tmp_path, conv, 1, b"TURN-1-A")
    _make_step_output(tmp_path, conv, 2, b"TURN-1-B")
    _make_step_output(tmp_path, conv, 3, b"TURN-2-C")
    q = DeliveryQueue(run_dir, conv)

    q.post_tool_use_sync(_post_payload(art, conv, 1, "c1", "p"))
    q.post_tool_use_sync(_post_payload(art, conv, 2, "c2", "p"))
    q.pre_invocation_sync({"conversationId": conv, "initialNumSteps": 5})

    after_emit = json.loads((run_dir / "queue.json").read_text(encoding="utf-8"))
    assert set(after_emit.keys()) == {"next_seq", "watermark", "pending"}
    assert after_emit == {"next_seq": 3, "watermark": 5, "pending": []}

    q.post_tool_use_sync(_post_payload(art, conv, 3, "c3", "p"))
    after_second = json.loads((run_dir / "queue.json").read_text(encoding="utf-8"))
    assert after_second == {
        "next_seq": 4,
        "watermark": 5,
        "pending": [{"seq": 3, "tool_call_id": "c3"}],
    }


def test_disk_io_off_the_event_loop(tmp_path: Path) -> None:
    conv = "conv-off-loop"
    run_dir = tmp_path / "run"
    art = _make_step_output(tmp_path, conv, 1, b"OFF-LOOP-BODY")
    loop_thread_id = threading.get_ident()
    observed_threads: list[int] = []

    def _record_thread(_path: Path, _data: bytes) -> None:
        observed_threads.append(threading.get_ident())

    q = DeliveryQueue(run_dir, conv, on_before_replace=_record_thread)

    async def _run() -> None:
        nonlocal loop_thread_id
        loop_thread_id = threading.get_ident()
        await q.post_tool_use(_post_payload(art, conv, 1, "call-offloop", "p"))
        await q.pre_invocation({"conversationId": conv, "initialNumSteps": 3})
        await q.await_threads()

    asyncio.run(_run())
    assert len(observed_threads) == 2
    assert all(tid != loop_thread_id for tid in observed_threads)


def test_cancelled_hook_keeps_lock_until_its_replace_lands(tmp_path: Path) -> None:
    conv = "conv-cancel-lock"
    run_dir = tmp_path / "run"
    art = _make_step_output(tmp_path, conv, 1, b"FIRST-CANCELLED-CALL")
    _make_step_output(tmp_path, conv, 2, b"SECOND-CALL")

    entered_first = threading.Event()
    release_first = threading.Event()
    events: list[str] = []
    call_count = 0

    def _hook_before_replace(_path: Path, data: bytes) -> None:
        nonlocal call_count
        call_count += 1
        idx = call_count
        if idx == 1:
            events.append("first_in_replace_wait")
            entered_first.set()
            assert release_first.wait(timeout=5.0)
            events.append("first_replace_committing")
        else:
            events.append("second_replace_committing")

    q = DeliveryQueue(run_dir, conv, on_before_replace=_hook_before_replace)

    async def _run() -> None:
        t1 = asyncio.create_task(q.post_tool_use(_post_payload(art, conv, 1, "c-first", "p")))
        # Wait until worker thread 1 holds the lock inside _write_queue_unlocked.
        while not entered_first.is_set():
            await asyncio.sleep(0.005)
        # Cancel awaiting handler while worker thread 1 is still mid-replace.
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1

        # Start second hook while worker thread 1 still holds the lock.
        t2 = asyncio.create_task(q.post_tool_use(_post_payload(art, conv, 2, "c-second", "p")))
        await asyncio.sleep(0.03)
        # Second hook MUST NOT have entered replace before first finishes.
        assert "second_replace_committing" not in events

        release_first.set()
        res2 = await t2
        assert res2["status"] == "retained"
        await q.await_threads()

    asyncio.run(_run())
    assert events == [
        "first_in_replace_wait",
        "first_replace_committing",
        "second_replace_committing",
    ]
    rec = q.read_queue()
    assert rec["next_seq"] == 3
    assert rec["pending"] == [
        {"seq": 1, "tool_call_id": "c-first"},
        {"seq": 2, "tool_call_id": "c-second"},
    ]


def test_retained_body_returns_the_written_entry_or_none(tmp_path: Path) -> None:
    conv = "conv-retained-body"
    run_dir = tmp_path / "run"
    payload_bytes = b"exact UTF-8 payload \xf0\x9f\x9a\x80\r\nline2"
    art = _make_step_output(tmp_path, conv, 0, payload_bytes)

    assert retained_body(run_dir, "missing-call") is None

    q = DeliveryQueue(run_dir, conv)
    res = q.post_tool_use_sync(_post_payload(art, conv, 0, "call-rb-1", "truncated"))
    assert res["status"] == "retained"
    assert retained_body(run_dir, "call-rb-1") == payload_bytes

    # Path traversal refused loudly; non-FileNotFoundError OSError propagates by name.
    with pytest.raises(ValueError):
        retained_body(run_dir, "../escape")
    with pytest.raises(ValueError):
        retained_body(run_dir, "sub/dir")
    bad_dir = run_dir / "retained" / "dir-not-file"
    bad_dir.mkdir(parents=True)
    with pytest.raises(IsADirectoryError):
        retained_body(run_dir, "dir-not-file")
    # Ensure injection actually calls agy_result_codec.retained_body.
    assert agy_delivery.retained_body is agy_result_codec.retained_body
