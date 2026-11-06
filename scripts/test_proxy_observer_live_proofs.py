"""Positive proofs for live-only admissions must outlive an older empty snapshot."""
from __future__ import annotations

import threading
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
from stream_observation import ObservationStore
from test_oc_stream_observation import exchange, frame, native
from test_proxy_observer_overlap import queue_exchange, read_snapshot, wait_for


def live_row(store, witness):
    key = (witness.base["exchange_id"], witness.cell["proxy_attempt"])
    return next((r for r in store.snapshot()["streams"] if (r["exchange_id"], r["proxy_attempt"]) == key), None)


def test_live_only_resolution_waits_for_exact_source_ack_and_cached_view_cannot_resurrect(tmp_path, monkeypatch):
    source = ObservationStore(tmp_path / "state", native_root=tmp_path / "native").start()
    entered, release = threading.Event(), threading.Event()
    original_tail = source._tail_native
    reader = None
    def blocked_tail():
        entered.set()
        assert release.wait(10)
        original_tail()
    try:
        wait_for(lambda: bool(read_snapshot(source)))
        monkeypatch.setattr(source, "_tail_native", blocked_tail)
        assert entered.wait(5)
        witness = exchange(source, end=False, data=frame("response.completed", response={"id": "resp_live_only"}))
        reader = ObservationStore(source.state_dir, native_root=source.native_root)
        reader._load()
        current = live_row(reader, witness)
        assert current is not None and current["relay_end_at_ms"] is None, "a living original's uncheckpointed admission is observable"
        assert read_snapshot(source)["streams"] == [] and read_snapshot(source)["native_checkpoint"]["needs"] == []
        witness.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
        reader._sync_epochs()
        assert live_row(reader, witness)["unresolved"]
        end = native(witness, "execution.succeeded", 10)
        reader.native_fact(end); reader._reduce(); reader._persist()
        proof = read_snapshot(reader)["resolutions"][0]
        assert proof["requires_source_ack"] is True and proof["event_id"] == end["event_id"]
        reader._sync_epochs()
        assert list(reader.foreign_resolutions.values()) == [proof], "sync must not release a proof against a pre-admission empty snapshot"
        assert not live_row(reader, witness)["unresolved"], "do not let native re-reduction mask a transient resurrection"
        reader._persist()
        assert read_snapshot(reader)["resolutions"] == [proof], "the old empty snapshot predates admission, not an acknowledgement"
        fresh = ObservationStore(source.state_dir, native_root=source.native_root)
        fresh._load()
        assert live_row(fresh, witness)["unresolved"] is False
        assert live_row(fresh, witness)["resolved_by"] == "native_execution_end"
        assert read_snapshot(reader)["streams"] == [], "live projections never become foreign durable ownership"
        fresh.finish()
        # The source really consumes the exact proof and durably acknowledges it.
        source._sync_epochs(); source._reduce(); source._persist()
        assert read_snapshot(source)["streams"] == [] and read_snapshot(source)["acknowledgements"] == [proof]
        # No fresh live read is available at the acknowledgement/proof-release boundary.
        source.live_stopped.set(); source.live_thread.join(5)
        assert not source.live_thread.is_alive()
        source.live_socket.close()
        reader._sync_epochs()
        cached = live_row(reader, witness)
        assert cached is not None and not cached["unresolved"]
        assert "live_observation_unavailable" in cached["coverage"]
        assert reader.foreign_resolutions == {}, "exact original acknowledgement releases the proof before another reduction"
        reader._persist()
        assert read_snapshot(reader)["resolutions"] == [], "only exact original acknowledgement releases the proof"
        assert read_snapshot(reader)["streams"] == []
        again = ObservationStore(source.state_dir, native_root=source.native_root)
        again._load()
        assert again.snapshot()["streams"] == []
        again.finish()
    finally:
        release.set()
        source.finish()
        if reader is not None:
            reader.finish()


def test_live_only_end_after_worker_death_retains_resolution_through_final_snapshot_and_compaction(tmp_path, monkeypatch):
    source = ObservationStore(tmp_path / "state", native_root=tmp_path / "native").start()
    reader = None
    source_finished = False
    def fatal_tail():
        raise RuntimeError("SENTINEL_SECRET_FAILURE_MESSAGE")
    try:
        wait_for(lambda: bool(read_snapshot(source)))
        monkeypatch.setattr(source, "_tail_native", fatal_tail)
        source.worker.join(5)
        assert not source.worker.is_alive() and source.health["worker_state"] == "failed"
        assert read_snapshot(source)["streams"] == []
        witness = queue_exchange(source)
        reader = ObservationStore(source.state_dir, native_root=source.native_root)
        reader._load()
        ending = live_row(reader, witness)
        assert ending is not None and ending["unresolved"], "later physical endings remain available after real worker death"
        reader.native_fact(native(witness, "execution.succeeded", 10)); reader._reduce(); reader._persist()
        proof = read_snapshot(reader)["resolutions"][0]
        assert proof["requires_source_ack"] is True
        reader._sync_epochs()
        assert list(reader.foreign_resolutions.values()) == [proof], "a failed source's empty pre-admission snapshot is not an acknowledgement"
        assert not live_row(reader, witness)["unresolved"]
        reader._persist()
        assert read_snapshot(reader)["resolutions"] == [proof]
        source.finish()
        source_finished = True
        assert read_snapshot(source)["final"] and read_snapshot(source)["streams"][0]["unresolved"]
        reader._sync_epochs(); reader._persist()
        assert reader.snapshot()["streams"] == [] and read_snapshot(reader)["resolutions"] == [proof]
        # Owned fixture: simulate absent process owners, never signal a real PID.
        result = ObservationStore(source.state_dir, native_root=source.native_root).collect_before_restart(process_alive=lambda _: False)
        assert result["warnings"] == []
        assert read_snapshot(source)["streams"] == [] and read_snapshot(source)["acknowledgements"] == [proof]
        assert read_snapshot(reader)["resolutions"] == []
        fresh = ObservationStore(source.state_dir, native_root=source.native_root)
        fresh._load()
        assert fresh.snapshot()["streams"] == []
        fresh.finish()
    finally:
        if not source_finished:
            source.finish()
        if reader is not None:
            reader.finish()
