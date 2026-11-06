"""Independent serving epochs, exact native continuity and durable non-resurrection.

All transports and lifecycle owners are private fixtures, never live services.
Test wait bounds diagnose a broken schedule; production drain/final-flush has none.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
import time
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
import stream_observation as observation
from stream_observation import ObservationStore
from test_oc_stream_observation import exchange, frame, metadata, native, native_file, row, count_native_reads


def wait_for(predicate, message="fixture barrier", timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError(message)


def read_snapshot(store):
    try:
        return json.loads(store.persist_path.read_text())
    except (OSError, ValueError):
        return {}


def own_ids(store):
    return {r["exchange_id"] for r in read_snapshot(store).get("streams", [])}


def queue_exchange(store, *, session="ses_fixture", headers=None, data=None):
    w = store.open_exchange(headers=headers or metadata(), session=session, route="openai", model="m",
        original_body=b"{}", started_at_ms=store.clock(), path="/openai/v1/responses")
    w.attempt(1); w.response(200, [("content-type", "text/event-stream")])
    if data:
        w.chunk(data, True)
    w.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
    return w


def finish_all(stores):
    for store in stores:
        store.stop()
    for store in stores:
        store.finish()


def test_all_serving_epochs_persist_independently_and_publish_the_union(tmp_path):
    stores = [ObservationStore(tmp_path / "state").start() for _ in range(3)]
    try:
        for store in stores:
            wait_for(lambda: store.health["worker_state"] == "observing", "a successor must not wait for an old drain")
        witnesses = [queue_exchange(store, session=f"ses_epoch_{i}") for i, store in enumerate(stores)]
        for store, w in zip(stores, witnesses):
            wait_for(lambda: own_ids(store) == {w.base["exchange_id"]})
        expected = {w.base["exchange_id"] for w in witnesses}
        for store in stores:
            wait_for(lambda: {r["exchange_id"] for r in store.snapshot()["streams"]} == expected)
            assert read_snapshot(store)["writer"]["pid"] == os.getpid()
            assert read_snapshot(store)["persistence"] == 3
        assert len({store.persist_path for store in stores}) == 3
        assert not (tmp_path / "state/stream-unresolved.json").exists(), "new epochs never clobber the legacy authority"
    finally:
        finish_all(stores)
    assert not list((tmp_path / "state").rglob("*.tmp"))
    assert all(read_snapshot(store)["final"] for store in stores)


def test_closed_successor_only_native_step_is_not_lost_to_predecessors_later_eof(tmp_path, monkeypatch):
    """The transferred native_gap_repro schedule, with B held before its real _load."""
    old = ObservationStore(tmp_path / "state")
    headers = metadata()
    epoch, generation = headers["x-oc-observe-native-epoch"], headers["x-oc-observe-plugin-generation"]
    path, _ = native_file(old, epoch, generation, [{"type": "observation.generation.started", "observation_seq": 1}])
    old.start()
    new = None
    entered, release = threading.Event(), threading.Event()
    try:
        wait_for(lambda: read_snapshot(old).get("native_checkpoint", {}).get("files"))
        assert read_snapshot(old)["native_checkpoint"]["files"][0]["seq"] == 1
        # Freeze A's foreign read at the pre-B union, then let its native tail
        # and durable EOF advance. Birth publication/live visibility would now
        # let A discover B and retain/rescue its witnesses, masking this separate
        # birth-cursor regression. The barrier models A-sync -> B-birth/relay ->
        # A-tail/persist, not a source that already knows B's obligation.
        discovery_frozen = threading.Event()
        def freeze_old_discovery():
            discovery_frozen.set()
        monkeypatch.setattr(old, "_sync_epochs", freeze_old_discovery)
        assert discovery_frozen.wait(5)
        # Birth freezes the old seq-1 checkpoint inode before B serves.
        new = ObservationStore(tmp_path / "state")
        original_load = new._load
        def delayed_load():
            entered.set()
            assert release.wait(10)
            original_load()
        monkeypatch.setattr(new, "_load", delayed_load)
        new.start(); assert entered.wait(5)
        w = queue_exchange(new, session="ses_b_only", headers=headers,
            data=frame("response.completed", response={"id": "resp_b_only"}))
        facts = [native(w, "step.started", 1, mid="msg_b_only"),
                 native(w, "reasoning.started", 2, mid="msg_b_only", response_id="resp_b_only"),
                 native(w, "step.streamed", 3, mid="msg_b_only"), native(w, "step.ended", 4, mid="msg_b_only")]
        native_file(old, epoch, generation, [{**fact, "observation_seq": n} for n, fact in enumerate(facts, 2)], append=True)
        wait_for(lambda: read_snapshot(old).get("native_checkpoint", {}).get("files", [{}])[0].get("seq") == 5)
        assert read_snapshot(old)["native_checkpoint"]["events"] == [], "A correctly has no need for B's closed step"
        # Retire A before B loads, still at its pre-B discovery frontier: no
        # surviving predecessor can republish/rescue B's closed witnesses.
        old.finish()
        assert not old.worker.is_alive()
        release.set()
        wait_for(lambda: new.health["worker_state"] == "observing" and bool(new.enrichment))
        wait_for(lambda: row(new, w)["native_step"] is not None, "B must consume its own four positive witnesses")
        result = row(new, w)
        assert result["native_step"]["assistant_message_id"] == "msg_b_only"
        assert result["native_attempt"]["start_event_id"] == "evt_1"
        assert result["provider_phase"] == "returned" and not result["unresolved"]
        assert result["semantic"]["terminal_type"] == "response.completed"
        assert new.native_files[path]["seq"] == 5 and len(new.native_events) == 4
        assert not old.worker.is_alive(), "B recovers its own facts without a surviving predecessor rescuing it"
    finally:
        release.set(); finish_all([store for store in (old, new) if store is not None])


def foreign_closed_schedule(tmp_path):
    now = 1_800_000_000_000
    a = ObservationStore(tmp_path / "state", clock=lambda: now + 2 * 3600_000)
    a._load()  # A's read transaction precedes B's first durable row.
    b = ObservationStore(tmp_path / "state", clock=lambda: now)
    w = exchange(b, session="ses_foreign_closed", data=frame("response.completed", response={"id": "resp_foreign_closed"}))
    path, _ = native_file(b, w.base["native_epoch"], w.base["plugin_generation"], [
        {**native(w, "step.started", 1), "observation_seq": 1},
        {**native(w, "reasoning.started", 2, response_id="resp_foreign_closed"), "observation_seq": 2}])
    b._tail_native(); b._reduce()
    # B's actual bound/open snapshot stops at seq 2. Its native end is not read
    # by B yet; A can observe it before A next discovers B's durable obligation.
    _, suffix = native_file(b, w.base["native_epoch"], w.base["plugin_generation"], [
        {**native(w, "step.streamed", 3), "observation_seq": 3},
        {**native(w, "step.ended", 4), "observation_seq": 4}], append=True)
    a._tail_native(); a._reduce(); a._prune(); a._persist()
    assert a.native_events == {} and read_snapshot(a)["native_checkpoint"]["events"] == []
    b._persist()
    assert own_ids(b) == {w.base["exchange_id"]}
    return a, b, w, path, suffix


def test_birth_cursor_requires_witness_coverage_for_every_inherited_obligation(tmp_path, monkeypatch):
    a, b, w, path, suffix = foreign_closed_schedule(tmp_path)
    opened, reads = count_native_reads(monkeypatch, a.native_root)
    c = ObservationStore(a.state_dir, native_root=a.native_root, clock=a.clock)
    c._load()
    assert c.native_files[path]["seq"] == 4, "foreign recovery does not rewind the primary tail"
    c._persist()
    assert not read_snapshot(c)["native_checkpoint"]["needs"]
    assert read_snapshot(c)["native_checkpoint"]["recovering"], "unrelated EOF is not a needed-witness certificate"
    c._tail_native(); c._reduce(); c._persist()
    assert opened == [path] and sum(size for _, size in reads) == len(suffix)
    assert c.snapshot()["streams"] == []
    assert read_snapshot(c)["resolutions"][0]["resolved_by"] == "native_provider_return"
    fresh = ObservationStore(a.state_dir, native_root=a.native_root); fresh._load()
    assert fresh.snapshot()["streams"] == []


def test_late_foreign_obligation_recovers_only_its_uncovered_suffix_without_primary_rewind(tmp_path, monkeypatch):
    a, b, _, path, suffix = foreign_closed_schedule(tmp_path)
    opened, reads = count_native_reads(monkeypatch, a.native_root)
    assert a.native_files[path]["seq"] == 4 and a.native_events == {}
    a._sync_epochs()
    assert a.native_files[path]["seq"] == 4, "a new obligation does not rewind the primary tail"
    a._tail_native(); a._reduce(); a._persist()
    assert opened == [path] and sum(size for _, size in reads) == len(suffix)
    assert a.snapshot()["streams"] == [] and read_snapshot(a)["resolutions"]


def test_newer_consumer_certificate_avoids_replaying_an_old_unresolved_authoritys_history(tmp_path, monkeypatch):
    now = 1_800_000_000_000
    b = ObservationStore(tmp_path / "state", clock=lambda: now)
    w = exchange(b, data=frame("response.completed"))
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    path, _ = native_file(b, epoch, generation, [{"type": "observation.generation.started", "observation_seq": 1}])
    b._tail_native(); b._persist()
    a = ObservationStore(b.state_dir, native_root=b.native_root, clock=b.clock); a._load()
    facts = [{"type": "session.execution.succeeded", "event_id": f"evt_history_{i}", "session_id": "ses_other",
              "created": now + i, "observed_at_ms": now + i, "observation_seq": i + 1} for i in range(1, 2001)]
    native_file(a, epoch, generation, facts, append=True)
    a._tail_native(); a._reduce(); a._persist()
    assert any(need["exchange_id"] == w.base["exchange_id"] for need in read_snapshot(a)["native_checkpoint"]["needs"])
    opened, reads = count_native_reads(monkeypatch, a.native_root)
    c = ObservationStore(a.state_dir, native_root=a.native_root, clock=a.clock); c._load(); c._tail_native()
    assert c.native_files[path]["seq"] == 2001 and not opened and not reads
    assert c.snapshot()["streams"][0]["unresolved"], "a current coverage certificate is not a resolution"


def test_pending_foreign_need_retains_native_witnesses_without_inventing_an_ending(tmp_path):
    now = 1_800_000_000_000
    a = ObservationStore(tmp_path / "state", clock=lambda: now)
    w = exchange(a, end=False, data=frame("response.completed", response={"id": "resp_pending"}))
    a.native_fact(native(w, "step.started", 1))
    a.native_fact(native(w, "reasoning.started", 2, response_id="resp_pending"))
    a.health = {**a.health, "worker_state": "observing"}
    a._reduce(); a._persist()
    b = ObservationStore(a.state_dir, native_root=a.native_root, clock=lambda: now + 2 * 3600_000)
    b._load(); b._reduce(); b._prune(); b._persist()
    assert b.snapshot()["streams"] == [] and len(b.native_events) == 2
    assert (w.base["exchange_id"], 1) in b.pending_native_needs
    assert read_snapshot(b)["native_checkpoint"]["needs"][0]["pending"] is True


def test_fifo_stop_waits_past_five_seconds_then_finally_persists_all_queued_usage(tmp_path, monkeypatch):
    store = ObservationStore(tmp_path / "state")
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = store._consume
    def gated(kind, value):
        if kind == "request":
            entered.set()
            assert release.wait(15)
        original(kind, value)
    monkeypatch.setattr(store, "_consume", gated)
    store.start()
    payload = frame("response.completed", response={"id": "resp_fifo", "usage": {"input_tokens": 11, "output_tokens": 5}})
    w = queue_exchange(store, data=payload)
    assert entered.wait(5)
    def retire():
        store.finish(); finished.set()
    thread = threading.Thread(target=retire)
    thread.start()
    try:
        assert not finished.wait(5.2), "an arbitrary five-second join is not final persistence"
        assert store.worker.is_alive()
        release.set(); assert finished.wait(5)
        data = read_snapshot(store)
        assert data["final"] and len(data["streams"]) == 1
        saved = data["streams"][0]
        assert saved["exchange_id"] == w.base["exchange_id"] and saved["unresolved"]
        assert saved["semantic"]["terminal_type"] == "response.completed" and saved["semantic"]["usage"] == {"input_tokens": 11, "output_tokens": 5}
        usage = [json.loads(line) for line in (store.usage_dir / "openai-usage.jsonl").read_text().splitlines()]
        assert len(usage) == 1 and usage[0]["exchange_id"] == w.base["exchange_id"]
    finally:
        release.set(); thread.join(5); store.finish()


def test_final_native_tail_after_fifo_stop_observes_late_positive_end(tmp_path, monkeypatch):
    store = ObservationStore(tmp_path / "state")
    entered, release = threading.Event(), threading.Event()
    original = store._consume
    original_tail = store._tail_native
    def final_only_tail():
        # Keep the late native facts behind every ordinary tick while the stop
        # sentinel is still queued. Only the final post-sentinel tail can see them.
        if store.stop_event.is_set() and not store.jobs.empty():
            return
        original_tail()
    def gated(kind, value):
        if kind == "request":
            entered.set(); assert release.wait(5)
        original(kind, value)
    monkeypatch.setattr(store, "_consume", gated)
    monkeypatch.setattr(store, "_tail_native", final_only_tail)
    store.start()
    w = queue_exchange(store, data=frame("response.completed", response={"id": "resp_final"}))
    assert entered.wait(5); store.stop()
    path, _ = native_file(store, w.base["native_epoch"], w.base["plugin_generation"], [
        {**native(w, "step.started", 1), "observation_seq": 1},
        {**native(w, "step.ended", 2, response_id="resp_final"), "observation_seq": 2}])
    release.set(); store.finish()
    assert not row(store, w)["unresolved"] and row(store, w)["provider_phase"] == "returned"
    data = read_snapshot(store)
    assert data["final"] and data["streams"] == []
    assert next(item for item in data["native_checkpoint"]["files"] if item["path"].endswith(path.name))["offset"] == path.stat().st_size


def resolved_foreign_pair(tmp_path):
    a = ObservationStore(tmp_path / "state")
    w = exchange(a, session="ses_target", data=frame("response.completed"))
    a._persist()
    b = ObservationStore(tmp_path / "state"); b._load()
    stale = dict(b.retained)
    end = {**native(w, "execution.succeeded", 10), "native_epoch": str(uuid.uuid4()), "created": w.base["started_at_ms"] + 10}
    b.native_fact(end); b._reduce(); b._persist()
    return a, b, w, stale, end


def test_positive_foreign_resolution_survives_stale_owner_and_adoption_then_ack(tmp_path):
    a, b, w, stale, end = resolved_foreign_pair(tmp_path)
    key = (w.base["exchange_id"], 1)
    proof = read_snapshot(b)["resolutions"][0]
    assert proof["event_id"] == end["event_id"] and proof["native_epoch"] == end["native_epoch"]
    assert read_snapshot(b)["streams"] == [], "B carries a proof, not a re-owned copy of A's row"
    a._persist()  # A has not consumed B's proof and remains a genuinely stale live source.
    c = ObservationStore(tmp_path / "state"); c._load()
    assert c.snapshot()["streams"] == []
    c.retained = stale; c._persist()  # deliberate stale in-memory adoption cannot become durable ownership
    assert read_snapshot(c)["streams"] == []
    a._sync_epochs(); a._reduce(); a._persist()
    assert own_ids(a) == set() and not row(a, w)["unresolved"]
    b._sync_epochs(); b._persist()
    assert read_snapshot(b)["resolutions"] == [], "only a complete source acknowledgement releases the proof"
    # Even a later native re-reduction of the still-visible physical history
    # cannot undo the actual execution-end resolution acknowledged by A.
    a.native_fact({**native(w, "step.started", 1), "event_id": "evt_later"}); a._reduce(); a._persist()
    assert not row(a, w)["unresolved"] and key in a.settled
    d = ObservationStore(tmp_path / "state"); d._load()
    assert d.snapshot()["streams"] == []


def test_dead_snapshot_compaction_acknowledges_before_dropping_resolution_proof(tmp_path, monkeypatch):
    a, b, w, _, _ = resolved_foreign_pair(tmp_path)
    a.native_root.mkdir(parents=True, exist_ok=True)
    original = observation.atomic_snapshot_write
    def fail_carrier(path, temp, text):
        if path == b.persist_path and ".compact-" in temp.name:
            raise OSError("injected crash boundary after target acknowledgement")
        return original(path, temp, text)
    monkeypatch.setattr(observation, "atomic_snapshot_write", fail_carrier)
    result = ObservationStore(a.state_dir, native_root=a.native_root).collect_before_restart(process_alive=lambda _: False)
    assert "native_retention_unavailable" in result["warnings"]
    assert read_snapshot(a)["streams"] == [] and read_snapshot(b)["resolutions"], "target is durable BEFORE the sole proof can disappear"
    c = ObservationStore(a.state_dir, native_root=a.native_root); c._load()
    assert c.snapshot()["streams"] == []
    monkeypatch.setattr(observation, "atomic_snapshot_write", original)
    result = ObservationStore(a.state_dir, native_root=a.native_root).collect_before_restart(process_alive=lambda _: False)
    assert result["warnings"] == [] and read_snapshot(b)["resolutions"] == []
    assert a.persist_path.exists() and read_snapshot(a)["streams"] == [], "empty acknowledgement authority is kept"
    fresh = ObservationStore(a.state_dir, native_root=a.native_root); fresh._load()
    assert fresh.snapshot()["streams"] == []


def test_compaction_does_not_rewrite_an_active_epoch(tmp_path):
    a, b, _, _, _ = resolved_foreign_pair(tmp_path)
    a.native_root.mkdir(parents=True, exist_ok=True)
    before = {store.persist_path: store.persist_path.read_bytes() for store in (a, b)}
    result = ObservationStore(a.state_dir, native_root=a.native_root).collect_before_restart(process_alive=lambda _: True)
    assert result["compacted_snapshots"] == 0
    assert all(path.read_bytes() == contents for path, contents in before.items())


@pytest.mark.parametrize("fault", ["wrong_session", "not_later", "not_an_end", "missing_event_id"])
def test_resolution_carrier_cannot_replace_positive_identity_and_end_evidence(tmp_path, fault):
    a, b, w, _, _ = resolved_foreign_pair(tmp_path)
    data = read_snapshot(b)
    proof = data["resolutions"][0]
    if fault == "wrong_session":
        proof["session_id"] = "ses_other"
    elif fault == "not_later":
        proof["created"] = w.base["started_at_ms"]
    elif fault == "not_an_end":
        proof["type"] = "session.step.started"
    else:
        proof.pop("event_id")
    b.persist_path.write_text(json.dumps(data))
    fresh = ObservationStore(a.state_dir); fresh._load()
    assert len(fresh.snapshot()["streams"]) == 1 and fresh.snapshot()["streams"][0]["unresolved"]
    a.native_root.mkdir(parents=True, exist_ok=True)
    ObservationStore(a.state_dir, native_root=a.native_root).collect_before_restart(process_alive=lambda _: False)
    assert own_ids(a) == {w.base["exchange_id"]}, "neither union nor compaction may infer the missing resolution"


def test_coherent_reader_cannot_straddle_owner_ack_and_resolution_proof_release(tmp_path, monkeypatch):
    a, b, _, _, _ = resolved_foreign_pair(tmp_path)
    c = ObservationStore(a.state_dir)
    read_old, release, writer_attempt, writer_done = (threading.Event() for _ in range(4))
    original_read = Path.read_text
    def gated_read(path, *args, **kwargs):
        text = original_read(path, *args, **kwargs)
        if path == a.persist_path and threading.current_thread().name == "coherent-reader":
            read_old.set(); assert release.wait(5)
        return text
    monkeypatch.setattr(Path, "read_text", gated_read)
    reader = threading.Thread(target=c._sync_epochs, name="coherent-reader")
    original_write = a._write_snapshot
    def observed_write(payload):
        writer_attempt.set(); original_write(payload)
    monkeypatch.setattr(a, "_write_snapshot", observed_write)
    def acknowledge():
        a._sync_epochs(); a._reduce(); a._persist(); writer_done.set()
    reader.start(); assert read_old.wait(5)
    writer = threading.Thread(target=acknowledge)
    writer.start()
    try:
        assert writer_attempt.wait(5)
        assert not writer_done.wait(.05), "the read union still owns its short SH transaction"
        release.set(); reader.join(5); writer.join(5)
        assert not reader.is_alive() and writer_done.is_set() and c.snapshot()["streams"] == []
        b._sync_epochs(); b._persist()
        assert read_snapshot(b)["resolutions"] == [] and read_snapshot(a)["streams"] == []
        c._sync_epochs(); assert c.snapshot()["streams"] == []
    finally:
        release.set(); reader.join(5); writer.join(5)


def test_failed_worker_final_snapshot_keeps_later_physical_end_and_last_committed_cursor(tmp_path, monkeypatch, capsys):
    store = ObservationStore(tmp_path / "state")
    entered, release = threading.Event(), threading.Event()
    def fatal():
        entered.set(); assert release.wait(5)
        raise RuntimeError("SENTINEL_SECRET")
    monkeypatch.setattr(store, "_tail_native", fatal)
    store.start(); assert entered.wait(5)
    release.set(); store.worker.join(5)
    assert store.health["worker_state"] == "failed"
    w = queue_exchange(store, data=frame("response.completed", response={"id": "resp_after_failure"}))
    assert store.jobs.qsize() == 0 and row(store, w)["unresolved"]
    store.finish()
    data = read_snapshot(store)
    assert data["final"] and data["writer"]["state"] == "failed"
    assert len(data["streams"]) == 1 and data["streams"][0]["exchange_id"] == w.base["exchange_id"]
    assert data["streams"][0]["semantic"]["coverage"] == "pending"
    assert "observer_worker_error" in data["streams"][0]["coverage"]
    assert data["native_checkpoint"]["files"] == []
    assert "SENTINEL_SECRET" not in json.dumps(data) + capsys.readouterr().err
