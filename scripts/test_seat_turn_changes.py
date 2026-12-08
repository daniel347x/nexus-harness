"""P3 W1.1: held feeds, component cursors and the single version follower."""
import copy
import threading
import time
from types import SimpleNamespace

import pytest

import seat_turn as st
import session_card as sc
from engine.meta import index
from engine.store import Store
from test_seat_turn_card import CC, AGY, OC, Host, fixture_card, engine_row


def test_neon_uses_the_reader_hold_and_complete_through_cursor(monkeypatch):
    body = {"id": AGY, "execution_id": AGY, "version": 8, "card_version": 8,
            "card1": fixture_card(AGY, "neon")}
    host = Host({"store": "neon", "version": 8, "has_more": False, "rows": [body],
                 "writer": {"tick_age_ms": 2}})
    monkeypatch.setattr(st, "_host_client", lambda: host, raising=False)
    got = st.changes({"antigravity": {"store": "neon", "version": 7}}, ids=[AGY], hold_s=2.5)
    assert host.calls == [("antigravity", {"operation": "changes", "since": 7, "limit": 200,
                                          "ids": [AGY], "hold_ms": 2500})]
    assert got["cursor"]["antigravity"] == {"store": "neon", "version": 8}
    assert [c["id"] for c in got["cards"]] == [AGY]
    assert got["writers"]["antigravity"]["tick_age_ms"] == 2


def test_claude_numeric_wait_and_ids_are_not_transport_options(monkeypatch):
    host = Host({"store": "catalog", "version": 9, "has_more": False, "rows": [],
                 "writer": {"tick_age_ms": 4}})
    monkeypatch.setattr(st, "_host_client", lambda: host, raising=False)
    got = st.changes({"claude": {"store": "catalog", "version": 8}}, ids=[CC], hold_s=3)
    assert host.calls == [("changes", {"since": 8, "fields": "card", "limit": 500, "ids": [CC], "wait": 3})]
    assert got["cursor"]["claude"]["version"] == 9


def test_component_reset_alone_restarts_at_zero(monkeypatch):
    replies = iter([{"store": "new", "version": 2, "has_more": False, "rows": []},
                    {"store": "new", "version": 2, "has_more": False, "rows": []}])
    calls = []
    class ResetHost:
        def call(self, method, **params):
            calls.append(params)
            return next(replies)
    monkeypatch.setattr(st, "_host_client", lambda: ResetHost(), raising=False)
    cursor = {"claude": {"store": "old", "version": 99}, "engine": {"identity": "kept", "version": 42}}
    got = st.changes(cursor, ids=[CC], hold_s=0)
    assert got["reset"] == {"claude": True, "antigravity": False, "engine": False}
    assert got["cursor"]["engine"] == cursor["engine"] and calls[1]["since"] == 0
    assert cursor["claude"]["version"] == 99


def test_engine_component_holds_on_data_version_without_a_read_transaction(monkeypatch):
    engine_row()
    with Store.reader() as reader:
        old = index.session_changes(reader)
    observed = threading.Event()
    original = Store.read
    def read(self, sql, args=()):
        if sql == "PRAGMA data_version":
            assert not self.db.in_transaction
            observed.set()
        return original(self, sql, args)
    monkeypatch.setattr(Store, "read", read)
    result = []
    thread = threading.Thread(target=lambda: result.append(st.changes(
        {"engine": {"identity": old["identity"], "version": old["version"]}}, ids=[OC], hold_s=2)))
    thread.start()
    assert observed.wait(1)
    with Store.open() as writer:
        with writer.write("meta") as tx:
            index.put_sessions(tx, [{"id": OC, "backend": "opencode", "facts": {"card1": fixture_card(version=9)}}])
    thread.join(3)
    assert not thread.is_alive() and [c["id"] for c in result[0]["cards"]] == [OC]


def test_spanning_stores_hold_in_parallel_and_drop_late_cursors(monkeypatch):
    entered = threading.Barrier(2)
    release = threading.Event()
    def component(name, cursor, ids, hold_s, stop):
        entered.wait(1)
        if name == "claude":
            release.wait(2)
        else:
            return {"cursor": {"store": "neon", "version": 2}, "cards": [fixture_card(AGY, "neon")],
                    "reset": False, "writer": {"tick_age_ms": 1}}
        return {"cursor": {"store": "catalog", "version": 999}, "cards": [], "reset": False, "writer": {}}
    monkeypatch.setattr(st, "_component_changes", component, raising=False)
    old = {"claude": {"store": "catalog", "version": 1}, "antigravity": {"store": "neon", "version": 1}}
    start = time.monotonic()
    try:
        got = st.changes(old, ids=[CC, AGY], hold_s=2)
        assert time.monotonic() - start < 1
        assert got["cursor"]["claude"] == old["claude"] and got["cursor"]["antigravity"]["version"] == 2
    finally:
        release.set()


def test_single_store_holds_on_the_calling_thread(monkeypatch):
    own = threading.get_ident()
    def component(name, cursor, ids, hold_s, stop):
        assert threading.get_ident() == own and name == "antigravity" and hold_s == 25
        return {"cursor": {"store": "neon", "version": 1}, "cards": [], "reset": False, "writer": {}}
    monkeypatch.setattr(st, "_component_changes", component, raising=False)
    st.changes(None, ids=[AGY], hold_s=100)


def test_follow_reads_initial_card_before_any_hold_and_yields_only_new_versions(monkeypatch):
    now, calls = [0.0], []
    first = fixture_card(AGY, "neon", version=7)
    first["writer"] = {"tick_age_ms": 1, "stalled": False}
    def card(sid):
        calls.append(("card", sid))
        return copy.deepcopy(first)
    def changes(cursor, *, ids, hold_s):
        calls.append(("changes", cursor, ids, hold_s))
        now[0] += 1
        rows = [] if now[0] == 1 else [first, {**first, "version": 8}]
        return {"cursor": {"antigravity": {"store": "fixture", "version": 8}}, "cards": rows,
                "reset": {}, "writers": {}}
    monkeypatch.setattr(st, "card", card, raising=False)
    monkeypatch.setattr(st, "changes", changes, raising=False)
    monkeypatch.setattr(st, "time", SimpleNamespace(monotonic=lambda: now[0]), raising=False)
    assert [c["version"] for c in st.follow(AGY, deadline=2)] == [7, 8]
    assert calls[0] == ("card", AGY) and calls[1][1]["antigravity"]["version"] == 7


@pytest.mark.parametrize("name,count,limit", [("claude", 501, 500), ("antigravity", 201, 200)])
def test_large_selections_are_split_not_refused(monkeypatch, name, count, limit):
    prefix = "cc-" if name == "claude" else "agy-"
    ids = [prefix + f"{n:08x}-1111-4111-8111-111111111111" for n in range(count)]
    calls = []
    class Chunks:
        def call(self, method, **params):
            calls.append(params)
            return {"store": "fixture", "version": 10, "has_more": False, "rows": []}
    monkeypatch.setattr(st, "_host_client", lambda: Chunks(), raising=False)
    st.changes(None, ids=ids, hold_s=0)
    assert sorted(map(len, (p["ids"] for p in calls))) == [1, limit]


def test_empty_hold_refreshes_only_writer_metadata_without_a_heartbeat(monkeypatch):
    now = [0.0]
    initial = fixture_card(AGY, "neon")
    initial["writer"] = {"tick_age_ms": 1, "stalled": False}
    monkeypatch.setattr(st, "card", lambda sid: copy.deepcopy(initial))
    def held(cursor, *, ids, hold_s):
        now[0] = 10
        return {"cursor": cursor, "cards": [], "reset": {},
                "writers": {"antigravity": {"tick_age_ms": 11000, "stalled": True}}}
    monkeypatch.setattr(st, "changes", held)
    monkeypatch.setattr(st, "time", SimpleNamespace(monotonic=lambda: now[0]))
    cards = list(st.follow(AGY, deadline=10))
    assert len(cards) == 1 and cards[0]["version"] == 7
    assert sc.phase(cards[0]) == "unknown"
