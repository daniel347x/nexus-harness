"""Causal scheduling, input lifetime and honest recovery on invented scalar state.

Operation counts, actor barriers and exact bytes are the assertions. Fixture wait
bounds only diagnose a broken schedule; no production throughput bar is invented.
"""
from __future__ import annotations

from collections import Counter
import dis
import inspect
import json
from pathlib import Path
import sys
import threading
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
import stream_observation as observation
from stream_observation import ObservationStore
from test_oc_stream_observation import drain, exchange, frame, metadata, native, native_file, row, count_native_reads
from test_proxy_observer_overlap import queue_exchange, read_snapshot, wait_for


@pytest.mark.parametrize("admission", ["new_exchange", "new_attempt", "value_only", "none"])
def test_relay_admission_during_prune_membership_snapshot_survives(tmp_path, admission):
    when = [1_800_000_000_000]
    store = ObservationStore(tmp_path / "state", clock=lambda: when[0])
    first = exchange(store, end=False)
    inserted = []
    begin, published = threading.Event(), threading.Event()

    def producer():
        assert begin.wait(5)
        if admission == "new_exchange":
            inserted.append(queue_exchange(store, session="ses_inserted"))
        elif admission == "new_attempt":
            first.retry(phase="backoff")
            first.attempt(2)
        elif admission == "value_only":
            first.retry(phase="backoff")
        published.set()

    producer_thread = threading.Thread(target=producer)
    producer_thread.start()
    fired = []
    lines, first_line = inspect.getsourcelines(store._prune)
    membership_line = first_line + next(n for n, line in enumerate(lines) if "exchanges =" in line)
    offsets = {item.offset for item in dis.get_instructions(store._prune)
               if item.opname == "FOR_ITER" and item.positions.lineno == membership_line}

    def at_membership(frame_, event, arg):
        # Enter the real comprehension AFTER its iterator exists, then let a
        # genuine relay producer publish. A snapshot iterator is stable; the old
        # live dict iterator raises RuntimeError at precisely this ordering.
        if event == "call" and frame_.f_code.co_name == "_prune":
            frame_.f_trace_opcodes = True  # Python 3.12 inlines comprehensions
        if (not fired and event == "opcode" and frame_.f_code.co_name == "_prune" and frame_.f_lasti in offsets):
            fired.append(frame_.f_lasti)
            begin.set()
            assert published.wait(5)
        return at_membership

    prior = sys.gettrace()
    outer = sys._getframe()
    prior_opcodes = outer.f_trace_opcodes
    try:
        outer.f_trace_opcodes = True  # Python 3.12 requires this before settrace
        sys.settrace(at_membership)
        store._prune()
    finally:
        sys.settrace(prior)
        outer.f_trace_opcodes = prior_opcodes
        begin.set()
        producer_thread.join(5)
        store.finish()
    assert fired and not producer_thread.is_alive()
    assert (first.base["exchange_id"], first.cell["proxy_attempt"]) in store.transport
    if inserted:
        assert (inserted[0].base["exchange_id"], 1) in store.transport


@pytest.mark.parametrize("consume_before_prune", [False, True], ids=["queued_input", "consumed_control"])
def test_execution_resolution_never_releases_queued_enrichment_input(tmp_path, consume_before_prune):
    when = [1_800_000_000_000]
    store = ObservationStore(tmp_path / "state", clock=lambda: when[0])
    witness = queue_exchange(store, data=frame("response.completed", response={"usage": {"input_tokens": 7}}))
    if consume_before_prune:
        drain(store)
    store.native_fact(native(witness, "execution.succeeded", 1, created=when[0] + 1))
    store._reduce()
    when[0] += 2 * 3600_000
    store._prune()
    key = (witness.base["exchange_id"], 1)
    if consume_before_prune:
        assert key not in store.transport
    else:
        assert key in store.transport, "native resolution is not completion of the queued response/chunks/end"
        drain(store)
        assert row(store, witness)["semantic"]["usage"] == {"input_tokens": 7}
        store._prune()
        assert key not in store.transport
    usage = [json.loads(line) for line in (store.usage_dir / "openai-usage.jsonl").read_text().splitlines()]
    assert len(usage) == 1 and usage[0]["exchange_id"] == key[0]
    assert usage[0]["usage"] == {"input_tokens": 7}
    assert not store.requests and not store.parsers
    store.finish()


def accumulated(store, count):
    witness = exchange(store, end=False, data=frame("response.in_progress", response={"id": "resp_current"}))
    original = store.transport[(witness.base["exchange_id"], 1)]
    for n in range(count):
        key = (f"{store.epoch}:history_{n}", 1)
        store.transport[key] = {**original, "exchange_id": key[0], "session_id": f"ses_history_{n}"}
        if hasattr(store, "changed_transport"):
            store.changed_transport.put(key)
        store.native_fact({**native(witness, "step.started", n * 2 + 1, mid=f"msg_history_{n}"),
            "session_id": f"ses_history_{n}", "event_id": f"evt_history_start_{n}"})
        store.native_fact({**native(witness, "reasoning.started", n * 2 + 2, mid=f"msg_history_{n}"),
            "session_id": f"ses_history_{n}", "event_id": f"evt_history_id_{n}", "response_id": f"resp_history_{n}"})
    store._reduce()
    return witness


def test_chunk_reduction_operation_count_does_not_scale_with_accumulated_state(tmp_path, monkeypatch, capsys):
    counts = []
    original = observation.wire_identity_witness
    measured = Counter()

    def counted(*args, **kwargs):
        measured["wire_rows"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(observation, "wire_identity_witness", counted)
    for size in (100, 2000):
        store = ObservationStore(tmp_path / str(size))
        witness = accumulated(store, size)
        measured.clear()
        for _ in range(32):
            witness.chunk(frame("response.in_progress"), True)
            store._consume(*store.jobs.get())
            store._reduce()
        counts.append(dict(measured))
        assert row(store, witness)["semantic"]["event_counts"]["response.in_progress"] == 33
        store.finish()
    print(json.dumps({"rows": [101, 2001], "chunk_jobs": 32, "operations": counts}, sort_keys=True))
    assert counts[0] == counts[1] == {"wire_rows": 32}, "one changed key, not all accumulated rows, participates per chunk"


def test_unchanged_authorities_skip_merges_proof_scans_and_serialization(tmp_path, monkeypatch):
    source = ObservationStore(tmp_path / "state")
    exchange(source)
    source._persist()
    reader = ObservationStore(source.state_dir, native_root=source.native_root)
    reader._load(); reader._tail_native(); reader._reduce(); reader._persist()
    counts = Counter()

    def count(owner, name):
        original = getattr(owner, name)
        def counted(*args, **kwargs):
            counts[name] += 1
            return original(*args, **kwargs)
        monkeypatch.setattr(owner, name, counted)

    for owner, name in ((reader, "_merge_checkpoint_facts"), (reader, "_checkpoint"),
                        (observation, "checkpoint_files"), (observation, "resolution_applies"), (observation.json, "dumps")):
        count(owner, name)
    for _ in range(8):
        reader._sync_epochs(); reader._persist()
    assert counts == {}, "unchanged durable authorities must not rebuild maps, merge facts, scan proofs or serialize"
    source.finish(); reader.finish()


def test_cold_native_history_yields_to_the_local_fifo_before_unrelated_prefix_finishes(tmp_path, monkeypatch):
    store = ObservationStore(tmp_path / "state")
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    path, _ = native_file(store, epoch, generation, [{"type": "session.execution.succeeded",
        "event_id": f"evt_{n}", "session_id": f"ses_unrelated_{n}", "created": n,
        "observation_seq": n + 1} for n in range(2000)])
    witness = queue_exchange(store, data=frame("response.completed", response={"usage": {"output_tokens": 3}}))
    consumed = threading.Event()
    consume = store._consume
    def tracked(kind, value):
        consume(kind, value)
        if kind == "end":
            consumed.set()
    monkeypatch.setattr(store, "_consume", tracked)
    original_open = Path.open
    reads = []
    class Checked:
        def __init__(self, file): self.file = file
        def __enter__(self): return self
        def __exit__(self, *args): return self.file.__exit__(*args)
        def __getattr__(self, name): return getattr(self.file, name)
        def readline(self, *args):
            value = self.file.readline(*args)
            reads.append(len(value))
            if len(reads) == 129:
                assert consumed.is_set(), "unrelated cold replay monopolized local FIFO consumption"
            return value
    def checked_open(file, *args, **kwargs):
        opened = original_open(file, *args, **kwargs)
        return Checked(opened) if file == path and args and args[0] == "rb" else opened
    monkeypatch.setattr(Path, "open", checked_open)
    store.start()
    try:
        wait_for(lambda: consumed.is_set() or store.health["worker_state"] == "failed")
        assert consumed.is_set() and store.health["worker_state"] != "failed"
        wait_for(lambda: len(reads) >= 129 or store.health["worker_state"] == "failed")
        assert store.health["worker_state"] != "failed"
    finally:
        store.finish()
    assert read_snapshot(store)["final"]
    assert row(store, witness)["semantic"]["usage"] == {"output_tokens": 3}


def test_continuing_old_stalled_peer_needs_share_actual_recovery_without_primary_replay(tmp_path, monkeypatch, capsys):
    when = [1_800_000_000_000]
    state, root = tmp_path / "state", tmp_path / "native"
    source = ObservationStore(state, native_root=root, clock=lambda: when[0])
    entered, release = threading.Event(), threading.Event()
    tail = source._tail_native
    def stalled_tail():
        entered.set()
        assert release.wait(15)
        tail()
    monkeypatch.setattr(source, "_tail_native", stalled_tail)
    source.start(); assert entered.wait(5)
    carrier = ObservationStore(state, native_root=root, clock=lambda: when[0] + 2 * 3600_000)
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    facts = [{"type": "session.execution.succeeded", "event_id": f"evt_peer_{n}",
        "session_id": f"ses_peer_{n}", "created": when[0] + 10, "observed_at_ms": when[0] + 10,
        "observation_seq": n + 1} for n in range(8)]
    facts += [{"type": "session.execution.succeeded", "event_id": f"evt_unrelated_{n}",
        "session_id": f"ses_unrelated_{n}", "created": 1, "observation_seq": n + 9} for n in range(2000)]
    path, raw = native_file(carrier, epoch, generation, facts)
    carrier._load(); carrier._tail_native(); carrier._reduce(); carrier._prune(); carrier._persist(final=True)
    assert not read_snapshot(carrier)["native_checkpoint"]["events"]
    opened, reads = count_native_reads(monkeypatch, root)
    reader = ObservationStore(state, native_root=root, clock=lambda: when[0])
    try:
        first = queue_exchange(source, session="ses_peer_0")
        reader._load()
        assert reader.native_files[path]["offset"] == len(raw), "foreign need must not reset the primary cursor"
        reader._persist()
        checkpoint = read_snapshot(reader)["native_checkpoint"]
        assert checkpoint.get("recovering") and not checkpoint["needs"], "an unrelated EOF is not a certificate"
        witnesses = [first]
        for n in range(8):
            if n:
                witnesses.append(queue_exchange(source, session=f"ses_peer_{n}"))
            reader._sync_epochs(); reader._tail_native(); reader._reduce(); reader._persist()
            assert reader.native_files[path]["offset"] == len(raw)
            assert not release.is_set(), "the old owner has produced no fresh certificate"
            key = witnesses[-1].base["exchange_id"]
            proof = next(p for p in read_snapshot(reader)["resolutions"] if p["exchange_id"] == key)
            assert proof["event_id"] == f"evt_peer_{n}" and proof["requires_source_ack"]
        assert len(opened) == 8
        expected = len(raw) + sum(len(line) for line in raw.splitlines(keepends=True)[1:8])
        assert sum(n for _, n in reads) == expected, "one shared index pass plus exact new-session records, not repeated unrelated history"
        assert read_snapshot(reader)["streams"] == [] and len(read_snapshot(reader)["resolutions"]) == 8
        print(json.dumps({"unrelated_records": 2000, "old_peer_admissions": 8, "native_opens": len(opened),
            "native_bytes": expected, "primary_rewinds": 0, "fresh_source_certificates": 0}, sort_keys=True))
    finally:
        release.set(); source.finish(); reader.finish(); carrier.finish()


def test_pending_and_job_failure_expose_content_free_progress_without_controlling_work(tmp_path, monkeypatch, capsys):
    store = ObservationStore(tmp_path / "state")
    witness = queue_exchange(store, data=frame("response.completed"))
    store._reduce()
    assert row(store, witness)["semantic"]["coverage"] == "pending"
    assert "outside_route_coverage" not in row(store, witness)["coverage"]
    consume = store._consume
    def fail_request(kind, value):
        if kind == "request":
            raise ValueError("SENTINEL_SECRET request or exception content")
        consume(kind, value)
    monkeypatch.setattr(store, "_consume", fail_request)
    store.start()
    try:
        wait_for(lambda: bool(store.health.get("job_failure")))
        # Idle means nothing queued AND nothing in flight: the queue empties when the worker takes its last job, but
        # that job is counted consumed only when it completes (ObservationQueue accounts the executing job).
        wait_for(lambda: (lambda p: p["queued_jobs"] == 0 and p["in_flight"] is None)(store.jobs.snapshot()))
        status = store.snapshot()
        failure = status["observation"]["job_failure"]
        assert failure["exception_type"] == "ValueError" and failure["location"] == "_consume.request" and failure["count"] == 1
        assert status["observation"]["worker_state"] == "observing"
        progress = status["observation"]["progress"]
        assert progress["consumed_jobs"] == progress["offered_jobs"] and progress["queued_bytes"] == 0
        assert progress["last_consumed_at_ms"] is not None
        assert row(store, witness)["relay_phase"] == "normal_end"
        assert "SENTINEL_SECRET" not in json.dumps(status) + capsys.readouterr().err
    finally:
        store.finish()


def test_retirement_freezes_new_foreign_obligations_but_transfers_earlier_recovery(tmp_path):
    store = ObservationStore(tmp_path / "state")
    old = exchange(store, end=False)
    foreign_key = ("foreign:old", 1)
    need = {"exchange_id": foreign_key[0], "proxy_attempt": 1, "native_epoch": old.base["native_epoch"],
        "session_id": "ses_earlier", "pending": True}
    store.pending_native_needs[foreign_key] = need
    store.retire()
    late = ("foreign:new", 1)
    store.pending_native_needs[late] = {**need, "exchange_id": late[0], "session_id": "ses_new"}
    store._persist(final=True)
    checkpoint = read_snapshot(store)["native_checkpoint"]
    keys = {observation.need_key(n) for n in checkpoint["needs"] + checkpoint.get("recovering", [])}
    assert foreign_key in keys and late not in keys and (old.base["exchange_id"], 1) in keys
    assert not read_snapshot(store)["streams"], "pending is not a fabricated ending"
    store.finish()


def test_partial_recovery_transfers_without_a_certificate_then_releases_after_original_resolution(tmp_path):
    when = [1_800_000_000_000]
    state, root = tmp_path / "state", tmp_path / "native"
    source = ObservationStore(state, native_root=root, clock=lambda: when[0])
    witness = exchange(source, data=frame("response.completed", response={"id": "resp_transfer"}))
    path, prefix = native_file(source, witness.base["native_epoch"], witness.base["plugin_generation"], [
        {**native(witness, "step.started", 1), "observation_seq": 1},
        {**native(witness, "reasoning.started", 2, response_id="resp_transfer"), "observation_seq": 2}])
    source._tail_native(); source._reduce(); source._persist()
    assert row(source, witness)["native_step"] and row(source, witness)["unresolved"]
    carrier = ObservationStore(state, native_root=root, clock=lambda: when[0] + 2 * 3600_000)
    carrier._load()
    suffix = [{**native(witness, "execution.succeeded", n + 10), "event_id": f"evt_unrelated_{n}",
        "session_id": f"ses_other_{n}", "created": 1, "observation_seq": n + 3} for n in range(400)]
    suffix.append({**native(witness, "step.streamed", 3), "event_id": "evt_transfer_return", "observation_seq": 403})
    native_file(source, witness.base["native_epoch"], witness.base["plugin_generation"], suffix, append=True)
    # Carrier does not discover the need before consuming/pruning the suffix.
    carrier.retained = {}; carrier.pending_native_needs = {}
    carrier.step_displays = {}  # this fixture intentionally forgets every discovered source scope
    carrier._tail_native(); carrier._reduce(); carrier._prune(); carrier._persist(final=True)
    assert not carrier.native_events
    recovering = ObservationStore(state, native_root=root, clock=lambda: when[0])
    successor = after = None
    try:
        recovering._load()
        recovering.cooperative = True
        recovering._tail_native(); recovering._reduce()
        recovering.retire(); recovering._persist(final=True)
        saved = read_snapshot(recovering)
        key = (witness.base["exchange_id"], 1)
        checkpoint = saved["native_checkpoint"]
        assert saved["final"] and saved["streams"] == [] and saved["resolutions"] == []
        assert key not in {observation.need_key(n) for n in checkpoint["needs"]}
        task = next(n for n in checkpoint["recovering"] if observation.need_key(n) == key)
        assert task["coverage"] == "recovering" and task["files"][0]["offset"] == path.stat().st_size
        successor = ObservationStore(state, native_root=root, clock=lambda: when[0])
        successor._load(); successor._tail_native(); successor._reduce(); successor._persist()
        proof = next(p for p in read_snapshot(successor)["resolutions"] if observation.resolution_key(p) == key)
        assert proof["event_id"] == "evt_transfer_return" and proof["resolved_by"] == "native_provider_return"
        source._sync_epochs(); source._reduce(); source._persist(final=True)
        assert read_snapshot(source)["streams"] == [] and not row(source, witness)["unresolved"]
        recovering._sync_epochs(); recovering._persist(final=True)
        assert not read_snapshot(recovering)["native_checkpoint"]["recovering"]
        after = ObservationStore(state, native_root=root, clock=lambda: when[0])
        after._load(); after._tail_native(); after._reduce(); after._persist()
        assert not any(r["unresolved"] for r in after.snapshot()["streams"])
        assert all(r["step_unresolved"] for r in after.snapshot()["streams"])
        assert not read_snapshot(after)["native_checkpoint"]["recovering"]
    finally:
        for store in (source, carrier, recovering, successor, after):
            if store is not None:
                store.finish()


def test_missing_recovery_prefix_stays_unavailable_across_final_snapshot_and_reload(tmp_path):
    when = [1_800_000_000_000]
    state, root = tmp_path / "state", tmp_path / "native"
    source = ObservationStore(state, native_root=root, clock=lambda: when[0])
    witness = exchange(source, data=frame("response.completed"))
    source._persist()
    carrier = ObservationStore(state, native_root=root, clock=lambda: when[0] + 2 * 3600_000)
    carrier._load()
    path, _ = native_file(source, witness.base["native_epoch"], witness.base["plugin_generation"], [
        {**native(witness, "execution.succeeded", 1), "observation_seq": 1}])
    carrier.retained = {}; carrier.pending_native_needs = {}
    carrier._tail_native(); carrier._reduce(); carrier._prune(); carrier._persist(final=True)
    reader = ObservationStore(state, native_root=root, clock=lambda: when[0])
    reloaded = None
    try:
        reader._load()
        path.unlink()  # exact private fixture; construct real missing evidence
        reader._tail_native(); reader._reduce(); reader.retire(); reader._persist(final=True)
        checkpoint = read_snapshot(reader)["native_checkpoint"]
        assert not checkpoint["needs"] and checkpoint["recovering"][0]["coverage"] == "unavailable"
        assert checkpoint["recovering"][0]["files"], "lost bounds are not an EOF certificate"
        reloaded = ObservationStore(state, native_root=root, clock=lambda: when[0])
        reloaded._load(); reloaded._tail_native(); reloaded._reduce(); reloaded._persist()
        saved = read_snapshot(reloaded)
        assert saved["native_checkpoint"]["recovering"][0]["coverage"] == "unavailable"
        assert not saved["resolutions"] and not saved["native_checkpoint"]["needs"]
        assert reloaded.snapshot()["streams"][0]["unresolved"]
    finally:
        for store in (source, carrier, reader, reloaded):
            if store is not None:
                store.finish()


def test_successor_attributes_original_queue_progress_even_when_stream_revision_is_unchanged(tmp_path, monkeypatch):
    when = [1_800_000_000_000]
    source = ObservationStore(tmp_path / "state", clock=lambda: when[0])
    entered, release = threading.Event(), threading.Event()
    consume = source._consume
    def blocked(kind, value):
        if kind == "request":
            entered.set(); assert release.wait(5)
        consume(kind, value)
    monkeypatch.setattr(source, "_consume", blocked)
    source.start()
    reader = None
    try:
        witness = queue_exchange(source, data=frame("response.completed"))
        assert entered.wait(5)
        reader = ObservationStore(source.state_dir, native_root=source.native_root, clock=lambda: when[0])
        reader._load()
        when[0] += 17
        reader._sync_epochs()  # same physical/semantic revision, fresh progress age
        observed = next(s for s in reader.snapshot()["observation"]["sources"] if s["proxy_epoch"] == source.epoch)
        assert observed["progress"]["in_flight"] == "request" and observed["progress"]["queued_jobs"] == 3
        assert observed["progress"]["oldest_pending_age_ms"] == 17
        assert observed["worker_state"] == "observing"
        release.set()
        wait_for(lambda: source.jobs.empty() and source.jobs.snapshot()["in_flight"] is None)
        reader._sync_epochs()
        observed = next(s for s in reader.snapshot()["observation"]["sources"] if s["proxy_epoch"] == source.epoch)
        assert observed["progress"]["consumed_jobs"] == observed["progress"]["offered_jobs"] == 4
        assert not source.health.get("job_failure") and row(source, witness)["semantic"]["coverage"] == "complete"
    finally:
        release.set(); source.finish()
        if reader is not None:
            reader.finish()


@pytest.mark.parametrize("shared", [True, False], ids=["late_duplicate", "distinct_control"])
def test_post_retirement_peer_gets_wire_witnesses_without_new_completion_obligations(tmp_path, shared):
    when = [1_800_000_000_000]
    state, root = tmp_path / "state", tmp_path / "native"
    source = ObservationStore(state, native_root=root, clock=lambda: when[0])
    headers = metadata()
    first = exchange(source, headers, end=False)
    source._persist()  # Birth frontier contains no typed wire identity yet.
    source.retire()
    peer = ObservationStore(state, native_root=root, clock=lambda: when[0])
    peer.health = {**peer.health, "worker_state": "observing"}
    peer._start_live(); peer._persist_failed()
    second = peer.open_exchange(headers=headers, session=first.base["session_id"], route="openai", model="m",
        original_body=b"{}", started_at_ms=when[0], path="/openai/v1/responses")
    second.attempt(1); second.response(200, [("content-type", "text/event-stream")])
    try:
        first.chunk(frame("response.completed", response={"id": "resp_retiring"}), True)
        drain(source)
        native_file(source, first.base["native_epoch"], first.base["plugin_generation"], [
            {**native(first, "step.started", 1), "observation_seq": 1},
            {**native(first, "reasoning.started", 2, response_id="resp_retiring"), "observation_seq": 2},
            {**native(first, "step.streamed", 3), "observation_seq": 3}])
        source._tail_native(); source._reduce()
        assert row(source, first)["provider_phase"] == "returned"
        source._sync_epochs()  # B admitted AFTER A's retirement frontier.
        first.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
        drain(source)
        source._persist(final=True)
        final = read_snapshot(source)
        assert final["final"] and final["streams"] == []
        checkpoint = final["native_checkpoint"]
        assert checkpoint["needs"] == [] and checkpoint["recovering"] == [], "later peers do not join the retiring completion dependency"
        assert any(w["exchange_id"] == first.base["exchange_id"] for w in checkpoint["wire_witnesses"]), "transferable competition evidence must still survive"
        source.finish()  # B's delayed reader cannot rescue itself from A's live endpoint.
        peer._load()
        second.chunk(frame("response.completed", response={"id": "resp_retiring" if shared else "resp_distinct"}), True)
        second.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
        drain(peer)
        if not shared:
            native_file(peer, first.base["native_epoch"], first.base["plugin_generation"], [
                {**native(second, "step.started", 4, mid="msg_distinct"), "observation_seq": 4},
                {**native(second, "reasoning.started", 5, mid="msg_distinct", response_id="resp_distinct"), "observation_seq": 5},
                {**native(second, "step.streamed", 6, mid="msg_distinct"), "observation_seq": 6}], append=True)
        peer._tail_native(); peer._reduce(); peer._persist()
        value = row(peer, second)
        if shared:
            assert value["unresolved"] and value["native_step"] is None and "native_binding_ambiguous" in value["coverage"]
        else:
            assert not value["unresolved"] and value["native_step"]["assistant_message_id"] == "msg_distinct"
    finally:
        source.finish(); peer.finish()


@pytest.mark.parametrize("shared", [True, False], ids=["rehydrate_competitor", "distinct_control"])
def test_new_admission_revisits_a_resolved_known_scope_after_wire_index_release(tmp_path, shared):
    store = ObservationStore(tmp_path / "state")
    headers = metadata()
    first = exchange(store, headers, data=frame("response.completed", response={"id": "resp_known"}))
    store.native_fact(native(first, "step.started", 1))
    store.native_fact(native(first, "reasoning.started", 2, response_id="resp_known"))
    store.native_fact(native(first, "step.streamed", 3))
    store._reduce(); store._persist()
    assert not store.wire_witnesses, "there is no pending decision yet"
    second = exchange(store, headers, data=frame("response.completed", response={"id": "resp_known" if shared else "resp_other"}))
    if shared:
        assert row(store, second)["unresolved"] and row(store, second)["native_step"] is None
        assert "native_binding_ambiguous" in row(store, second)["coverage"]
    else:
        assert "native_binding_ambiguous" not in row(store, second)["coverage"]
        store.native_fact(native(second, "step.started", 4, mid="msg_other"))
        store.native_fact(native(second, "reasoning.started", 5, mid="msg_other", response_id="resp_other"))
        store.native_fact(native(second, "step.streamed", 6, mid="msg_other"))
        store._reduce()
        assert row(store, second)["native_step"]["assistant_message_id"] == "msg_other"
    assert not row(store, first)["unresolved"], "competition cannot resurrect the actual earlier return"
    store.finish()
