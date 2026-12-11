"""H05 acceptance contract: locked UnitBrief [ap:WJ02H1] rev 2, AT-01 through AT-05.

Producer imports stay inside test bodies so the unimplemented baseline collects
normally and fails as tests, rather than failing during collection.
"""
from dataclasses import FrozenInstanceError
import importlib
import json
import os
from pathlib import Path
import tomllib
from types import MappingProxyType
from unittest.mock import Mock

import pytest


CONFIG = Path(__file__).resolve().parents[1] / "config" / "record_kinds.toml"
EXPECTED_PROJECTION = {
    "program": "root",
    "skyview": "skyview",
    "spec": "spec",
    "brief": "spec",
    "card": "card",
    "conductor_state": "state",
    "ledger": "state",
    "scope": "other",
    "socket": "result",
    "decision": "decision",
    "consolidation": "result",
    "audit": "other",
    "verdict": "result",
    "report": "result",
    "human": "for-human",
    "steer": "steer",
    "qa": "boom-answer",
    "log": "other",
    "note": "detail",
    "page": None,
    "unknown": None,
}


def _api():
    try:
        return importlib.import_module("record_kinds")
    except ModuleNotFoundError as error:
        if error.name != "record_kinds":
            raise
        pytest.fail("H05 is not implemented: scripts/record_kinds.py is absent.", pytrace=False)


def _valid_document():
    """Keep the shipped families, tests and tags; add only the locked projection."""
    document = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    for kind, projection in EXPECTED_PROJECTION.items():
        row = document["records"][kind]
        row.pop("retrieval_kind", None)
        if projection is not None:
            row["retrieval_kind"] = projection
    return document


def _toml_text(document):
    """Serialize just the scalar and string-array fields used by this contract."""
    lines = [f"list_version = {json.dumps(document['list_version'])}", ""]
    for group in ("records", "entries"):
        for name, row in document[group].items():
            lines.append(f"[{group}.{name}]")
            lines.extend(f"{key} = {json.dumps(value)}" for key, value in row.items())
            lines.append("")
    return "\n".join(lines)


def _write_catalog(tmp_path, document=None):
    path = tmp_path / "record_kinds.toml"
    path.write_text(_toml_text(document if document is not None else _valid_document()), encoding="utf-8")
    return path


def test_at01_complete_projection_and_level_three_alignment():
    api = _api()
    from memory import labels

    document = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    catalog = api.catalog()
    projection = api.retrieval_projection()
    assert set(projection) == set(document["records"]) == set(EXPECTED_PROJECTION)
    assert dict(projection) == EXPECTED_PROJECTION
    assert api.LIST_VERSION == catalog.list_version == document["list_version"] == 1
    assert api.RETRIEVAL_KINDS == frozenset(value for value in EXPECTED_PROJECTION.values() if value is not None)
    assert api.RETRIEVAL_KINDS <= frozenset(labels.KINDS[3])
    program_kinds = api.list_record_kinds(program_only=True, catalog=catalog)
    assert len(program_kinds) == 19
    assert tuple(item.name for item in api.list_record_kinds(catalog=catalog)) == tuple(document["records"])
    for kind, expected in EXPECTED_PROJECTION.items():
        spec = api.get_record_kind(kind, catalog=catalog)
        assert api.retrieval_kind_of(kind, catalog=catalog) == expected
        assert spec.retrieval_kind == expected
        if kind in ("page", "unknown"):
            assert "retrieval_kind" not in document["records"][kind]
            assert not spec.is_program_kind
        else:
            assert document["records"][kind]["retrieval_kind"] == expected
            assert spec.is_program_kind
            assert expected in api.RETRIEVAL_KINDS
    for kind in (None, [], {}, 3, "bogus"):
        assert api.retrieval_kind_of(kind, catalog=catalog) is None
        assert api.is_known_record_kind(kind, catalog=catalog) is False
        assert api.family_of(kind, catalog=catalog) == "unknown"
    for field in ("records", "entries", "tag_to_kind", "retrieval_projection"):
        assert isinstance(getattr(catalog, field), MappingProxyType)
    with pytest.raises(TypeError):
        projection["socket"] = "detail"
    with pytest.raises(FrozenInstanceError):
        catalog.records["socket"].family = "account"


def test_at02_socket_is_a_record_kind_not_a_result_receipt():
    api = _api()
    from engine.meta import index, kinds, records
    from engine.store import Store

    socket = api.get_record_kind("socket")
    assert (socket.name, socket.family, socket.retrieval_kind) == ("socket", "work", "result")
    assert api.retrieval_kind_of("socket") == "result"
    assert not api.is_known_record_kind("result")
    with pytest.raises(api.UnknownRecordKind):
        api.get_record_kind("result")

    root = {"id": "root", "name": "[ap:PROGRAM] Program #prog-root"}
    node = {"id": "socket", "name": "[ap:SOCKET] Unfinished work #prog-result", "note": "The assigned task."}
    lines = [{
        "outcome": "accepted",
        "parent_ancestors": ["root"],
        "births": [{"ap": "[ap:SOCKET]", "node": "socket", "record_kind": "socket"}],
    }]
    store = Store.memory()
    try:
        records.ensure(store)
        index.ensure(store)
        findings = []
        born = records.birth_rows(store, lines, nodes={"root": root, "socket": node}, now=1, findings=findings)
        assert not findings
        assert len(born) == 1 and born[0]["kind"] == "socket"
        with store.write("meta") as transaction:
            records.put(transaction, born)
        for note in ("The assigned task.", "The assigned task.\n\n## Result\nThe work has landed."):
            node["note"] = note
            classified = kinds.classify(node, [root])
            assert (classified["kind"], classified["family"]) == ("socket", "work")
            stored = records.record(store, "[ap:SOCKET]")
            assert (stored["kind"], stored["family"]) == ("socket", "work")
    finally:
        store.close()


@pytest.mark.parametrize("case", [
    "bad-syntax",
    "unsupported-version",
    "overlapping-qa",
    "unknown-record-field",
    "unknown-entry-field",
    "duplicate-tag",
    "invalid-retrieval-kind",
    "missing-program-projection",
    "page-projection",
    "unknown-projection",
])
def test_at03_invalid_configs_raise_the_typed_value_error(tmp_path, case):
    api = _api()
    document = _valid_document()
    if case == "unsupported-version":
        document["list_version"] = 2
    elif case == "overlapping-qa":
        document["entries"]["qa"] = {"test": "An overlapping Docket word."}
    elif case == "unknown-record-field":
        document["records"]["socket"]["unexpected"] = "An unknown field."
    elif case == "unknown-entry-field":
        document["entries"]["question"]["unexpected"] = "An unknown field."
    elif case == "duplicate-tag":
        document["records"]["card"]["tags"] = ["prog-root"]
    elif case == "invalid-retrieval-kind":
        document["records"]["socket"]["retrieval_kind"] = "not-a-retrieval-kind"
    elif case == "missing-program-projection":
        del document["records"]["socket"]["retrieval_kind"]
    elif case == "page-projection":
        document["records"]["page"]["retrieval_kind"] = "detail"
    elif case == "unknown-projection":
        document["records"]["unknown"]["retrieval_kind"] = "other"
    path = _write_catalog(tmp_path, document)
    if case == "bad-syntax":
        path.write_text("[records.socket\n", encoding="utf-8")
    assert issubclass(api.InvalidRecordKindsConfig, ValueError)
    with pytest.raises(api.InvalidRecordKindsConfig) as raised:
        api.catalog(path=path)
    if case == "overlapping-qa":
        assert "overlap" in str(raised.value) and "qa" in str(raised.value)


@pytest.mark.parametrize("changed_key", ["mtime", "size"])
def test_at04_stat_key_reloads_live_edits(tmp_path, changed_key):
    api = _api()
    document = _valid_document()
    path = _write_catalog(tmp_path, document)
    first = api.catalog(path=path)
    assert api.catalog(path=path) is first
    before = path.stat()
    document["records"]["socket"]["retrieval_kind"] = "detail" if changed_key == "mtime" else "for-human"
    path.write_text(_toml_text(document), encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + (1_000_000_000 if changed_key == "mtime" else 0)))
    if changed_key == "mtime":
        assert path.stat().st_size == before.st_size
    else:
        assert path.stat().st_mtime_ns == before.st_mtime_ns
        assert path.stat().st_size != before.st_size
    second = api.catalog(path=path)
    assert second is not first
    assert api.retrieval_kind_of("socket", catalog=second) == document["records"]["socket"]["retrieval_kind"]
    assert api.retrieval_kind_of("socket", catalog=first) == "result"


def test_at04_hoisted_catalog_performs_no_additional_stats(monkeypatch):
    api = _api()
    catalog = api.catalog()
    original_stat = Path.stat
    calls = []

    def counted_stat(path, *args, **kwargs):
        calls.append(path)
        return original_stat(path, *args, **kwargs)

    with monkeypatch.context() as scope:
        scope.setattr(Path, "stat", counted_stat)
        actual = {kind: api.retrieval_kind_of(kind, catalog=catalog) for kind in EXPECTED_PROJECTION}
    assert actual == EXPECTED_PROJECTION
    assert calls == []


@pytest.mark.parametrize(("stored", "expected"), [
    (kind, value) for kind, value in EXPECTED_PROJECTION.items() if value is not None
])
def test_at05_all_stored_program_kinds_use_the_shared_projection(monkeypatch, stored, expected):
    api = _api()
    from memory import labels

    assert not hasattr(labels, "RECORD_KINDS")
    lookup = Mock(return_value=stored)
    monkeypatch.setattr(labels, "_stored_kind", lookup)
    assert labels.kind_of_title("[ap:OWN123] A stale title", ["prog-human"], "CARD.md") == expected
    assert expected == api.retrieval_kind_of(stored)
    lookup.assert_called_once_with("[ap:OWN123]")


def test_at05_memory_observes_the_catalog_instead_of_a_shadow_projection(tmp_path, monkeypatch):
    api = _api()
    from memory import labels

    assert not hasattr(labels, "RECORD_KINDS")
    document = _valid_document()
    document["records"]["socket"]["retrieval_kind"] = "detail"
    path = _write_catalog(tmp_path, document)
    monkeypatch.setattr(api, "DEFAULT_PATH", path)
    monkeypatch.setattr(labels, "_stored_kind", lambda _ap: "socket")
    assert api.retrieval_kind_of("socket") == "detail"
    assert labels.kind_of_title("[ap:OWN123] A stored socket", ["prog-result"]) == "detail"


@pytest.mark.parametrize("row", [
    None, {}, {"kind": "page"}, {"kind": "unknown"}, {"kind": "bogus"},
    {"kind": None}, {"kind": []}, [],
])
def test_at05_absent_outside_unknown_and_malformed_rows_keep_workflowy_fallback(monkeypatch, row):
    _api()
    from engine.meta import records
    from memory import labels

    assert not hasattr(labels, "RECORD_KINDS")
    monkeypatch.setattr(labels, "_KIND_STORE", object())
    monkeypatch.setattr(labels, "_KIND_STORE_TRIED", True)
    monkeypatch.setattr(records, "record", lambda _store, _ap: row)
    assert labels.kind_of_title("[ap:OWN123] ⚖️ FINAL · a scope") == "result"
    assert labels.kind_of_title("[ap:OWN123] Plain title", ["prog-human"]) == "for-human"
    assert labels.kind_of_title("[ap:OWN123] Plain title", path="CARD.md") == "card"


@pytest.mark.parametrize("stage", ["open", "read"])
def test_at05_unavailable_store_keeps_workflowy_fallback(monkeypatch, stage):
    _api()
    from engine.meta import records
    from engine.store import Store
    from memory import labels

    assert not hasattr(labels, "RECORD_KINDS")
    monkeypatch.setattr(labels, "_KIND_STORE", None)
    monkeypatch.setattr(labels, "_KIND_STORE_TRIED", False)
    monkeypatch.setattr(labels.atexit, "register", lambda _callback: None)
    opened = Mock(return_value=Mock())
    read = Mock(return_value=None)
    (opened if stage == "open" else read).side_effect = OSError("The optional store is unavailable.")
    monkeypatch.setattr(Store, "reader", opened)
    monkeypatch.setattr(records, "record", read)
    assert labels.kind_of_title("[ap:OWN123] ⚖️ FINAL · a scope") == "result"
    assert labels.kind_of_title("[ap:OWN123] Plain title", ["prog-human"]) == "for-human"
    assert labels.kind_of_title("[ap:OWN123] Plain title", path="CARD.md") == "card"


def test_at05_engine_facade_shares_the_reloadable_catalog(tmp_path, monkeypatch):
    api = _api()
    from engine.meta import kinds

    document = _valid_document()
    path = _write_catalog(tmp_path, document)
    original_open = Path.open
    reads = []

    def counted_open(candidate, *args, **kwargs):
        if candidate == path:
            reads.append(candidate)
        return original_open(candidate, *args, **kwargs)

    with monkeypatch.context() as scope:
        scope.setattr(Path, "open", counted_open)
        catalog = api.catalog(path=path)
        facade = kinds.load_kinds(path)
    assert reads == [path]
    assert facade.list_version == catalog.list_version
    assert tuple(facade.records) == tuple(catalog.records)
    assert tuple(facade.entries) == tuple(catalog.entries)
    for kind, spec in catalog.records.items():
        assert facade.records[kind]["family"] == spec.family
        assert facade.records[kind]["test"] == spec.test
        assert tuple(facade.records[kind].get("tags", ())) == spec.tags
    document["records"]["socket"]["tags"] = ["changed-socket"]
    path.write_text(_toml_text(document), encoding="utf-8")
    refreshed = api.catalog(path=path)
    assert tuple(kinds.load_kinds(path).records["socket"]["tags"]) == refreshed.records["socket"].tags
    assert refreshed.records["socket"].tags == ("changed-socket",)
