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


@pytest.mark.parametrize("streamed", [False, True])
def test_legacy_latch_revalidates_once_and_old_checkpoint_cannot_repoison(tmp_path, monkeypatch, streamed):
    store, w, path, _, clock = seeded(tmp_path, streamed=streamed)
    consume(store)
    old = legacy_latch(store, path)
    recovered = ObservationStore(store.state_dir, clock=lambda: clock[0])
    recovered._load()
    consume(recovered)
    result = row(recovered, w)
    assert_open_settled(result)
    if streamed:
        assert result["step_unresolved"]
        assert relay_marker(recovered.snapshot(), "ses_test", at_ms=clock[0] + 120_005)
    gen = (path.parent.name, path.stem)
    assert not recovered.native_generations[gen].get("evidence_gap")
    recovered._merge_checkpoint_facts(old)
    recovered._reduce()
    assert_open_settled(row(recovered, w))
    recovered._persist()
    from test_oc_stream_observation import count_native_reads
    opened, reads = count_native_reads(monkeypatch, store.native_root)
    again = ObservationStore(store.state_dir, clock=lambda: clock[0])
    again._load()
    consume(again)
    assert_open_settled(row(again, w))
    assert not again.native_generations[gen].get("evidence_gap")
    assert again.native_files[path]["prefix_digest"] == recovered.native_files[path]["prefix_digest"]
    assert again.native_generations[gen]["revalidated_prefix"] == recovered.native_generations[gen]["revalidated_prefix"]
    # A stale unbound original can still require the existing scoped need
    # recovery. That is not another prefix reconstruction or integrity rehash.
    opened.clear()
    reads.clear()
    consume(again)
    assert not opened and not reads, "ordinary polls do not rehash the revalidated prefix"


@pytest.mark.parametrize("damage", ["replace", "shrink", "rewrite", "gap", "invalid", "identity"])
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


def test_completed_reply_keeps_display_until_step_end_after_prune_and_restart(tmp_path):
    store, w, path, _, clock = seeded(tmp_path, streamed=True)
    consume(store)
    result = row(store, w)
    assert not result["unresolved"] and result["resolved_by"] == "native_provider_return"
    assert relay_marker(store.snapshot(), "ses_test", at_ms=clock[0] + 120_005) is not None
    assert result["step_unresolved"] and result["provider_phase"] == "returned"
    since = result["step_unresolved_since_ms"]
    assert relay_marker(store.snapshot(), "ses_test", at_ms=since + 119_999) is None
    assert relay_marker(store.snapshot(), "ses_test", at_ms=since + 120_000) is not None
    clock[0] += 13 * 3600_000
    store._prune()
    assert not store.transport, "the original unresolved-driven pruning rule is unchanged"
    assert row(store, w)["step_unresolved"]
    store._persist()
    assert json.loads(store.persist_path.read_text())["streams"] == []
    fresh = ObservationStore(store.state_dir, clock=lambda: clock[0])
    fresh._load()
    consume(fresh)
    assert row(fresh, w)["step_unresolved"] and not fresh.recoveries and not fresh.native_obligations
    assert relay_marker(fresh.snapshot(), "ses_test", at_ms=clock[0])
    native_file(store, path.parent.name, path.stem, [
        {**native(w, "step.ended", 6), "observation_seq": 6}], append=True)
    consume(fresh)
    assert not fresh.snapshot()["streams"]
    fresh._persist()
    # An older still-open display checkpoint cannot resurrect the marker.
    again = ObservationStore(store.state_dir, clock=lambda: clock[0])
    again._load()
    consume(again)
    assert not again.snapshot()["streams"]


def test_normal_settlement_and_generation_retirement_clear_passive_display(tmp_path):
    store, w, path, _, clock = seeded(tmp_path, streamed=True)
    consume(store)
    assert relay_marker(store.snapshot(), "ses_test", at_ms=clock[0] + 3_000) is None
    native_file(store, path.parent.name, path.stem, [{
        "type": "observation.generation.retired", "observation_seq": 6,
        "observed_at_ms": clock[0] + 4_000}], append=True)
    consume(store)
    assert not store.step_displays
    assert not row(store, w)["step_unresolved"]


def test_marker_uses_settlement_clock_not_old_tool_reply_age(tmp_path):
    store, w, path, _, clock = seeded(tmp_path, streamed=True)
    consume(store)
    clock[0] += 20 * 60_000
    native_file(store, path.parent.name, path.stem, [
        {**native(w, "tool.success", 6), "observation_seq": 6,
         "created": clock[0], "observed_at_ms": clock[0], "provider_call_id": "call_stall"}], append=True)
    consume(store)
    assert relay_marker(store.snapshot(), "ses_test", at_ms=clock[0] + 2_999) is None
    assert relay_marker(store.snapshot(), "ses_test", at_ms=clock[0] + 120_000) == \
        "⚠ tool-call reply reached proxy 22m ago, turn still open"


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


@pytest.mark.parametrize("live_peer", [False, True], ids=["dead_source", "live_source"])
def test_closed_display_mask_survives_stale_source_then_releases_by_need(tmp_path, live_peer):
    """WO-1: mask a mergeable old display, then release after its positive correction."""
    import stream_observation as observation
    source, witness, path, _, clock = seeded(tmp_path, streamed=True)
    readers = []
    consume(source)
    source.health["worker_state"] = "observing"
    if live_peer:
        source._start_live()
    source._persist()
    old = json.loads(source.persist_path.read_text())
    assert old["native_checkpoint"]["step_displays"]
    if not live_peer:
        old["writer"]["pid"] = 999_999_999
        old["final"] = True
        source.persist_path.write_text(json.dumps(old))
    key = (witness.base["exchange_id"], 1)
    try:
        reader = ObservationStore(source.state_dir, clock=lambda: clock[0])
        readers.append(reader)
        reader._load()
        consume(reader)
        clock[0] += 13 * 3600_000
        native_file(source, path.parent.name, path.stem, [
            {**native(witness, "step.ended", 6), "observation_seq": 6}], append=True)
        consume(reader)
        reader._prune()
        reader._persist()
        assert key in reader.step_display_ends
        assert relay_marker(reader.snapshot(), "ses_test", at_ms=clock[0]) is None
        assert not any(r.get("step_unresolved") for r in reader.snapshot()["streams"])
        reader._merge_checkpoint_facts(old["native_checkpoint"])
        reader._reduce()
        assert not any(r.get("step_unresolved") for r in reader.snapshot()["streams"])

        successor = ObservationStore(source.state_dir, clock=lambda: clock[0])
        readers.append(successor)
        successor._load()
        consume(successor)
        successor._persist()
        assert key in successor.step_display_ends
        assert not any(r.get("step_unresolved") for r in successor.snapshot()["streams"])
        assert relay_marker(successor.snapshot(), "ses_test", at_ms=clock[0]) is None
        assert old["native_checkpoint"]["step_displays"], "the stale source is genuinely still open"

        if live_peer:
            consume(source)
            source._persist()  # the live owner corrects only its own source
        else:
            # The existing lifecycle compactor may correct a dead source, but
            # never an active one. No snapshot is deleted or aged out.
            with successor._state_transaction(exclusive=True):
                snapshots = {p: json.loads(p.read_text()) for p in successor._snapshot_paths()}
                successor._compact_dead_snapshots(snapshots, observation.process_is_alive)
            assert not json.loads(source.persist_path.read_text())["native_checkpoint"]["step_displays"]
        successor._sync_epochs()
        consume(successor)
        successor._persist()
        assert key not in successor.step_display_ends
        assert not json.loads(successor.persist_path.read_text())["native_checkpoint"]["step_display_ends"]

        # A successor imports historical closure carriers, but carries no
        # residue once no disk or live source can still supply the old display.
        again = ObservationStore(source.state_dir, clock=lambda: clock[0])
        readers.append(again)
        again._load()
        consume(again)
        again._persist()
        assert not again.step_display_ends and not again.step_displays
        assert not json.loads(again.persist_path.read_text())["native_checkpoint"]["step_display_ends"]
    finally:
        for reader in readers:
            reader.finish()
        source.finish()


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


def test_closure_mask_waits_for_a_new_durable_source_to_be_read(tmp_path):
    """WO-1: an unread source appearing before the write is not positive absence."""
    import stream_observation as observation
    store, witness, path, _, _ = seeded(tmp_path, streamed=True)
    consume(store)
    store._persist()
    stale = json.loads(store.persist_path.read_text())
    native_file(store, path.parent.name, path.stem, [
        {**native(witness, "step.ended", 6), "observation_seq": 6}], append=True)
    consume(store)
    stale.update(proxy_epoch="unread-source", streams=[], final=True,
        writer={"pid": 999_999_999})
    peer = store.epoch_dir / "unread-source.json"
    peer.write_text(json.dumps(stale))
    key = (witness.base["exchange_id"], 1)
    assert peer not in store.epoch_snapshots
    store._persist()
    assert key in store.step_display_ends
    assert relay_marker(store.snapshot(), "ses_test") is None
    store._sync_epochs()
    with store._state_transaction(exclusive=True):
        snapshots = {p: json.loads(p.read_text()) for p in store._snapshot_paths()}
        store._compact_dead_snapshots(snapshots, observation.process_is_alive)
    store._sync_epochs()
    consume(store)
    store._persist()
    assert key not in store.step_display_ends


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


@pytest.mark.parametrize("code", ["native_file_gap", "native_file_invalid"])
def test_late_legacy_latch_with_positive_byte_loss_stays_qualified(tmp_path, code):
    """L1 control: an existing digest cannot supersede positively reported byte loss."""
    store, witness, path, _, clock = seeded(tmp_path)
    consume(store)
    old = legacy_latch(store, path)
    old["files"][0]["coverage"] = [code]
    store._merge_checkpoint_facts(old)
    consume(store)
    gen = (path.parent.name, path.stem)
    assert store.native_generations[gen].get("evidence_gap")
    assert row(store, witness)["step_phase"] == "unknown"
    store._persist()
    again = ObservationStore(store.state_dir, clock=lambda: clock[0])
    again._load()
    consume(again)
    assert again.native_generations[gen].get("evidence_gap")
    assert row(again, witness)["tools"]["phase"] == "unknown"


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
