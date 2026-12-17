"""Content-free prefix recovery and passive open-step visibility; no live services."""
from __future__ import annotations

import copy
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_oc_stream_observation import ObservationStore, exchange, frame, metadata, native, native_file, row
from oc_relay_marker import relay_marker


GAP_CODES = {"native_file_replaced", "native_evidence_unavailable", "native_binding_coverage_gap"}


def seeded(tmp_path, *, streamed=False):
    clock = [1_800_000_000_000]
    store = ObservationStore(tmp_path / "proxy", clock=lambda: clock[0])
    w = exchange(store, data=frame("response.output_item.added", item={
        "type": "function_call", "id": "fc_stall", "call_id": "call_stall"}) +
        frame("response.completed", response={"id": "resp_stall"}))
    facts = [native(w, "step.started", 1),
             native(w, "tool.input.started", 2, provider_call_id="call_stall"),
             native(w, "tool.called", 3, provider_call_id="call_stall"),
             native(w, "tool.success", 4, provider_call_id="call_stall")]
    if streamed:
        facts.append(native(w, "step.streamed", 5))
    path, payload = native_file(store, w.base["native_epoch"], w.base["plugin_generation"],
        [{**fact, "observation_seq": n} for n, fact in enumerate(facts, 1)])
    return store, w, path, payload, clock


def consume(store):
    store._tail_native()
    store._reduce()


def assert_open_settled(result):
    assert result["native_step"] and result["step_phase"] == "open"
    assert result["tools"]["phase"] == "settled"
    assert not GAP_CODES.intersection(result["coverage"])


def legacy_latch(store, path):
    """Reproduce the exact old cursor/latch without relying on the fixed heuristic."""
    store._persist()
    saved = json.loads(store.persist_path.read_text())
    checkpoint = saved["native_checkpoint"]
    checkpoint.pop("step_displays", None)
    checkpoint.pop("step_display_ends", None)
    saved["streams"] = [r for r in store.snapshot()["streams"] if r.get("proxy_epoch") == store.epoch]
    for cursor in checkpoint["files"]:
        cursor.pop("prefix_digest", None)
        cursor.pop("prefix_rebuild", None)
        if cursor["path"] == str(path.relative_to(store.native_root)):
            cursor["coverage"] = ["native_file_replaced"]
    for epoch, generation, state in checkpoint["generations"]:
        state.pop("revalidated_prefix", None)
        state.pop("legacy_gap_identity", None)
        state.pop("evidence_gap_confirmed", None)
        if (epoch, generation) == (path.parent.name, path.stem):
            state["evidence_gap"] = True
    for result in saved["streams"]:
        result.update(native_step=None, native_attempt=None, provider_phase="unknown", step_phase="unknown",
            tools={"phase": "unknown"}, coverage=sorted(GAP_CODES), unresolved=True, resolved_by=None)
        result.pop("step_unresolved", None)
        result.pop("step_unresolved_since_ms", None)
    store.persist_path.write_text(json.dumps(saved))
    return copy.deepcopy(checkpoint)


def test_mtime_only_change_keeps_exact_open_settled_phases(tmp_path):
    store, w, path, payload, _ = seeded(tmp_path)
    consume(store)
    assert_open_settled(row(store, w))
    before = path.stat()
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000))
    assert path.read_bytes() == payload and path.stat().st_ino == before.st_ino
    consume(store)
    assert_open_settled(row(store, w))
    native_file(store, path.parent.name, path.stem, [
        {**native(w, "step.streamed", 5), "observation_seq": 5},
        {**native(w, "step.ended", 6), "observation_seq": 6}], append=True)
    consume(store)
    assert row(store, w)["step_phase"] == "ended"


def test_mixed_tail_fstat_timestamp_is_not_replacement(tmp_path, monkeypatch):
    store, w, path, _, _ = seeded(tmp_path)
    original = os.fstat
    donated = []
    def mixed(fd):
        stat = original(fd)
        if not donated and (stat.st_dev, stat.st_ino) == (path.stat().st_dev, path.stat().st_ino):
            donated.append(True)
            return SimpleNamespace(st_dev=stat.st_dev, st_ino=stat.st_ino, st_size=stat.st_size,
                st_mtime_ns=stat.st_mtime_ns - 1_000_000)
        return stat
    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", mixed)
        consume(store)
    assert donated
    consume(store)
    assert_open_settled(row(store, w))


@pytest.mark.parametrize("damage", ["replace", "shrink"])
def test_confirmed_loss_or_invalid_history_is_not_healed(tmp_path, damage):
    store, w, path, payload, clock = seeded(tmp_path)
    consume(store)
    if damage == "replace":
        replacement = path.with_suffix(".replacement")
        replacement.write_bytes(payload)
        replacement.replace(path)
    elif damage == "shrink":
        path.write_bytes(payload[:payload.index(b"\n") + 1])
    elif damage == "rewrite":
        stat = path.stat()
        path.write_bytes(payload.replace(b"call_stall", b"call_other"))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    else:
        old = legacy_latch(store, path)
        if damage == "gap":
            path.write_bytes(payload.replace(b'"observation_seq": 2', b'"observation_seq": 9'))
        elif damage == "invalid":
            path.write_bytes(payload + b"not-json\n")
        else:
            path.write_bytes(payload.replace(path.stem.encode(), b"0" * len(path.stem)))
        store = ObservationStore(store.state_dir, clock=lambda: clock[0])
        store._load()
    consume(store)
    assert GAP_CODES.intersection(row(store, w)["coverage"])
    store._persist()
    again = ObservationStore(store.state_dir, clock=lambda: clock[0])
    again._load()
    consume(again)
    assert GAP_CODES.intersection(row(again, w)["coverage"])


@pytest.mark.parametrize("count", [16, 64])
def test_closed_display_records_do_not_accumulate_without_stale_sources(tmp_path, count):
    """WO-1: ordinary completed exchanges leave no permanent closure history."""
    clock = [1_800_000_000_000]
    store = ObservationStore(tmp_path / "proxy", clock=lambda: clock[0])
    headers = metadata()
    sequence = 0
    for n in range(count):
        witness = exchange(store, headers, data=frame("response.completed", response={"id": f"resp_{n}"}))
        facts = [
            native(witness, "step.started", sequence + 1, mid=f"msg_{n}", event_id=f"evt_{sequence + 1}"),
            native(witness, "text.ended", sequence + 2, mid=f"msg_{n}", event_id=f"evt_{sequence + 2}", response_id=f"resp_{n}"),
            native(witness, "step.streamed", sequence + 3, mid=f"msg_{n}", event_id=f"evt_{sequence + 3}"),
        ]
        native_file(store, witness.base["native_epoch"], witness.base["plugin_generation"],
            [{**fact, "observation_seq": sequence + i + 1} for i, fact in enumerate(facts)], append=n > 0)
        consume(store)
        assert row(store, witness)["step_unresolved"]
        sequence += 3
        native_file(store, witness.base["native_epoch"], witness.base["plugin_generation"],
            [{**native(witness, "step.ended", sequence + 1, mid=f"msg_{n}",
                       event_id=f"evt_{sequence + 1}"), "observation_seq": sequence + 1}], append=True)
        sequence += 1
        consume(store)
        assert not row(store, witness)["step_unresolved"]
    clock[0] += 13 * 3600_000
    store._prune()
    store._reduce()
    store._persist()
    checkpoint = json.loads(store.persist_path.read_text())["native_checkpoint"]
    assert not store.transport and not store.native_events and not store.step_displays
    assert not store.epoch_snapshots
    assert not checkpoint["step_display_ends"]
    assert not store.step_display_ends


def test_closure_release_waits_for_successful_snapshot_replacement(tmp_path, monkeypatch):
    """WO-1: a failed write must not discard the mask for our old disk snapshot."""
    import stream_observation as observation
    store, witness, path, _, _ = seeded(tmp_path, streamed=True)
    consume(store)
    store._persist()
    native_file(store, path.parent.name, path.stem, [
        {**native(witness, "step.ended", 6), "observation_seq": 6}], append=True)
    consume(store)
    key = (witness.base["exchange_id"], 1)
    def fail_write(*args, **kwargs):
        raise OSError("synthetic snapshot write failure")
    with monkeypatch.context() as patch:
        patch.setattr(observation, "atomic_snapshot_write", fail_write)
        store._persist()
    assert key in store.step_display_ends
    assert json.loads(store.persist_path.read_text())["native_checkpoint"]["step_displays"]
    store._persist()
    assert not store.step_display_ends
    assert not json.loads(store.persist_path.read_text())["native_checkpoint"]["step_displays"]


def test_late_legacy_latch_uses_existing_from_zero_witness_and_survives_restart(tmp_path):
    """L1: the old proxy's late checkpoint cannot poison an already witnessed new file."""
    store, witness, path, payload, clock = seeded(tmp_path)
    consume(store)
    gen = (path.parent.name, path.stem)
    digest = store.native_files[path]["prefix_digest"]
    assert not store.native_generations[gen].get("revalidated_prefix")
    old = legacy_latch(store, path)
    peer = store.epoch_dir / "legacy-peer.json"
    peer.write_text(json.dumps({"schema": 2, "persistence": 3, "proxy_epoch": "legacy-peer",
        "writer": {"pid": 999_999_999}, "final": True, "streams": [], "native_checkpoint": old}))
    store._merge_checkpoint_facts(old)
    consume(store)
    assert_open_settled(row(store, witness))
    assert not store.native_generations[gen].get("evidence_gap")
    assert store.native_generations[gen]["revalidated_prefix"]["prefix_digest"] == digest
    assert store.native_files[path]["offset"] == len(payload)
    store._persist()
    again = ObservationStore(store.state_dir, clock=lambda: clock[0])
    again._load()
    consume(again)
    assert_open_settled(row(again, witness))
    assert not again.native_generations[gen].get("evidence_gap")
    again._merge_checkpoint_facts(old)
    consume(again)
    assert_open_settled(row(again, witness))


def test_cross_epoch_execution_end_clears_pruned_display(tmp_path):
    """L2: execution resolution is session-wide, even after old transport pruning."""
    store, witness, _, _, clock = seeded(tmp_path, streamed=True)
    consume(store)
    clock[0] += 13 * 3600_000
    store._prune()
    store._reduce()
    assert not store.transport and len(store.step_displays) == 1
    assert relay_marker(store.snapshot(), "ses_test", at_ms=clock[0])
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    native_file(store, epoch, generation, [{
        "type": "session.execution.succeeded", "session_id": "ses_test",
        "event_id": "evt_new_execution_end", "created": clock[0],
        "observed_at_ms": clock[0], "observation_seq": 1}])
    consume(store)
    assert store.execution_ends[(None, "ses_test")] == clock[0]
    assert not store.step_displays
    assert not any(r.get("step_unresolved") for r in store.snapshot()["streams"])
    assert relay_marker(store.snapshot(), "ses_test", at_ms=clock[0]) is None
