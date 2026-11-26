"""Content-free prefix recovery and passive open-step visibility; no live services."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_oc_stream_observation import ObservationStore, exchange, frame, native, native_file, row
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
