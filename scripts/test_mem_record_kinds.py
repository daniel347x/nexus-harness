"""The Desk reads a stored record kind without depending on Program Core's store."""
import sys
import sqlite3
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from engine.store import Store
from memory import labels


@pytest.fixture(autouse=True)
def optional_store(monkeypatch):
    opened = Mock(return_value=Mock())
    callbacks = []
    monkeypatch.setattr(labels, "_KIND_STORE", None)
    monkeypatch.setattr(labels, "_KIND_STORE_TRIED", False)
    monkeypatch.setattr(Store, "reader", opened)
    monkeypatch.setattr(labels.atexit, "register", callbacks.append)
    return SimpleNamespace(opened=opened, callbacks=callbacks)


def stub_record(monkeypatch, read):
    api = ModuleType("engine.meta.records")
    api.record = read
    monkeypatch.setitem(sys.modules, api.__name__, api)


@pytest.mark.parametrize(("stored", "expected"), [
    ("program", "root"), ("skyview", "skyview"), ("spec", "spec"), ("brief", "spec"),
    ("card", "card"), ("conductor_state", "state"), ("ledger", "state"), ("scope", "other"),
    ("socket", "result"), ("decision", "decision"), ("consolidation", "result"),
    ("audit", "other"), ("verdict", "result"), ("report", "result"), ("human", "for-human"),
    ("steer", "steer"), ("qa", "boom-answer"), ("log", "other"), ("note", "detail"),
])
def test_stored_kind_overrides_title_tags_and_path(monkeypatch, stored, expected):
    seen = []
    stub_record(monkeypatch, lambda store, ap: seen.append(ap) or {"kind": stored})
    assert labels.kind_of_title("[ap:OWN123] ⚖️ DECISION · stale title",
                                ["prog-result"], "CARD.md") == expected
    assert seen == ["[ap:OWN123]"]
    assert expected in labels.KINDS[3]


@pytest.mark.parametrize(("title", "expected_ap"), [
    ("[ap:abc] ⚖️ RESULT · about [ap:CITED1]", "[ap:ABC]"),
    ("  [AP:AbC123xyz] ⚖️ RESULT · about [ap:CITED1]", "[ap:ABC123XYZ]"),
    ("⚖️ [AP:aBc] RESULT · about [ap:CITED1]", "[ap:ABC]"),
    ("ℹ️ [ap:abc] ⚖️ RESULT · about [ap:CITED1]", "[ap:ABC]"),
    ("⚖️ RESULT · about [ap:CITED1]", None),
    ("[ap:ab] ⚖️ RESULT · about [ap:CITED1]", None),
])
def test_only_the_own_leading_id_reaches_the_store(monkeypatch, optional_store, title, expected_ap):
    seen = []
    stub_record(monkeypatch, lambda store, ap: seen.append(ap) or {"kind": "verdict"})
    assert labels.kind_of_title(title, ["prog-result"]) == "result"
    assert seen == ([expected_ap] if expected_ap else [])
    assert optional_store.opened.call_count == bool(expected_ap)


@pytest.mark.parametrize("row", [
    None, {}, {"kind": "unknown"}, {"kind": "page"}, {"kind": "not-a-record-kind"},
    {"kind": None}, {"kind": []}, [],
])
def test_absent_unknown_outside_or_malformed_rows_use_workflowy(monkeypatch, row):
    stub_record(monkeypatch, lambda store, ap: row)
    assert labels.kind_of_title("[ap:ABC] ⚖️ FINAL · a scope") == "result"
    assert labels.kind_of_title("[ap:ABC] 📎 Detail") == "detail"


@pytest.mark.parametrize("failure", [ImportError, OSError, LookupError, RuntimeError])
@pytest.mark.parametrize("stage", ["open", "read"])
def test_store_read_or_lookup_errors_use_workflowy(monkeypatch, optional_store, capsys, failure, stage):
    def fail(store, ap):
        raise failure("The optional store cannot be read.")
    stub_record(monkeypatch, fail)
    if stage == "open":
        optional_store.opened.side_effect = failure("The optional store cannot be opened.")
    assert labels._stored_kind("[ap:OWN123]") is None
    assert labels.kind_of_title("[ap:OWN123] ⚖️ GO · review") == "result"
    assert optional_store.opened.call_count == 1
    assert len(optional_store.callbacks) == (stage == "read")
    assert capsys.readouterr().out == ""


def test_missing_program_core_import_uses_workflowy(monkeypatch):
    monkeypatch.setitem(sys.modules, "engine.meta.records", None)
    assert labels._stored_kind("[ap:OWN123]") is None
    assert labels.kind_of_title("[ap:OWN123] ⚖️ CONSOLIDATION · FINAL") == "result"


@pytest.mark.parametrize(("title", "tags"), [
    ("⚖️ RESULT · work", []), ("⚖ RESULT · work", []), ("RESULT · work", []),
    ("⚖️ GO · review", []), ("⚖️ NO-GO · review", []), ("⚖️ AMEND · review", []),
    ("⚖️ CONSOLIDATION · FINAL", []), ("⚖️ FINAL · a scope", []),
    ("⚖️ PREFIX · a scope", []),
    ("⚖️ A renamed result", ["#prog-result"]),
    ("⚖️ A renamed result", ["prog-result--expand"]),
    ("⚖️ A renamed verdict", ["#prog-verdict"]),
    ("[ap:ABC] ⚖️ RESULT · work", []),
    ("[ap:ABCDEFGHIJK] ⚖️ FINAL · a scope", []),
    ("⚖️ [ap:abc] RESULT · about [ap:CITED1]", []),
    ("ℹ️ [ap:abc] ⚖️ FINAL · about [ap:CITED1]", []),
])
def test_results_verdicts_and_finals_are_not_decisions_without_a_store(monkeypatch, title, tags):
    monkeypatch.setitem(sys.modules, "engine.meta.records", None)
    assert labels.kind_of_title(title, tags) == "result"


def test_stored_kind_reaches_both_text_and_json_hits(monkeypatch):
    stub_record(monkeypatch, lambda store, ap: {"kind": "consolidation"})
    hit = {"level": 3, "title": "[ap:OWN123] ⚖️ DECISION · stale title",
           "ref": "wf:fixture¶0"}
    assert labels.label(hit) == "L3·result"
    assert labels.hit_json(hit)["kind"] == "result"


def test_real_meta_records_row_is_read_with_one_handle_and_closed_at_exit(optional_store):
    from engine.meta import records
    store = Store.memory()
    try:
        records.ensure(store)
        with store.write("meta") as tx:
            records.put(tx, [{"ap": "[ap:OWN123]", "kind": "verdict", "list_version": 1,
                              "source": "backfill", "typed_at": 1}])
        optional_store.opened.return_value = store
        changes = store.db.total_changes
        title = "⚖️ [AP:own123] DECISION · stale title · cites [ap:OTHER1]"
        assert labels.kind_of_title(title) == "result"
        assert labels.kind_of_title(title) == "result"
        assert store.db.total_changes == changes
        records.retype(store, "[ap:OWN123]", "spec", "test fixture", "A deliberate new kind.")
        changes = store.db.total_changes
        assert labels.kind_of_title(title) == "spec"  # The connection is reused, not the row's answer.
        assert store.db.total_changes == changes
        optional_store.opened.assert_called_once_with()
        assert len(optional_store.callbacks) == 1
        optional_store.callbacks[0]()
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            store.read("SELECT * FROM meta_records")
    finally:
        store.close()
