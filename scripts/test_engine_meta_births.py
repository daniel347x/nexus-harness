"""Birth facts use the real meta table and the existing journal and step writer."""
import json

import pytest

import oc_meta
from engine.meta import feeds as feed_rules, index, records
from engine.store import Store
from test_engine_meta_record_typing import tracked
from test_engine_meta import P, T0
from test_engine_records import typed


def line(ap="BORN", word="decision", **kw):
    birth = {"node": "new-node", "ap": f"[ap:{ap}]", "record_kind": word,
             "refs": {"on": "[ap:SPEC]", "custom": "kept as given"}, "derived_from": None}
    return {"kind": "create", "seam": "anchor.point.capture", "outcome": "accepted",
            "parent": "root-uuid", "target": "new-node", "ancestors": ["root-uuid"],
            "t": T0 + 1, "caller": {"session": "creator"}, "births": [{**birth, **kw}]}


@pytest.mark.parametrize("source", [None, "inferred", "backfill", "retype", "birth"])
def test_step_birth_replace_rule_and_provenance(source):
    meta, feeds = tracked()
    assert isinstance(meta.store, Store) and meta.store.path is None
    records.ensure(meta.store)
    if source:
        with meta.store.write("meta") as tx:
            records.put(tx, [typed(ap="[ap:BORN]", kind="note", source=source)])
    feeds["journal"].append(line())
    report = meta.step(T0 + 5)
    row = records.record(meta.store, "born")
    if source in ("retype", "birth"):
        assert row["kind"] == "note" and row["source"] == source
    else:
        assert row["kind"] == "decision" and row["source"] == "birth" and row["rule"] == "birth"
        assert row["program"] == P and row["created_at"] == T0 + 1
        assert row["node"] == "new-node" and json.loads(row["typed_by"]) == {"session": "creator"}
        assert row["refs"] == {"on": "[ap:SPEC]", "custom": "kept as given"}
    assert any("second birth" in e for e in report["errors"]) == (source == "birth")
    assert not meta.store.read("SELECT * FROM meta_retypes")


def test_unknown_word_is_kept_and_derivative_copies_stored_kind_in_order():
    meta, feeds = tracked()
    records.ensure(meta.store)
    records.retype(meta.store, "source", "human", "Dan", "intentional source kind")
    feeds["journal"].append(line("UNLISTED", "future_kind"))
    feeds["journal"].append(line("DERIVED", None, derived_from="[AP:source]"))
    feeds["journal"].append(line("CHILD", None, derived_from="[ap:DERIVED]"))
    assert meta.step(T0 + 5)["errors"] == []
    assert records.unknown(meta.store)[0]["rule"] == "birth:future_kind"
    for ap in ("derived", "child"):
        assert records.record(meta.store, ap)["kind"] == "human"
        assert records.record(meta.store, ap)["rule"] == "derived"
        assert records.record(meta.store, ap)["source"] == "birth"


def test_old_lines_and_unreadable_births_leave_inference_running():
    meta, feeds = tracked()
    feeds["records"].roots[P]["children"] = [{"id": "child", "name": "[ap:GUESSED] Name #prog-human"}]
    old = line()
    old.pop("births")
    feeds["journal"].append(old)
    feeds["journal"].append(line("BROKEN", "Not a word"))
    feeds["journal"].append(line("KINDLESS", None))
    assert any("birth unreadable" in e for e in meta.step(T0 + 5)["errors"])
    assert records.record(meta.store, "guessed")["source"] == "inferred"
    assert records.record(meta.store, "born") is None
    assert records.record(meta.store, "broken") is None and records.record(meta.store, "kindless") is None
    assert index.cursors(meta.store)["workflowy"]["cursor"] == feeds["journal"].end()


def test_feed_preserves_births_and_skips_non_object_lines():
    port = feed_rules.MemoryJournal([None, line()])
    read = feed_rules.read_journal(port, "memory:0")
    assert read.items == [line()] and read.cursor == "memory:2"
    assert feed_rules.read_journal(port, None).items == []


def test_extract_birth_and_kindless_use_destination_ancestry():
    meta, feeds = tracked()
    destination = "[ap:DESTINATION]"
    meta.snapshot = lambda: (None, [
        {"id": "root-uuid", "name": f"{P} Source #prog-root"},
        {"id": "destination", "name": f"{destination} Destination #prog-root"}])
    feeds["journal"].append({**line("EXTRACTED"), "kind": "extract",
                             "parent_ancestors": ["destination"]})
    assert meta.step(T0 + 5)["errors"] == []
    assert records.record(meta.store, "extracted")["program"] == destination
    feeds["journal"].append({**line("KINDLESS", None), "kind": "extract",
                             "parent_ancestors": ["destination"]})
    value = oc_meta.kindless(meta)
    assert value["creators"][0]["births"][0]["program"] == destination


def test_kindless_is_grouped_filtered_and_read_only(monkeypatch, capsys):
    meta, feeds = tracked()
    meta.snapshot = lambda: (None, [{"id": "root-uuid", "name": f"{P} Program #prog-root"}])
    feeds["journal"].append(line("ONE", None))
    feeds["journal"].append({**line("OLD", None), "t": T0 - 100})
    feeds["journal"].append(line("DERIVED", None, derived_from="[ap:SOURCE]"))
    feeds["journal"].append({**line("OUTSIDE", None), "ancestors": []})
    feeds["journal"].append(line("TYPED", "socket"))
    monkeypatch.setattr(oc_meta, "open_meta", lambda: meta)
    before = list(meta.store.read("SELECT * FROM meta_records")) if records.present(meta.store) else []
    assert oc_meta.main(["kindless", "--since", str(T0), "--json"]) == 0
    value = json.loads(capsys.readouterr().out)
    assert value["count"] == 1 and value["errors"] == []
    assert value["creators"][0]["caller"] == {"session": "creator"}
    assert value["creators"][0]["births"][0]["ap"] == "[ap:ONE]"
    assert (list(meta.store.read("SELECT * FROM meta_records")) if records.present(meta.store) else []) == before
