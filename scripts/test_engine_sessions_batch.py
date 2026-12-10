"""W1-F2 sessions-perf: a batch of session answers costs one grouped read of legs and one of durable close rows.

``Meta.sessions`` and ``Room.sessions`` project many sessions at once (the Manager App's drains); before this unit
every session in the batch asked the index for its leg and its close rows separately (22 request threads on the live
store: 34k queries, 173% CPU). These tests pin the batching and its 100% parity with the per-session answer.
"""
from __future__ import annotations

import json

from engine.meta import Meta, index
from engine.meta import closes as close_state
from engine.room import Room
from fixtures.w1_fixtures import make_meta_store

T0 = 1_800_000_000.0
PROGRAM = "[ap:PROG01]"


def _seed(count=60):
    sessions, legs, closes = [], [], []
    for n in range(count):
        sid = f"ses_{n:04d}" if n % 3 == 0 else f"cc-{n:08d}-0000-0000-0000-000000000000"
        sessions.append({"id": sid, "socket": f"[ap:S{n:05d}]", "created": T0 - n, "recency": T0 - n,
                         "facts": {}, "program": PROGRAM if n % 2 else None})
        legs.append({"socket": f"[ap:S{n:05d}]", "program": PROGRAM if n % 2 else None, "line": f"L{n}",
                     "leg": 1, "title": f"leg {n}", "status": "running" if n % 4 else "done",
                     "dispatched_at": T0 - n, "noted": T0})
        if n % 5 == 0:      # a durable close row, two generations for some, so ordering matters
            for generation in range(1, 2 + (n % 2)):
                closes.append({"session_id": sid, "generation": generation, "close_id": f"close:{sid}:{generation}",
                               "mode": "automatic",
                               "decider": json.dumps({"kind": "keeper", "ref": "t", "attested": False},
                                                    sort_keys=True),
                               "admitted_at": T0 - n - generation,
                               "state": "released" if generation == 1 else "admitted"})
    store = make_meta_store(sessions=sessions)
    close_state.ensure(store)
    with store.write("meta") as tx:
        for leg in legs:
            index.put_leg(tx, leg)
        for row in closes:
            tx.execute("INSERT INTO meta_session_closes(session_id,generation,close_id,mode,decider,admitted_at,state) "
                       "VALUES (?,?,?,?,?,?,?)",
                       (row["session_id"], row["generation"], row["close_id"], row["mode"],
                        row["decider"], row["admitted_at"], row["state"]))
    return store, [s["id"] for s in sessions]


def _counting(store):
    """Every statement the answer issues, in order (the store's authorizer still enforces read-only)."""
    seen, original = [], store.read

    def read(sql, args=()):
        seen.append(" ".join(sql.split()))
        return original(sql, args)

    store.read = read
    return seen, lambda: setattr(store, "read", original)


def test_sessions_reads_the_batchs_legs_and_close_rows_one_grouped_read_each():
    store, ids = _seed()
    seen, restore = _counting(store)
    try:
        views = Meta(store, clock=lambda: T0).sessions(ids)
    finally:
        restore()
    assert len(views) == len(ids)
    leg_reads = [sql for sql in seen if "FROM meta_legs" in sql]
    close_reads = [sql for sql in seen if "FROM meta_session_closes" in sql]
    # one grouped read each, never one query per session (the N+1 this unit removes)
    assert len(leg_reads) == 1 and " IN (" in leg_reads[0] and "socket=?" not in leg_reads[0]
    assert len(close_reads) == 1 and " IN (" in close_reads[0] and "session_id=?" not in close_reads[0]
    assert sum("FROM meta_sessions" in sql for sql in seen) == 1
    store.close()


def test_sessions_is_session_index_only_for_every_one_and_matches_the_grouped_helpers():
    store, ids = _seed()
    meta = Meta(store, clock=lambda: T0)
    view = meta.sessions(ids)
    for sid in ids:
        assert view[sid] == meta.session(sid, index_only=True)          # one answer per question, exactly
    # the grouped helpers are the single reads, id for id
    sockets = [f"[ap:S{n:05d}]" for n in range(len(ids))]
    legs = index.legs_by_socket(store, sockets)
    assert legs == {socket: index.leg(store, socket) for socket in sockets}
    closes = close_state.by_session(store, ids)
    assert closes == {sid: close_state.for_session(store, sid) for sid in ids if close_state.for_session(store, sid)}
    assert any(len(rows) == 2 for rows in closes.values())              # generation order is preserved
    store.close()


def test_sessions_batches_past_one_in_chunk_and_room_projects_the_page_it_read():
    store, ids = _seed(count=520)
    meta = Meta(store, clock=lambda: T0)
    seen, restore = _counting(store)
    try:
        views = meta.sessions(ids)
    finally:
        restore()
    assert len(views) == len(ids)
    assert 1 < sum("FROM meta_sessions" in sql for sql in seen) <= 3    # 520 ids: BATCH=500 chunks, no per-id read
    assert sum("FROM meta_legs" in sql for sql in seen) == 2            # one grouped read per chunk

    room = Room.over(store, clock=lambda: T0)
    page = room.sessions(limit=100)
    assert len(page["items"]) == 100 and page["has_more"] and page["next_cursor"]
    assert [item["id"] for item in page["items"]] == [r["id"] for r in index.sessions(store, limit=100)]
    for item in page["items"][:10]:
        assert item == (room.session(item["id"], index_only=True) or {}).get("data")
    store.close()


def test_a_page_at_the_drain_size_answers_the_whole_index_in_one_call():
    store, ids = _seed(count=120)
    room = Room.over(store, clock=lambda: T0)
    page = room.sessions(limit=1000)
    assert [item["id"] for item in page["items"]] == [r["id"] for r in index.sessions(store)]
    assert not page["has_more"] and page["next_cursor"] is None
    assert page["items"] == [room.session(sid, index_only=True)["data"] for sid in ids]
    store.close()
