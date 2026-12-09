"""D-1 foundation acceptance. All files are private ext4 fixtures opened through Store, never a live store."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from engine.store import OnceCancelled, OnceRefused, ReadSnapshot, Store, StoreError, WriteRefused


@pytest.fixture
def snapshot_store():
    with Store.memory() as store:
        store.schema("desk", [("CREATE TABLE desk_probe(k INTEGER PRIMARY KEY, v TEXT)",)])
        yield store


def test_snapshot_nesting_and_write_truth_table(snapshot_store, tmp_path):
    store = snapshot_store
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_probe VALUES (1, 'before')")
        with store.read_snapshot() as snap:
            assert snap.read("SELECT v FROM desk_probe")[0][0] == "before"
            with store.read_snapshot() as inner:
                assert inner is snap
            assert not snap._closed
            for sql in ("UPDATE desk_probe SET v='bad'", "CREATE TABLE desk_bad(v)",
                        "PRAGMA user_version=4", "BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT x"):
                with pytest.raises(WriteRefused):
                    snap.read(sql)
            for action in (lambda: store.write("desk"), lambda: store.once("bad"), lambda: store._own()):
                with pytest.raises(StoreError, match="read_snapshot"):
                    with action():
                        pass
            with pytest.raises(StoreError, match="read_snapshot"):
                store.backup(tmp_path / "backup.sqlite3")
            assert store.schema("desk", [("unused",)]) == 1
            with pytest.raises(StoreError, match="read_snapshot"):
                store.schema("desk.new", ["CREATE TABLE desk_new(v)"])
        with pytest.raises(StoreError, match="ended"):
            snap.read("SELECT 1")
        tx.execute("UPDATE desk_probe SET v='after'")
        with pytest.raises(LookupError):
            with store.read_snapshot():
                raise LookupError("inner failure")
        assert store.db.in_transaction
        tx.execute("UPDATE desk_probe SET v='committed'")
    with store.read_snapshot() as snap:
        with store.read_snapshot() as inner:
            assert inner is snap
        assert snap.read("SELECT v FROM desk_probe")[0][0] == "committed"
    with pytest.raises(LookupError):
        with store.read_snapshot():
            raise LookupError("outer failure")
    assert not store.db.in_transaction and store._read_tx is None


def test_snapshot_reader_and_concurrent_wal_generation(tmp_path):
    path = tmp_path / "desk-test.sqlite3"
    with Store.open(path) as first:
        first.schema("desk", [("CREATE TABLE desk_parent(v)", "CREATE TABLE desk_child(v)")])
        with first.write("desk") as tx:
            tx.execute("INSERT INTO desk_parent VALUES ('old')")
            tx.execute("INSERT INTO desk_child VALUES ('old')")
        with Store.reader(path) as reader, Store.open(path) as writer:
            with reader.read_snapshot() as snap:
                assert snap.read("SELECT v FROM desk_parent")[0][0] == "old"
                with writer.write("desk") as tx:
                    tx.execute("UPDATE desk_parent SET v='new'")
                    tx.execute("UPDATE desk_child SET v='new'")
                assert snap.read("SELECT v FROM desk_child")[0][0] == "old"
                with pytest.raises(WriteRefused):
                    snap.read("DELETE FROM desk_child")
            assert reader.read("SELECT v FROM desk_child")[0][0] == "new"


@pytest.mark.parametrize("guard", [lambda snap: False, lambda snap: 0, lambda snap: None])
def test_intent_falsy_guard_rolls_back(snapshot_store, guard):
    store = snapshot_store
    with store.once("intent") as act:
        with pytest.raises(OnceCancelled):
            act.intend({"hello": "world"}, guard=guard)
        assert act.intent is None
    assert store.read("SELECT * FROM engine_once") == []
    assert not store.db.in_transaction


def test_intent_guard_is_read_only_and_inside_writer_lock(snapshot_store):
    store = snapshot_store
    kept = []
    with store.once("intent") as act:
        with pytest.raises(WriteRefused):
            act.intend({}, guard=lambda snap: snap.read("INSERT INTO desk_probe VALUES (1, 'bad')"))
        assert act.intent is None and store.read("SELECT * FROM engine_once") == []

        def guard(snap):
            kept.append(snap)
            assert store.db.in_transaction
            assert snap.read("SELECT COUNT(*) FROM engine_once")[0][0] == 0
            with pytest.raises(StoreError):
                with store.write("desk"):
                    pass
            return True

        assert act.intend({"hello": "world"}, guard=guard) == {"hello": "world"}
    assert len(store.read("SELECT * FROM engine_once")) == 1
    with pytest.raises(StoreError, match="ended"):
        kept[0].read("SELECT 1")
    assert issubclass(OnceCancelled, OnceRefused)
