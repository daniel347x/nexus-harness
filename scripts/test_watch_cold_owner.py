"""Audit 2 A2: the watch owner cannot recursively enter its unindexed program's cold reader.

All sources and stores are in memory. Default readers are intercepted before I/O, and recursive cold entries stop
after two, not at Python's recursion limit. These tests run against both the released and held E2.1 row shapes.
"""
from __future__ import annotations

from collections import Counter

import pytest

import session_card as sc
from engine import meta as module
from engine import switchboard
from engine.meta import feeds as F, index
from engine.store import Store
from engine.switchboard import watches
from test_engine_meta import C1, P, T0, W1, build, card

SOCKET = "[ap:SOCK01]"
OLD = "cc-55555555-0000-0000-0000-000000000005"


def stored_claude(sid, *, socket=None, parent=None):
    labels = {"kind": "conductor", "conductor_id": sid, "lifetime_class": "conductor"}
    stored = sc.card(id=sid, runtime="claude", generation=1, lifetime_class="conductor",
                     identity={"program": P, "socket": socket, "parent": parent}, labels=labels,
                     process={"state": "alive"}, turn={"state": "idle"},
                     episode={"state": "closed", "outcome": "succeeded"},
                     work={"coverage": "complete", "wake": "none"}, updated_at=T0,
                     store={"kind": "host_claude", "identity": "store-1"})
    # Include the stored-row compatibility form for the held branch before H2.1-wire is merged. This fixture is not
    # the separate production flat-row proof that activation owes.
    raw = card(sid, socket=socket, parent=parent, labels=labels, card1=stored)
    return {**raw, "card": raw, "version": 1, "record_rowid": 1, "session_rowid": 1, "resident": 1}


@pytest.fixture
def cold_owner(monkeypatch, tmp_path):
    meta, feeds, _clock = build()
    mem = F.MemoryAntigravity()
    feeds["antigravity"] = F.HostAntigravity(mem)
    meta.feeds["antigravity"] = feeds["antigravity"]
    feeds["claude"].put(stored_claude(C1, socket=SOCKET))
    feeds["records"].sockets[SOCKET] = {"name": "A fixture socket", "note": "", "id": "socket-uuid"}
    index.ensure(meta.store)
    with meta.store.write("meta") as tx:
        # A program row may be absent while its member rows survived index recovery.
        index.put_sessions(tx, [{"id": sid, "backend": "claude", "program": P, "conductor": sid,
                                 "created": T0, "facts": {}} for sid in (OLD, C1)])
    board = switchboard.Switchboard(meta.store, meta=meta)
    board.on(program=P, by="test", why="An isolated opted-in program.", now=T0)
    watches.open_row(meta.store, target="ses_fixture_worker", program=P, owner=f"conductor:{P}",
                     by=OLD, mode="deliver", rule="doorbell", now=T0)
    assert index.program(meta.store, P) is None
    reads, readers, metas, entries = [], [], [], []

    def count_read(name, verb):
        real = getattr(feeds[name], verb)

        def counted(*a, **kw):
            reads.append((name, verb))
            return real(*a, **kw)
        monkeypatch.setattr(feeds[name], verb, counted)

    for name in ("claude", "opencode", "antigravity"):
        count_read(name, "select")
    count_read("records", "root")
    present = tmp_path / "isolated-engine-file"
    present.touch()
    monkeypatch.setattr("engine.store.default_path", lambda: present)

    def reader(cls):
        readers.append("default reader")
        return meta.store

    monkeypatch.setattr(Store, "reader", classmethod(reader))
    monkeypatch.setattr(Store, "close", lambda self: None)
    init = module.Meta.__init__

    def isolated_init(self, store, seats=None, **kwargs):
        metas.append("default Meta")
        init(self, store, seats, feeds=feeds, clock=lambda: T0)

    monkeypatch.setattr(module.Meta, "__init__", isolated_init)
    cold = module.Meta._fresh_program

    class ReenteredColdProgram(BaseException):
        """Stop the defective trace before repeated source fan-out or a recursion-limit failure."""

    def bounded(self, handle):
        entries.append(handle)
        if len(entries) > 1:
            raise ReenteredColdProgram("The watch owner recursively entered the same cold program.")
        return cold(self, handle)

    monkeypatch.setattr(module.Meta, "_fresh_program", bounded)
    yield meta, feeds, reads, readers, metas, entries, ReenteredColdProgram


@pytest.mark.parametrize("start", ("owner", "program", "socket", "keeper"))
def test_unindexed_watch_owner_and_real_cold_rows_complete_without_live_escape(cold_owner, start):
    meta, _feeds, reads, readers, metas, entries, reentered = cold_owner
    try:
        counts = switchboard.owned_watch_counts(store=meta.store, meta=meta)
        assert reads == [] and entries == [], "owner attribution must use the index, never cold source reads"
        assert counts == {OLD: 1, C1: 1}
        if start == "program":
            assert meta.program(P).conductor["session"] == C1
        elif start == "socket":
            assert [s.id for s in meta.socket(SOCKET).sessions] == [C1]
        elif start == "keeper":
            assert meta.step(T0)["errors"] == []
    except reentered as error:
        pytest.fail(str(error))
    assert readers == [] and metas == [], "a row conversion must not open the default live store or live-fed Meta"
    assert entries == ([P] if start == "program" else [])
    if start in ("program", "socket"):
        assert Counter(reads)[("claude", "select")] == 1
        assert Counter(reads)[("opencode", "select")] == 1
        assert Counter(reads)[("antigravity", "select")] == 1
        assert Counter(reads)[("records", "root")] == (1 if start == "program" else 0)


@pytest.mark.parametrize("path", ("program selection", "registry fallback", "socket selection", "ancestor fetch"))
def test_cold_row_conversions_keep_the_enclosing_store_and_reader(monkeypatch, path):
    meta, feeds, _ = build()
    feeds["claude"].put(stored_claude(C1, socket=SOCKET))
    feeds["records"].sockets[SOCKET] = {"name": "A fixture socket", "note": ""}
    index.ensure(meta.store)
    seen = []
    real = switchboard.owned_watch_counts

    def owned(**kwargs):
        seen.append(kwargs)
        # Even the defective call is kept offline: record the escape rather than opening the default store.
        return real(**kwargs) if kwargs.get("store") is meta.store and kwargs.get("meta") is meta else {}

    monkeypatch.setattr(switchboard, "owned_watch_counts", owned)
    if path == "registry fallback":
        monkeypatch.setattr(feeds["claude"], "select", lambda *a: [])
        assert meta.program(P).conductor["session"] == C1
    elif path == "program selection":
        assert meta.program(P).conductor["session"] == C1
    elif path == "socket selection":
        assert meta.socket(SOCKET).sessions[0].id == C1
    else:
        child = {"id": W1, "facts": {"id": W1, "parentID": C1}}
        meta._owners({W1: child}, fetch=True)
    # E2.1's pure row builders may make no count call (the documented whole-program display exception). Where a
    # count belongs to the row conversion, it must use this Meta, never a per-row live reader.
    assert all(call.get("store") is meta.store and call.get("meta") is meta for call in seen)
    meta.store.close()
