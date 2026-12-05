"""The Desk reads a stored record kind without depending on Program Core's store."""
import sys
from types import ModuleType

import pytest

from memory import labels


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
    stub_record(monkeypatch, lambda ap: seen.append(ap) or {"kind": stored})
    assert labels.kind_of_title("[ap:OWN123] ⚖️ DECISION · stale title",
                                ["prog-result"], "CARD.md") == expected
    assert seen == ["[ap:OWN123]"]
    assert expected in labels.KINDS[3]


@pytest.mark.parametrize(("title", "expected_ap"), [
    ("[ap:abc] ⚖️ RESULT · about [ap:CITED1]", "[ap:ABC]"),
    ("  [AP:AbC123xyz] ⚖️ RESULT · about [ap:CITED1]", "[ap:ABC123XYZ]"),
    ("⚖️ RESULT · about [ap:CITED1]", None),
    ("[ap:ab] ⚖️ RESULT · about [ap:CITED1]", None),
])
def test_only_the_own_leading_id_reaches_the_store(monkeypatch, title, expected_ap):
    seen = []
    stub_record(monkeypatch, lambda ap: seen.append(ap) or {"kind": "verdict"})
    assert labels.kind_of_title(title, ["prog-result"]) == "result"
    assert seen == ([expected_ap] if expected_ap else [])


@pytest.mark.parametrize("row", [
    None, {}, {"kind": "unknown"}, {"kind": "page"}, {"kind": "not-a-record-kind"},
    {"kind": None}, {"kind": []}, [],
])
def test_absent_unknown_outside_or_malformed_rows_use_workflowy(monkeypatch, row):
    stub_record(monkeypatch, lambda ap: row)
    assert labels.kind_of_title("[ap:ABC] ⚖️ FINAL · a scope") == "result"
    assert labels.kind_of_title("[ap:ABC] 📎 Detail") == "detail"


@pytest.mark.parametrize("failure", [ImportError, OSError, LookupError, RuntimeError])
def test_store_read_or_lookup_errors_use_workflowy(monkeypatch, failure):
    def fail(ap):
        raise failure("The optional store cannot be read.")
    stub_record(monkeypatch, fail)
    assert labels._stored_kind("[ap:OWN123]") is None
    assert labels.kind_of_title("[ap:OWN123] ⚖️ GO · review") == "result"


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
])
def test_results_verdicts_and_finals_are_not_decisions_without_a_store(monkeypatch, title, tags):
    monkeypatch.setitem(sys.modules, "engine.meta.records", None)
    assert labels.kind_of_title(title, tags) == "result"


def test_stored_kind_reaches_both_text_and_json_hits(monkeypatch):
    stub_record(monkeypatch, lambda ap: {"kind": "consolidation"})
    hit = {"level": 3, "title": "[ap:OWN123] ⚖️ DECISION · stale title",
           "ref": "wf:fixture¶0"}
    assert labels.label(hit) == "L3·result"
    assert labels.hit_json(hit)["kind"] == "result"
