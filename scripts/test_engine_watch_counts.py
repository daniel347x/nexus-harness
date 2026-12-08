"""The Switchboard's one watch-count reader (VXED27 section 18; P3 E2.1).

An unreadable program cannot turn its own background waits, or another program's, into completed turns.
"""
from __future__ import annotations

from collections import Counter
from functools import partial

import pytest

from engine import meta as meta_module
from engine import switchboard
from test_engine_meta import C1, C2, P, QUICK_NOTE, T0, W1, card, meta_indexed

OTHER = "[ap:PROG02]"
OLD_BAD = "cc-55555555-0000-0000-0000-000000000005"
OLD_GOOD = "cc-66666666-0000-0000-0000-000000000006"


@pytest.fixture
def watched_programs(monkeypatch):
    roots = {
        program: {"name": f"{program} Demo #prog", "note": QUICK_NOTE,
                  "registry": [{"number": number, "execution": {"backend": "claude", "id": sid}}
                               for number, sid in enumerate((old, current), 1)]}
        for program, old, current in ((P, OLD_BAD, C1), (OTHER, OLD_GOOD, C2))
    }
    meta = meta_indexed(
        roots=roots,
        claude=[card(OLD_BAD, title=f"{P}-001 · Demo",
                     labels={"kind": "conductor", "conductor_id": OLD_BAD}),
                card(C1, title=f"{P}-002 · Demo",
                     labels={"kind": "conductor", "conductor_id": C1}),
                card(OLD_GOOD, program=OTHER, title=f"{OTHER}-001 · Demo",
                     labels={"kind": "conductor", "conductor_id": OLD_GOOD}),
                card(C2, program=OTHER, title=f"{OTHER}-002 · Demo",
                     labels={"kind": "conductor", "conductor_id": C2}),
                card(W1, program=OTHER, labels={"program": OTHER, "conductor_id": C2})],
    )
    board = switchboard.Switchboard(meta.store, meta=meta)
    for program in roots:
        board.on(program=program, by="test", why="a fixture program", now=T0)
    for sid, program, owner in ((C1, P, f"conductor:{P}"),
                                 (C2, OTHER, f"conductor:{OTHER}"),
                                 (W1, OTHER, f"session:{W1}")):
        board.watch(f"worker-for-{sid}", program=program, owner=owner,
                    by=OLD_BAD if sid == C1 else sid, now=T0)
    original = meta.program
    reads = []

    def program(handle, **kwargs):
        reads.append(handle)
        if handle == P:
            raise ConnectionError("this program cannot be read")
        return original(handle, **kwargs)

    monkeypatch.setattr(meta, "program", program)
    return meta, board, reads


@pytest.mark.parametrize("sid", [C1, C2, W1], ids=["unreadable conductor", "readable conductor", "session owner"])
def test_one_unreadable_program_does_not_zero_owned_watches(watched_programs, sid):
    meta, _board, _reads = watched_programs
    assert switchboard.owned_watches(sid, store=meta.store, meta=meta) == 1


@pytest.mark.parametrize("sid", [C1, C2, W1], ids=["unreadable conductor", "readable conductor", "session owner"])
def test_meta_host_rows_keep_the_same_owned_wait(watched_programs, sid):
    # P3 E2.1: a host row's reading is its card/1 through rules' one table, with Program Core's watched claim beside it
    # (facts.watched, the owner's count), never a second projection of its own
    meta, _board, _reads = watched_programs
    raw = {k: v for k, v in meta.feeds["claude"].cards[sid].items() if k != "_v"}
    meta.feeds["claude"].put({**raw, "recency": T0 + 1})              # its card moved: the step reads it again
    assert meta.step(T0 + 1)["errors"] == []
    row = meta_module.index.session(meta.store, sid)
    assert row["facts"]["watched"] == 1
    assert meta_module.rules.reading(row["facts"]["card1"], watched=row["facts"]["watched"]) == "waiting"
    assert meta.session(sid).state.value == meta.session(sid, fresh=True).state.value == "waiting"
    assert meta.sessions([C1, C2, W1], fresh=True)[sid].state.value == "waiting"


def test_batch_and_one_session_counts_agree_with_a_handed_over_unreadable_program(watched_programs, monkeypatch):
    meta, _board, reads = watched_programs
    assert meta_module.index.session(meta.store, C1)["conductor"] == C1
    assert meta_module.index.session(meta.store, OLD_BAD)["conductor"] == OLD_BAD
    queries = []
    read = meta.store.read

    def counted(sql, *args, **kwargs):
        queries.append(sql)
        return read(sql, *args, **kwargs)

    monkeypatch.setattr(meta.store, "read", counted)
    events = meta.store.events()
    reads.clear()
    counts = switchboard.owned_watch_counts(store=meta.store, meta=meta)
    assert counts == {C1: 1, OLD_BAD: 1, C2: 1, W1: 1}
    assert Counter(reads) == {P: 1, OTHER: 1}
    assert sum("FROM sb_watches" in sql for sql in queries) == 1
    assert sum("FROM sb_switch" in sql for sql in queries) == 1
    assert sum("FROM sb_commitments" in sql for sql in queries) == 1
    assert meta.store.events() == events
    for sid in (C1, OLD_BAD, C2, OLD_GOOD, W1, "ses_unrelated"):
        expected = counts.get(sid, 0)
        assert switchboard.owned_watches(sid, store=meta.store, meta=meta) == expected
        narrowed = switchboard.owned_watch_counts(store=meta.store, meta=meta, session=sid)
        assert narrowed == ({sid: expected} if expected else {})
    assert switchboard.owned_watches(None, store=meta.store, meta=meta) == 0


def test_a_recovered_program_counts_only_its_current_conductor_again(watched_programs, monkeypatch):
    meta, _board, _reads = watched_programs
    monkeypatch.setattr(meta, "program", meta_module.Meta.program.__get__(meta))
    assert switchboard.owned_watch_counts(store=meta.store, meta=meta) == {C1: 1, C2: 1, W1: 1}
    assert switchboard.owned_watches(OLD_BAD, store=meta.store, meta=meta) == 0
    assert switchboard.owned_watches(OLD_GOOD, store=meta.store, meta=meta) == 0


def test_the_existing_delivery_switch_state_and_commitment_filters_are_unchanged(watched_programs):
    from engine.switchboard import commitments, return_lanes, watches

    meta, board, _reads = watched_programs
    store = meta.store

    def watch(name, **kwargs):
        return watches.open_row(store, target=name, program=OTHER, owner=f"session:{W1}",
                                now=T0, **kwargs)

    watch("mirror", mode="mirror", rule="doorbell")
    closed = watch("closed", mode="deliver", rule="doorbell")
    watches.close_row(store, closed["id"], now=T0)
    rang = watch("rang", mode="deliver", rule="doorbell")
    with store.write("sb") as tx:
        tx.execute("UPDATE sb_watches SET state='rang' WHERE id=?", (rang["id"],))
    watch("no rule", mode="deliver")
    watch("return", mode="deliver", rule=return_lanes.RETURN_WATCH_RULE)
    watch("unarmed custom", mode="deliver", rule="author_to_worker")
    armed = watch("armed custom", mode="deliver", rule="author_to_worker")
    commitment = commitments.make(store, program=OTHER, socket="[ap:SOCK99]", watch=armed["id"],
                                  agent=None, command=None, made_by=C2, now=T0)
    watches.open_row(store, target="Manager duty", program=OTHER, owner="manager", mode="deliver",
                     rule="doorbell", now=T0)
    watches.open_row(store, target="standing role", program=OTHER, owner="role:inbox", mode="deliver",
                     rule="doorbell", now=T0)
    watches.open_row(store, target="not opted in", program="[ap:PROG03]", owner=f"session:{W1}",
                     mode="deliver", rule="doorbell", now=T0)
    assert switchboard.owned_watch_counts(store=store, meta=meta) == {C1: 1, OLD_BAD: 1, C2: 1, W1: 5}
    commitments.cancel(store, commitment["id"], now=T0)
    assert switchboard.owned_watches(W1, store=store, meta=meta) == 4
    board.off(program=OTHER, by="test", why="the program is off", now=T0)
    assert switchboard.owned_watch_counts(store=store, meta=meta) == {C1: 1, OLD_BAD: 1}
    board.off(by="test", why="the global switch is off", now=T0)
    assert switchboard.owned_watch_counts(store=store, meta=meta) == {}


def test_an_unavailable_program_index_does_not_erase_readable_programs(watched_programs, monkeypatch):
    meta, _board, _reads = watched_programs
    sessions = meta_module.index.sessions

    def unread(store, **kwargs):
        if kwargs.get("program") == P:
            raise ConnectionError("this program's index cannot be read")
        return sessions(store, **kwargs)

    monkeypatch.setattr(meta_module.index, "sessions", unread)
    assert switchboard.owned_watch_counts(store=meta.store, meta=meta) == {C2: 1, W1: 1}


def test_no_watch_store_still_counts_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "no engine"))
    assert switchboard.owned_watch_counts() == {}
    assert switchboard.owned_watches(C1) == 0
    with switchboard.Store.memory() as store:
        assert switchboard.owned_watch_counts(store=store) == {}


def test_meta_and_the_single_reader_call_the_owners_one_batch_seam(watched_programs, monkeypatch):
    meta, _board, _reads = watched_programs
    seen = []

    def counts(**kwargs):
        seen.append(kwargs)
        return {C1: 3, C2: 2, W1: 4}

    monkeypatch.setattr(switchboard, "owned_watch_counts", counts)
    assert not hasattr(meta_module, "_owned_watches") and not hasattr(meta_module, "_watch_counts")   # no copy in Meta
    assert switchboard.owned_watches(C1, store=meta.store, meta=meta) == 3
    assert seen == [{"store": meta.store, "meta": meta, "session": C1}]
    seen.clear()
    assert meta.session(C1, fresh=True).state.value == "waiting"      # one session's card: the reader narrowed to it
    assert seen == [{"store": meta.store, "meta": meta, "session": C1}]
    seen.clear()
    assert all(v.state.value == "waiting" for v in meta.sessions([C1, C2, W1], fresh=True).values())
    assert seen == [{"store": meta.store, "meta": meta}]
    seen.clear()
    meta.claims([C1, C2, W1])
    assert seen == [{"store": meta.store, "meta": meta}]
    seen.clear()
    for sid in (C1, C2, W1):
        meta.feeds["claude"].put({**meta.feeds["claude"].session(sid), "recency": T0 + 1})
    assert meta.step(T0 + 1)["errors"] == []
    assert seen == [{"store": meta.store, "meta": meta}]
    rows = {sid: meta_module.index.session(meta.store, sid) for sid in (C1, C2, W1)}
    assert {sid: row["facts"]["watched"] for sid, row in rows.items()} == {C1: 3, C2: 2, W1: 4}   # the owner's answer
    assert all(meta_module.rules.reading(row["facts"]["card1"], watched=row["facts"]["watched"]) == "waiting"
               for row in rows.values())


def test_runtime_callers_keep_waiting_on_the_same_failed_program_answer(watched_programs, monkeypatch):
    from contextlib import contextmanager
    import oc_claude
    import seat_turn
    from engine.store import Store
    from test_turn_end_on_card import phase_card

    meta, board, _reads = watched_programs
    reader = partial(switchboard.owned_watches, store=meta.store, meta=meta)
    monkeypatch.setattr(switchboard, "owned_watches", reader)
    for sid in (C1, C2):
        assert ("watches", "1 open Switchboard watch(es)") in oc_claude._busy_items(
            {"execution_id": sid, "owner": "host", "state": "ready", "native_session_state": "idle"})
    agy = "agy-77777777-0000-4000-8000-000000000007"
    board.watch("Neon worker", program=OTHER, owner=f"session:{agy}", by=agy, now=T0)
    sid = "ses_open_code"
    board.watch("OpenCode worker", program=OTHER, owner=f"session:{sid}", by=sid, now=T0)
    meta.feeds["opencode"].sessions[sid] = {
        "id": sid, "title": sid, "time": {"created": (T0 + 1) * 1000, "updated": (T0 + 1) * 1000},
        "metadata": {"program": OTHER, "kind": "seat"},
    }
    raw_c1 = {k: v for k, v in meta.feeds["claude"].cards[C1].items() if k != "_v"}
    meta.feeds["claude"].put({**raw_c1, "recency": T0 + 1})
    assert meta.step(T0 + 1)["errors"] == []
    assert switchboard.owned_watches(agy, store=meta.store, meta=meta) == 1
    with meta.store.write("meta") as tx:
        meta_module.index.put_sessions(tx, [{
            "id": agy, "backend": "antigravity", "program": OTHER, "role": "worker", "updated_at": T0 + 1,
            "facts": {"card1": phase_card("done", "neon", agy),
                      "watched": switchboard.owned_watches(agy, store=meta.store, meta=meta)},
        }])

    @contextmanager
    def _reader(*_a, **_kw):
        yield meta.store

    monkeypatch.setattr(Store, "reader", staticmethod(_reader))
    monkeypatch.setattr(seat_turn, "_stored_evidence", lambda *a, **k: {})
    monkeypatch.setattr(seat_turn, "_engine_writer", lambda _s: {"tick_age_ms": 1, "stalled": False})
    assert seat_turn.turn_end(C1, record=phase_card("done", "claude", C1)).phase == "waiting"
    assert seat_turn.turn_end(agy, record=phase_card("done", "neon", agy)).phase == "waiting"
    assert seat_turn.turn_end(sid).phase == "waiting"
