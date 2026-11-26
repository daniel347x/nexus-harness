"""WO-2/F2 paired regression: a known duplicate provider witness stays ambiguous.

The same prepared call/session/native epoch is reduced in one store and in two
mutually discovered serving epochs. Every transport/lifecycle owner is a
private fixture, never a live service. Discovery barriers are driven by hand so
the shared native return can only be observed after both original rows are
durable and visible on both sides; no wall clock or completion order may pick a
winner. The distinct-witness control proves the same prepared identity is not
blanket ambiguity, and the execution-end control keeps an actual independent
positive resolution able to settle the pair without resurrection.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
from stream_observation import ObservationStore
from oc_stream_status import observation_lines
from test_oc_stream_observation import exchange, frame, metadata, native, native_file


SESSION = "ses_same_preparation"
SHARED_WITNESS = "resp_shared"
FIRST_WITNESS = "resp_first"
SECOND_WITNESS = "resp_second"


def serving(store):
    """Place a manually driven store in its serving window without a live worker."""
    store.health = {**store.health, "worker_state": "observing"}
    return store


def read_snapshot(store):
    try:
        return json.loads(store.persist_path.read_text())
    except (OSError, ValueError):
        return {}


def visible(store):
    """The union status view: own transport rows plus foreign unresolved authorities."""
    return {r["exchange_id"]: r for r in store.snapshot()["streams"]}


def assert_unbound_ambiguous(rows, key):
    row = rows[key[0]]
    assert row["exchange_id"] == key[0] and row["proxy_attempt"] == key[1]
    assert row["unresolved"] is True
    assert row["native_step"] is None and row["native_attempt"] is None
    assert row["resolved_by"] is None
    assert "native_binding_ambiguous" in row["coverage"]


def prepared_pair(tmp_path, split, *, witnesses=(SHARED_WITNESS, SHARED_WITNESS)):
    """Build the paired schedule with both original rows durable and discovered.

    ``split=False`` reduces both exchanges in one store; ``split=True`` gives
    each its own serving epoch. Either way both exchanges are distinct original
    authorities for one prepared call/session/native epoch, and the native
    return is still absent when this function returns.
    """
    state, native_root = tmp_path / "state", tmp_path / "native"
    first_witness, second_witness = witnesses
    a = serving(ObservationStore(state, native_root=native_root))
    a._load()
    headers = metadata()  # one prepared call, session and native epoch for both exchanges
    first = exchange(a, headers, session=SESSION,
                     data=frame("response.completed", response={"id": first_witness}))
    a._persist()
    b = serving(ObservationStore(state, native_root=native_root)) if split else a
    if split:
        b._load()
    second = exchange(b, headers, session=SESSION,
                      data=frame("response.completed", response={"id": second_witness}))
    b._persist()
    assert first.base["exchange_id"] != second.base["exchange_id"]
    assert first.base["call_id"] == second.base["call_id"] == headers["x-oc-observe-call-id"]
    assert first.base["session_id"] == second.base["session_id"] == SESSION
    assert first.base["native_epoch"] == second.base["native_epoch"] == headers["x-oc-observe-native-epoch"]
    assert first.base["plugin_generation"] == second.base["plugin_generation"] == headers["x-oc-observe-plugin-generation"]
    first_key = (first.base["exchange_id"], first.cell["proxy_attempt"])
    second_key = (second.base["exchange_id"], second.cell["proxy_attempt"])
    expected = {first_key[0], second_key[0]}
    if split:
        assert first.base["proxy_epoch"] != second.base["proxy_epoch"]
        # Durable original rows before the native return exists.
        assert {r["exchange_id"] for r in read_snapshot(a)["streams"]} == {first_key[0]}
        assert {r["exchange_id"] for r in read_snapshot(b)["streams"]} == {second_key[0]}
        # Barrier: each side has already discovered the other original exchange;
        # nothing below can claim it only after a native binding was attempted.
        a._sync_epochs()
        b._sync_epochs()
        assert set(a.retained) == {second_key}
        assert set(b.retained) == {first_key}
    else:
        assert first.base["proxy_epoch"] == second.base["proxy_epoch"]
        assert {r["exchange_id"] for r in read_snapshot(a)["streams"]} == expected
    for store in (a, b) if split else (a,):
        before = visible(store)
        assert set(before) == expected, "both original authorities are in the union before the native return"
        assert all(r["native_step"] is None and r["native_attempt"] is None for r in before.values())
    return a, b, first, second, first_key, second_key


def write_shared_attempt(store, w, *, start=1, mid="msg_shared"):
    facts = [
        {**native(w, "step.started", start, mid=mid), "observation_seq": start},
        {**native(w, "reasoning.started", start + 1, mid=mid, response_id=SHARED_WITNESS), "observation_seq": start + 1},
        {**native(w, "step.streamed", start + 2, mid=mid), "observation_seq": start + 2},
    ]
    return native_file(store, w.base["native_epoch"], w.base["plugin_generation"], facts)


def write_distinct_attempts(store, first, second, *, witnesses=(FIRST_WITNESS, SECOND_WITNESS)):
    epoch, generation = first.base["native_epoch"], first.base["plugin_generation"]
    facts = []
    for start, w, mid, witness in ((1, first, "msg_first", witnesses[0]),
                                   (4, second, "msg_second", witnesses[1])):
        facts.extend([
            {**native(w, "step.started", start, mid=mid), "observation_seq": start},
            {**native(w, "reasoning.started", start + 1, mid=mid, response_id=witness), "observation_seq": start + 1},
            {**native(w, "step.streamed", start + 2, mid=mid), "observation_seq": start + 2},
        ])
    return native_file(store, epoch, generation, facts)


def finish_all(stores):
    for store in dict.fromkeys(stores):
        store.finish()


@pytest.mark.parametrize("split", [False, True], ids=["one_store", "two_epochs"])
def test_known_duplicate_witness_is_ambiguous_across_the_projected_authority_set(tmp_path, split):
    """WO-2.1/2.2: splitting the same duplicate-witness input across stores must
    not let each writer bind where the one-store input is ambiguous. The
    unresolved result survives both persistence and a successor reload."""
    stores = []
    try:
        a, b, first, second, first_key, second_key = prepared_pair(tmp_path, split)
        stores = [a, b]
        write_shared_attempt(a, first)
        if split:
            for store, key in ((a, first_key), (b, second_key)):
                store._tail_native(); store._reduce(); store._persist()
                assert_unbound_ambiguous(visible(store), key)
            # Each side's union view now carries the other original row's
            # ambiguity too; neither writer may invent a resolution for it.
            a._sync_epochs(); b._sync_epochs()
            for store in (a, b):
                rows = visible(store)
                assert set(rows) == {first_key[0], second_key[0]}
                assert_unbound_ambiguous(rows, first_key)
                assert_unbound_ambiguous(rows, second_key)
        else:
            a._tail_native(); a._reduce(); a._persist()
            rows = visible(a)
            assert set(rows) == {first_key[0], second_key[0]}
            assert_unbound_ambiguous(rows, first_key)
            assert_unbound_ambiguous(rows, second_key)
        # Successor reload: exact identities, still unresolved, no binding and
        # no resolution proof invented by reload or re-publication.
        fresh = serving(ObservationStore(a.state_dir, native_root=a.native_root))
        stores.append(fresh)
        fresh._load()
        rows = visible(fresh)
        assert set(rows) == {first_key[0], second_key[0]}
        assert_unbound_ambiguous(rows, first_key)
        assert_unbound_ambiguous(rows, second_key)
        assert fresh.foreign_resolutions == {} and fresh.settled == {}
        fresh._persist()
        assert read_snapshot(fresh)["streams"] == []
        assert read_snapshot(fresh)["resolutions"] == []
        again = serving(ObservationStore(a.state_dir, native_root=a.native_root))
        stores.append(again)
        again._load()
        assert set(visible(again)) == {first_key[0], second_key[0]}
        assert again.foreign_resolutions == {} and again.settled == {}
    finally:
        finish_all(stores)


@pytest.mark.parametrize("split", [False, True], ids=["one_store", "two_epochs"])
def test_distinct_typed_witness_binds_each_prepared_exchange_exactly(tmp_path, split):
    """WO-2.2 control: the same prepared call/session/native epoch with a
    distinct typed witness is not blanket ambiguity; each exchange binds its
    own exact attempt and no shared one."""
    stores = []
    try:
        a, b, first, second, first_key, second_key = prepared_pair(
            tmp_path, split, witnesses=(FIRST_WITNESS, SECOND_WITNESS))
        stores = [a, b]
        write_distinct_attempts(a, first, second)
        epoch = first.base["native_epoch"]
        pairs = ((a, first_key, "msg_first", 1), (b if split else a, second_key, "msg_second", 4))
        for store, key, mid, start in pairs:
            store._tail_native(); store._reduce(); store._persist()
            row = visible(store)[key[0]]
            assert row["exchange_id"] == key[0] and row["proxy_attempt"] == key[1]
            assert row["unresolved"] is False
            assert row["resolved_by"] == "native_provider_return"
            assert "native_binding_ambiguous" not in row["coverage"]
            assert row["native_step"] == {"native_epoch": epoch, "session_id": SESSION, "assistant_message_id": mid}
            assert row["native_attempt"] == {"start_event_id": f"evt_{start}", "start_seq": start}
            assert read_snapshot(store)["streams"] == []
        fresh = serving(ObservationStore(a.state_dir, native_root=a.native_root))
        stores.append(fresh)
        fresh._load()
        # Provider-return authority remains resolved. The exact still-open
        # steps now survive separately as passive display facts across restart.
        assert not any(r["unresolved"] for r in visible(fresh).values())
        assert {r["native_step"]["assistant_message_id"] for r in visible(fresh).values()} == {"msg_first", "msg_second"}
        assert all(r["step_unresolved"] for r in visible(fresh).values())
        assert read_snapshot(a)["resolutions"] == [] and read_snapshot(b)["resolutions"] == []
    finally:
        finish_all(stores)


def test_independent_execution_end_resolves_the_ambiguous_pair_without_resurrection(tmp_path):
    """WO-2.3: after the duplicate-witness pair is genuinely ambiguous, an
    independent same-session execution end must still resolve both original
    rows; the successor acknowledgement must not resurrect either of them."""
    stores = []
    try:
        a, b, first, second, first_key, second_key = prepared_pair(tmp_path, split=True)
        stores = [a, b]
        write_shared_attempt(a, first)
        for store, key in ((a, first_key), (b, second_key)):
            store._tail_native(); store._reduce(); store._persist()
            assert_unbound_ambiguous(visible(store), key)
        assert set(visible(a)) == {first_key[0], second_key[0]}
        assert set(visible(b)) == {first_key[0], second_key[0]}
        # An actual independent positive execution end, later than both starts
        # and in its own native epoch; never a binding or a time winner.
        later = max(first.base["started_at_ms"], second.base["started_at_ms"]) + 1000
        end_epoch, end_generation = str(uuid.uuid4()), str(uuid.uuid4())
        end = {"type": "session.execution.succeeded", "event_id": "evt_execution_end",
               "session_id": SESSION, "created": later, "observed_at_ms": later, "observation_seq": 1}
        native_file(a, end_epoch, end_generation, [end])
        a._tail_native(); a._reduce(); a._persist()
        owner = visible(a)[first_key[0]]
        assert owner["unresolved"] is False and owner["resolved_by"] == "native_execution_end"
        proof = next(p for p in read_snapshot(a)["resolutions"]
                     if (p["exchange_id"], p["proxy_attempt"]) == second_key)
        assert proof["resolved_by"] == "native_execution_end"
        assert proof["type"] == "session.execution.succeeded"
        assert proof["event_id"] == "evt_execution_end" and proof["native_epoch"] == end_epoch
        assert proof["session_id"] == SESSION and proof["created"] == later
        assert first_key[0] not in {p["exchange_id"] for p in read_snapshot(a)["resolutions"]}
        # The foreign authority is still durable and unresolved until its own
        # source acknowledges the exact proof; the proof is not a re-owned copy.
        assert_unbound_ambiguous(visible(b), second_key)
        c = serving(ObservationStore(a.state_dir, native_root=a.native_root))
        stores.append(c)
        c._load()
        assert visible(c) == {}, "a successor applies the exact execution-end proof, it never re-owns the row"
        assert c.foreign_resolutions == {} and c.settled == {}
        # The target source acknowledges: own row resolves, proof drops, and a
        # deliberately stale in-memory adoption cannot become durable ownership.
        b._sync_epochs(); b._reduce(); b._persist()
        assert visible(b)[second_key[0]]["unresolved"] is False
        assert read_snapshot(b)["streams"] == [] and read_snapshot(b)["resolutions"] == []
        stale = {**visible(b)[second_key[0]], "unresolved": True, "resolved_by": None,
                 "native_step": None, "native_attempt": None, "coverage": []}
        b.retained = {second_key: stale}
        b._persist()
        assert read_snapshot(b)["streams"] == []
        a._sync_epochs(); a._persist()
        assert read_snapshot(a)["resolutions"] == [] and read_snapshot(a)["streams"] == []
        # A final successor reload sees nothing to resurrect.
        d = serving(ObservationStore(a.state_dir, native_root=a.native_root))
        stores.append(d)
        d._load()
        assert visible(d) == {}
        assert read_snapshot(a)["resolutions"] == [] and read_snapshot(b)["resolutions"] == []
    finally:
        finish_all(stores)


@pytest.mark.parametrize("prune_original", [False, True], ids=["final_retirement", "prune_then_retire"])
@pytest.mark.parametrize("shared", [True, False], ids=["delayed_shared_id", "distinct_id_control"])
def test_delayed_wire_competitor_survives_complete_final_cycle(tmp_path, shared, prune_original):
    """WO-F1: B reveals its typed ID only AFTER A's genuine exact return.

    Both are admitted before that return. A's final sync sees B's competition;
    neither row pruning nor final endpoint retirement makes A's wire ID exclusive
    to B. A later independent execution end still resolves/acknowledges B exactly.
    """
    when = [1_800_000_000_000]
    state, root = tmp_path / "state", tmp_path / "native"
    a = serving(ObservationStore(state, native_root=root, clock=lambda: when[0]))
    a._start_live()
    stores = [a]
    try:
        headers = metadata()
        first = exchange(a, headers, session=SESSION,
                         data=frame("response.completed", response={"id": FIRST_WITNESS}))
        a._persist()
        b = serving(ObservationStore(state, native_root=root, clock=lambda: when[0]))
        stores.append(b)
        b._load()
        b._start_live()
        second = exchange(b, headers, session=SESSION, end=False)
        assert second.cell["relay_end_at_ms"] is None
        first_key = (first.base["exchange_id"], 1)
        second_key = (second.base["exchange_id"], 1)
        path, _ = native_file(a, first.base["native_epoch"], first.base["plugin_generation"], [
            {**native(first, "step.started", 1, mid="msg_first"), "observation_seq": 1},
            {**native(first, "reasoning.started", 2, mid="msg_first", response_id=FIRST_WITNESS), "observation_seq": 2},
            {**native(first, "step.streamed", 3, mid="msg_first"), "observation_seq": 3},
        ])
        a._tail_native(); a._reduce(); a._persist()
        owner = visible(a)[first_key[0]]
        assert not owner["unresolved"] and owner["resolved_by"] == "native_provider_return"
        assert owner["native_attempt"] == {"start_event_id": "evt_1", "start_seq": 1}
        b._sync_epochs(); b._tail_native(); b._reduce()
        second.chunk(frame("response.completed", response={"id": FIRST_WITNESS if shared else SECOND_WITNESS}), True)
        second.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
        while not b.jobs.empty():
            b._consume(*b.jobs.get())
        if not shared:
            native_file(b, first.base["native_epoch"], first.base["plugin_generation"], [
                {**native(second, "step.started", 4, mid="msg_second"), "observation_seq": 4},
                {**native(second, "reasoning.started", 5, mid="msg_second", response_id=SECOND_WITNESS), "observation_seq": 5},
                {**native(second, "step.streamed", 6, mid="msg_second"), "observation_seq": 6},
            ], append=True)
            b._tail_native(); b._reduce()
        b._persist()
        if shared:
            assert_unbound_ambiguous(visible(b), second_key)
            assert len(observation_lines(b.snapshot(SESSION), SESSION)) == 1
        else:
            row = visible(b)[second_key[0]]
            assert not row["unresolved"] and row["native_step"]["assistant_message_id"] == "msg_second"
            assert row["native_attempt"] == {"start_event_id": "evt_4", "start_seq": 4}
        a._sync_epochs(); a._tail_native(); a._reduce(); a._persist()
        assert not visible(a)[first_key[0]]["unresolved"], "late competition cannot resurrect A"
        if prune_original:
            when[0] += 2 * 3600_000
            a._prune()
            assert first_key not in a.transport
        # Exact production final-cycle order, then actual endpoint retirement.
        a._sync_epochs(); a._tail_native(); a._reduce(); a._persist(final=True)
        assert read_snapshot(a)["final"] and read_snapshot(a)["streams"] == []
        a.finish()
        b._sync_epochs(); b._tail_native(); b._reduce(); b._persist()
        fresh = serving(ObservationStore(state, native_root=root, clock=lambda: when[0]))
        stores.append(fresh)
        fresh._load(); fresh._tail_native(); fresh._reduce(); fresh._persist()
        if not shared:
            assert not visible(fresh)[second_key[0]]["unresolved"], "resolved live history is not an unresolved ending"
            assert visible(fresh)[second_key[0]]["native_attempt"] == {"start_event_id": "evt_4", "start_seq": 4}
            assert not visible(b)[second_key[0]]["unresolved"]
            b._persist(final=True); b.finish()
            fresh._sync_epochs(); fresh._reduce()
            assert not any(r["unresolved"] for r in visible(fresh).values())
            assert all(r["step_unresolved"] for r in visible(fresh).values())
            return
        assert_unbound_ambiguous(visible(b), second_key)
        assert_unbound_ambiguous(visible(fresh), second_key)
        assert len(observation_lines(fresh.snapshot(SESSION), SESSION)) == 1
        assert {r["exchange_id"] for r in read_snapshot(b)["streams"]} == {second_key[0]}
        assert read_snapshot(fresh)["streams"] == [], "no foreign durable adoption"
        witnesses = read_snapshot(b)["native_checkpoint"]["wire_witnesses"]
        assert {w["exchange_id"] for w in witnesses} == {first_key[0], second_key[0]}
        assert all(set(w) == {"exchange_id", "proxy_attempt", "native_epoch", "session_id", "route",
                               "provider_call_ids", "item_ids", "response_ids"} for w in witnesses)
        # Real independent positive end, not A's native return or a binding guess.
        later = second.base["started_at_ms"] + 1000
        epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
        native_file(fresh, epoch, generation, [{"type": "session.execution.succeeded", "event_id": "evt_later_end",
            "session_id": SESSION, "created": later, "observed_at_ms": later, "observation_seq": 1}])
        fresh._tail_native(); fresh._reduce(); fresh._persist()
        proof = next(p for p in read_snapshot(fresh)["resolutions"] if p["exchange_id"] == second_key[0])
        assert proof["resolved_by"] == "native_execution_end" and proof["event_id"] == "evt_later_end"
        assert proof["native_epoch"] == epoch and proof["plugin_generation"] == generation
        assert proof["session_id"] == SESSION and proof["created"] == later
        assert proof["requires_source_ack"] is True
        assert first_key[0] not in {p["exchange_id"] for p in read_snapshot(fresh)["resolutions"]}
        b._sync_epochs(); b._reduce(); b._persist(final=True)
        assert read_snapshot(b)["streams"] == [] and not visible(b)[second_key[0]]["unresolved"]
        assert proof in read_snapshot(b)["acknowledgements"]
        fresh._sync_epochs(); fresh._persist()
        assert read_snapshot(fresh)["resolutions"] == []
        # Dead-owner compaction may release obsolete dependency-only identities,
        # never the still-unresolved original or its sole positive proof.
        with fresh._state_transaction(exclusive=True):
            snapshots = {p: json.loads(p.read_text()) for p in fresh._snapshot_paths()}
            fresh._compact_dead_snapshots(snapshots, lambda pid: False)
        assert read_snapshot(a)["native_checkpoint"]["wire_witnesses"] == []
        again = ObservationStore(state, native_root=root, clock=lambda: when[0])
        stores.append(again)
        again._load(); again._tail_native(); again._reduce()
        assert visible(again) == {}, "neither original resurrects after proof/dependency release"
    finally:
        finish_all(stores)
