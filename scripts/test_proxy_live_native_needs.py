"""Live-only needs participate in native coverage before EOF certification/collection.

These schedules deliberately use a genuinely failed original worker, private IPC,
real native files and the lifecycle collector; no live service or process signal.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
import stream_observation as observation
from stream_observation import ObservationStore
from test_oc_stream_observation import count_native_reads, native, native_file
from test_proxy_observer_live_proofs import live_row
from test_proxy_observer_overlap import queue_exchange, read_snapshot

DAY = 24 * 3600_000
NOW = 1_796_601_600_000  # synthetic 2026-12-07, outside the evidence-night pin


@pytest.mark.parametrize("schedule", ["live_before_durable", "durable_before_birth", "known_to_checkpoint_carrier"])
def test_live_need_birth_recovers_execution_end_before_certification(tmp_path, monkeypatch, schedule):
    """C-sync -> A-admit/end/native-end -> C-final-tail -> B-birth/live discovery.

    The controls move one discovery boundary: A final before B birth, or C knows
    A before its final tail. Neither changes native facts or fakes a resolution.
    """
    state, native_root = tmp_path / "state", tmp_path / "native"
    source = ObservationStore(state, native_root=native_root)

    def failed_native_reader():
        raise RuntimeError()

    monkeypatch.setattr(source, "_tail_native", failed_native_reader)
    source.start(); source.worker.join(5)
    assert not source.worker.is_alive() and source.health["worker_state"] == "failed"
    assert read_snapshot(source)["streams"] == []
    carrier = ObservationStore(state, native_root=native_root)
    reader = successor = None
    try:
        carrier._load()  # discovery barrier: no A admission yet
        witness = queue_exchange(source, session="ses_live_birth_need")
        assert source.jobs.qsize() == 0
        end = {**native(witness, "execution.succeeded", 10), "observation_seq": 1,
               "created": witness.base["started_at_ms"] + 1000}
        path, raw = native_file(source, witness.base["native_epoch"], witness.base["plugin_generation"], [end])
        if schedule == "known_to_checkpoint_carrier":
            carrier._sync_epochs()
        carrier._tail_native(); carrier._reduce(); carrier._persist(final=True)
        checkpoint = read_snapshot(carrier)["native_checkpoint"]
        assert checkpoint["files"][0]["offset"] == path.stat().st_size
        assert read_snapshot(source)["streams"] == []
        if schedule != "known_to_checkpoint_carrier":
            assert checkpoint["events"] == [], "unrelated EOF carries no A witness"
        if schedule == "durable_before_birth":
            source.finish()
        opened, reads = count_native_reads(monkeypatch, native_root)
        reader = ObservationStore(state, native_root=native_root)
        reader._load()
        birth_cursor = reader.native_files[path]["offset"]
        reader._tail_native(); reader._reduce(); reader._persist()
        first = live_row(reader, witness)
        first_snapshot = read_snapshot(reader)
        source.finish()
        reader._sync_epochs(); reader._tail_native(); reader._reduce(); reader._persist()
        final = live_row(reader, witness)
        successor = ObservationStore(state, native_root=native_root)
        successor._load(); successor._tail_native(); successor._reduce()
        after_reload = live_row(successor, witness)
        assert first is None or not first["unresolved"], "live-only birth must recover the skipped positive execution end"
        assert final is None or not final["unresolved"]
        assert after_reload is None or not after_reload["unresolved"]
        proofs = first_snapshot["resolutions"] + read_snapshot(carrier)["resolutions"]
        proof = next(p for p in proofs if p["exchange_id"] == witness.base["exchange_id"])
        assert proof["resolved_by"] == "native_execution_end" and proof["event_id"] == end["event_id"]
        assert proof["session_id"] == end["session_id"] and proof["created"] == end["created"]
        assert first_snapshot["streams"] == [], "reader never re-owns the original's durable row"
        if first is not None:
            assert first["native_step"] is None and first["native_attempt"] is None
            assert first["provider_phase"] == first["step_phase"] == "unknown"
        if schedule == "known_to_checkpoint_carrier":
            assert birth_cursor == len(raw) and opened == [] and reads == [], "a carried positive proof needs no native reread"
        else:
            assert birth_cursor == len(raw) and opened == [path] and sum(n for _, n in reads) == len(raw)
            assert not first_snapshot["native_checkpoint"].get("recovering"), "actual scoped recovery, not an unrelated EOF, completed the need"
    finally:
        source.finish(); carrier.finish()
        if reader is not None:
            reader.finish()
        if successor is not None:
            successor.finish()


def test_recovered_live_need_survives_prune_certification_collection_and_reload(tmp_path, monkeypatch):
    """B consumes/prunes the end during real IPC failure, then learns A's need."""
    when = [NOW - 20 * DAY - 1000]
    state, native_root = tmp_path / "state", tmp_path / "native"
    source = ObservationStore(state, native_root=native_root, clock=lambda: when[0])

    def fail_native_reader():
        raise RuntimeError()

    monkeypatch.setattr(source, "_tail_native", fail_native_reader)
    source.start(); source.worker.join(5)
    assert not source.worker.is_alive() and source.health["worker_state"] == "failed"
    reader = ObservationStore(state, native_root=native_root, clock=lambda: when[0])
    successor = collector = None
    try:
        reader._load()  # endpoint known, admission not yet visible
        witness = queue_exchange(source, session="ses_live_retained_need")
        epoch, generation = witness.base["native_epoch"], witness.base["plugin_generation"]
        writer_pid = 9_999_999  # only the injected process_alive predicate consumes it
        header = {"type": "observation.generation.started", "observation_seq": 1,
                  "pid": writer_pid, "observed_at_ms": NOW - 20 * DAY - 2000}
        end = {**native(witness, "execution.succeeded", 10), "observation_seq": 2,
               "created": witness.base["started_at_ms"] + 1000, "observed_at_ms": NOW - 20 * DAY}
        path, raw = native_file(source, epoch, generation, [header, end])
        os.utime(path, ns=((NOW - 20 * DAY) * 1_000_000,) * 2)
        original_address = observation.live_observation_address
        with monkeypatch.context() as unavailable:
            unavailable.setattr(observation, "live_observation_address",
                lambda directory, epoch: original_address(directory, epoch) + "/absent")
            reader._sync_epochs()
            assert "live_observation_unavailable" in reader.health["coverage"]
            assert live_row(reader, witness) is None
            reader._tail_native(); reader._reduce()
            assert len(reader.native_events) == 1 and reader.execution_witnesses
            reader._persist()
            when[0] += 2 * 3600_000
            reader._sync_epochs(); reader._prune()
            assert reader.native_events == {} and reader.native_files[path]["offset"] == len(raw)
        opened, reads = count_native_reads(monkeypatch, native_root)
        reader._sync_epochs()  # the real original endpoint recovers
        assert live_row(reader, witness)["unresolved"]
        recovered_cursor = reader.native_files[path]["offset"]
        reader._tail_native(); reader._reduce(); reader._persist()
        recovered = live_row(reader, witness)
        recovery_opened, recovery_bytes = opened[:], sum(n for _, n in reads)
        proof_snapshot = read_snapshot(reader)
        source.finish()
        assert read_snapshot(source)["final"] and read_snapshot(source)["streams"][0]["unresolved"]
        reader._sync_epochs(); reader._tail_native(); reader._reduce(); reader._persist()
        before_collection = live_row(reader, witness)
        when[0] = NOW
        collector = ObservationStore(state, native_root=native_root, clock=lambda: when[0])
        result = collector.collect_before_restart(process_alive=lambda pid: pid == os.getpid())
        reader._tail_native(); reader._reduce(); reader._prune(); reader._persist()
        successor = ObservationStore(state, native_root=native_root, clock=lambda: when[0])
        successor._load(); successor._tail_native(); successor._reduce()
        after_reload = live_row(successor, witness)
        assert recovered is not None and not recovered["unresolved"], "IPC recovery must recover the pruned positive end before EOF certification"
        assert recovered_cursor == len(raw) and recovery_opened == [path]
        assert recovery_bytes == len(raw.splitlines(keepends=True)[1]), "the existing byte index rereads only the exact session witness"
        assert opened == [path, path], "one recovery read plus the real collector's ownership-header read"
        proof = proof_snapshot["resolutions"][0]
        assert proof["requires_source_ack"] and proof["event_id"] == end["event_id"]
        assert proof["resolved_by"] == "native_execution_end" and proof["created"] == end["created"]
        assert proof_snapshot["streams"] == []
        assert proof_snapshot["native_checkpoint"]["files"][0]["offset"] == len(raw)
        assert before_collection is None or not before_collection["unresolved"]
        assert result["deleted_epochs"] == result["deleted_files"] == 1 and result["warnings"] == []
        assert not path.exists(), "permanent raw retention is not the repair"
        assert after_reload is None or not after_reload["unresolved"], "actual positive proof must survive eligible raw collection"
        assert read_snapshot(reader)["resolutions"] == [proof], "failed original has not acknowledged this exact proof"
    finally:
        source.finish(); reader.finish()
        if collector is not None:
            collector.finish()
        if successor is not None:
            successor.finish()


@pytest.mark.parametrize("discover_first", [False, True], ids=["collect_before_discovery", "discover_first_control"])
def test_collection_certifies_newly_final_original_need_not_unrelated_eof(tmp_path, monkeypatch, discover_first):
    """WO-F2: failed A finalizes AFTER B consumed/pruned an unrelated EOF.

    Collection first must defer until that same raw file's needed end is recovered
    and certified. The control changes only discovery order. Both eventually
    delete the eligible raw epoch and preserve the exact positive result/authority.
    """
    when = [NOW - 20 * DAY - 1000]
    state, root = tmp_path / "state", tmp_path / "native"
    source = ObservationStore(state, native_root=root, clock=lambda: when[0])

    def fail_reader():
        raise RuntimeError()

    monkeypatch.setattr(source, "_tail_native", fail_reader)
    source.start(); source.worker.join(5)
    assert not source.worker.is_alive() and source.health["worker_state"] == "failed"
    reader = ObservationStore(state, native_root=root, clock=lambda: when[0])
    reader.health = {**reader.health, "worker_state": "observing"}
    stores = [source, reader]
    try:
        reader._load()
        witness = queue_exchange(source, session="ses_collect_final_need")
        key = (witness.base["exchange_id"], 1)
        header = {"type": "observation.generation.started", "observation_seq": 1,
                  "pid": 9_999_999, "observed_at_ms": NOW - 20 * DAY - 2000}
        end = {**native(witness, "execution.succeeded", 10), "observation_seq": 2,
               "created": witness.base["started_at_ms"] + 1000, "observed_at_ms": NOW - 20 * DAY}
        path, raw = native_file(source, witness.base["native_epoch"], witness.base["plugin_generation"], [header, end])
        os.utime(path, ns=((NOW - 20 * DAY) * 1_000_000,) * 2)
        address = observation.live_observation_address
        with monkeypatch.context() as outage:
            outage.setattr(observation, "live_observation_address", lambda directory, epoch: address(directory, epoch) + "/absent")
            reader._sync_epochs()
            assert "live_observation_unavailable" in reader.health["coverage"]
            assert live_row(reader, witness) is None
            reader._tail_native(); reader._reduce(); reader._persist()
            assert reader.execution_witnesses
            when[0] += 2 * 3600_000
            reader._prune(); reader._persist()
            checkpoint = read_snapshot(reader)["native_checkpoint"]
            assert reader.native_events == {} and checkpoint["events"] == [] and checkpoint["needs"] == []
            assert checkpoint["files"][0]["offset"] == len(raw)
        source.finish()
        assert read_snapshot(source)["final"] and read_snapshot(source)["streams"][0]["unresolved"]
        assert read_snapshot(source)["native_checkpoint"]["files"] == [], "failed finish cannot invent native progress"
        if discover_first:
            reader._sync_epochs(); reader._tail_native(); reader._reduce(); reader._persist()
        when[0] = NOW
        collector = ObservationStore(state, native_root=root, clock=lambda: when[0])
        stores.append(collector)
        result = collector.collect_before_restart(process_alive=lambda pid: pid == os.getpid())
        if not discover_first:
            assert result["deleted_epochs"] == 0 and path.exists(), "an unrelated EOF cannot discard the sole needed execution end"
            assert result["warnings"] == ["native_retention_checkpoint_incomplete"]
        else:
            assert result["deleted_epochs"] == 1 and not path.exists()
        reader._sync_epochs(); reader._tail_native(); reader._reduce(); reader._persist()
        proof = next(p for p in read_snapshot(reader)["resolutions"] if (p["exchange_id"], p["proxy_attempt"]) == key)
        assert proof["resolved_by"] == "native_execution_end" and proof["event_id"] == end["event_id"]
        assert proof["native_epoch"] == end["native_epoch"] and proof["plugin_generation"] == end["plugin_generation"]
        assert proof["session_id"] == end["session_id"] and proof["created"] == end["created"]
        assert observation.resolution_applies(proof, read_snapshot(source)["streams"][0])
        assert not observation.resolution_applies({**proof, "created": witness.base["started_at_ms"]}, read_snapshot(source)["streams"][0])
        assert not observation.resolution_applies({**proof, "session_id": "ses_other"}, read_snapshot(source)["streams"][0])
        assert read_snapshot(reader)["streams"] == [], "reader never owns A's original row"
        before = ObservationStore(state, native_root=root, clock=lambda: when[0])
        stores.append(before)
        before._load(); before._tail_native(); before._reduce()
        assert live_row(before, witness) is None
        assert read_snapshot(reader)["resolutions"] == [proof], "sole exact proof stays until its original authority applies it"
        if not discover_first:
            second = collector.collect_before_restart(process_alive=lambda pid: pid == os.getpid())
            assert second["deleted_epochs"] == second["deleted_files"] == 1 and second["warnings"] == []
            assert not path.exists(), "the same candidate must become collectable after recovery, not permanent raw retention"
        # Model the now absent original process only through the collector's
        # ownership injection; do not signal a real process or edit its snapshot.
        collector.collect_before_restart(process_alive=lambda pid: False)
        assert read_snapshot(source)["streams"] == [], "exact proof durably corrects the original authority before carrier release"
        assert read_snapshot(reader)["resolutions"] == []
        again = ObservationStore(state, native_root=root, clock=lambda: when[0])
        stores.append(again)
        again._load(); again._tail_native(); again._reduce()
        assert live_row(again, witness) is None and not path.exists()
    finally:
        for store in stores:
            store.finish()
