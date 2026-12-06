"""Program Core's durable kinds: separate schema, one writer, no read writes."""
import pytest
import json

from engine.meta import index, records
from engine.store import ENGINE_SCHEMA, Store, WriteRefused


def typed(ap="[ap:RECORD]", kind="socket", **kw):
    return {"ap": ap, "kind": kind, "list_version": 1, "program": "[ap:PROGRAM]", "node": "node",
            "carriers": 1, "refs": {"on": "[ap:SPEC]"}, "source": "inferred", "rule": "tag",
            "typed_at": 123.0, "typed_by": None, "created_at": 100.0, "seen_at": 123.0, **kw}


def test_schema_is_independent_additive_and_survives_index_rebuild():
    with Store.memory() as store:
        index.ensure(store)
        records.ensure(store)
        records.ensure(store)
        assert {r["name"]: r["version"] for r in store.read("SELECT * FROM engine_schema")} == {
            "engine": len(ENGINE_SCHEMA), "meta.index": len(index.SCHEMA), "meta.records": 1,
        }                                               # the index's own declared steps (4 since U05's attributed landing)
        with store.write("meta") as tx:
            assert records.put(tx, [typed()]) == 1
            assert records.put(tx, [typed(kind="decision")]) == 0
        index.drop(store)
        assert store.read("SELECT kind FROM meta_records")[0]["kind"] == "socket"
        assert list(store.read("SELECT * FROM meta_records")[0].keys()) == list(records.COLUMNS)
        assert store.read("SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'meta_records_%'")


def test_only_meta_may_write_record_and_retype_tables():
    with Store.memory() as store:
        records.ensure(store)
        for module in ("seats", "sb", "engine"):
            with pytest.raises(WriteRefused):
                with store.write(module) as tx:
                    records.put(tx, [typed()])
            with pytest.raises(WriteRefused):
                with store.write(module) as tx:
                    tx.execute("INSERT INTO meta_retypes(ap,at,by,new) VALUES ('[ap:REC]',1,'Dan','spec')")
        assert not store.read("SELECT * FROM meta_records")
        assert not store.read("SELECT * FROM meta_retypes")


def test_read_api_has_one_canonical_key_and_never_rejudges(monkeypatch):
    with Store.memory() as store:
        records.ensure(store)
        with store.write("meta") as tx:
            records.put(tx, [typed(), typed("[ap:OTHER]", "unknown"),
                             typed("[ap:OUTSIDE]", "page", program=None, node=None, carriers=0)])
        import engine.meta.kinds as kinds
        monkeypatch.setattr(kinds, "classify", lambda *a, **k: pytest.fail("a read re-judged the kind"))
        answer = records.record(store, "[AP:record]")
        assert answer == {**typed(), "family": "work"}
        assert [r["ap"] for r in records.records(store, "program")] == ["[ap:OTHER]", "[ap:RECORD]"]
        assert [r["ap"] for r in records.records(store, "[ap:PROGRAM]", "socket")] == ["[ap:RECORD]"]
        assert [r["ap"] for r in records.unknown(store)] == ["[ap:OTHER]"]
        assert records.record(store, "[ap:ABSENT]") is None
        assert len(records.records(store)) == 3


def test_reads_work_without_tables_and_leave_the_schema_alone(tmp_path):
    path = tmp_path / "fixture.sqlite3"
    with Store.open(path):
        pass
    before = path.read_bytes()
    with Store.reader(path) as store:
        assert records.record(store, "record") is None
        assert records.records(store, "program") == []
        assert records.unknown(store) == []
        assert not records.present(store)
    assert path.read_bytes() == before
    assert records.record(None, "record") is None


def test_unreadable_overlay_supplies_no_stored_answer():
    class Unreadable:
        def read(self, *args):
            raise OSError("cannot read the store")
    assert records.record(Unreadable(), "record") is None
    assert records.records(Unreadable(), "program") == []
    assert records.unknown(Unreadable()) == []


def test_retype_preserves_facts_and_appends_one_atomic_history_row(monkeypatch):
    monkeypatch.setattr(records.time, "time", lambda: 456.0)
    with Store.memory() as store:
        records.ensure(store)
        with store.write("meta") as tx:
            records.put(tx, [typed()])
        changed = records.retype(store, "[AP:record]", "verdict", "Conductor", "The reviewed artifact is a verdict.")
        assert changed == {**typed(kind="verdict", source="retype", typed_at=456.0, typed_by="Conductor", rule=None),
                           "family": "work"}
        history = [dict(row) for row in store.read("SELECT * FROM meta_retypes")]
        assert history == [{"id": 1, "ap": "[ap:RECORD]", "at": 456.0, "by": "Conductor", "old": "socket",
                            "new": "verdict", "why": "The reviewed artifact is a verdict."}]
        assert records.retype(store, "NEWRECORD", "unknown", "Dan", "Not placed yet.")["kind"] == "unknown"
        assert store.read("SELECT old FROM meta_retypes WHERE id=2")[0]["old"] is None


def test_retype_row_rolls_back_if_history_cannot_be_appended(monkeypatch):
    from engine.store import Tx
    with Store.memory() as store:
        records.ensure(store)
        with store.write("meta") as tx:
            records.put(tx, [typed()])
        execute = Tx.execute
        def fail_history(self, sql, args=()):
            if "INSERT INTO meta_retypes" in sql:
                raise RuntimeError("history failure")
            return execute(self, sql, args)
        monkeypatch.setattr(Tx, "execute", fail_history)
        with pytest.raises(RuntimeError, match="history failure"):
            records.retype(store, "record", "decision", "Dan", "An intentional retype.")
        assert records.record(store, "record") == {**typed(), "family": "work"}
        assert not store.read("SELECT * FROM meta_retypes")


def test_removed_list_kind_and_bad_refs_degrade_for_readers():
    with Store.memory() as store:
        records.ensure(store)
        with store.write("meta") as tx:
            records.put(tx, [typed(kind="retired_kind")])
        assert records.record(store, "record")["family"] == "unknown"
        with store.write("meta") as tx:
            tx.execute("UPDATE meta_records SET refs='not JSON'")
        assert records.record(store, "record") is None
