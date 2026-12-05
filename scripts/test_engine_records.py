"""Program Core's durable kinds: separate schema, one writer, no read writes."""
import pytest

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
            "engine": len(ENGINE_SCHEMA), "meta.index": 3, "meta.records": 1,
        }
        with store.write("meta") as tx:
            assert records.put(tx, [typed()]) == 1
            assert records.put(tx, [typed(kind="decision")]) == 0
        index.drop(store)
        assert store.read("SELECT kind FROM meta_records")[0]["kind"] == "socket"
        columns = store.read("PRAGMA table_info(meta_records)")
        assert [r["name"] for r in columns] == list(records.COLUMNS)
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
