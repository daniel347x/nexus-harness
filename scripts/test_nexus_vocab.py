"""H16 acceptance contract: locked UnitBrief [ap:WJ02H1] rev 2, AT-06 through AT-11.

This suite belongs to the standalone P2 branch. It needs no H05 producer.
Producer imports stay inside test bodies to preserve red-first collection.
"""
import asyncio
from dataclasses import FrozenInstanceError
import importlib
import json
import os
from pathlib import Path
import tomllib

import pytest


CONFIG = Path(__file__).resolve().parents[1] / "config" / "nexus_vocab.toml"
DOCK_FIELDS = {
    "anchor_dock_tags": ["#wfy-ns", "#mealplan-docks"],
    "local_dock_postfixes": ["local"],
    "favorite_dock_postfixes": ["fav"],
    "deprecated_dock_postfixes": ["deprecated"],
}
DOCK_CASES = [
    pytest.param("Dock #wfy-ns", True, False, False, False, id="bare"),
    pytest.param("Dock #wfy-ns--local", True, True, False, False, id="local"),
    pytest.param("Dock #wfy-ns--fav", True, False, True, False, id="favorite"),
    pytest.param("Dock #mealplan-docks--local", True, True, False, False, id="second-base"),
    pytest.param("Dock #WFY-NS--FAV", True, False, True, False, id="mixed-case"),
    pytest.param("Dock #wfy-ns #git--nexus", True, False, False, False, id="export-tag"),
    pytest.param("Dock #wfy-ns--deprecated", False, False, False, True, id="deprecated-only"),
    pytest.param("Dock #wfy-ns--other", False, False, False, False, id="unknown-postfix"),
    pytest.param("Dock #git--nexus", False, False, False, False, id="export-is-not-identity"),
    pytest.param("Dock #git--none", False, False, False, False, id="opt-out-is-not-identity"),
    pytest.param("Dock #wfy-ns followed by prose", False, False, False, False, id="mid-title"),
    pytest.param("Dock #wfy-ns--local #wfy-ns--deprecated", True, True, False, True, id="active-and-deprecated"),
    pytest.param("Dock &#35;wfy-ns--fav", True, False, True, False, id="escaped-hash"),
    pytest.param("Dock&nbsp;#wfy-ns--local", True, True, False, False, id="escaped-space"),
    pytest.param(None, False, False, False, False, id="no-name"),
]


def _api():
    try:
        return importlib.import_module("nexus_vocab")
    except ModuleNotFoundError as error:
        if error.name != "nexus_vocab":
            raise
        pytest.fail("H16 is not implemented: scripts/nexus_vocab.py is absent.", pytrace=False)


def _dock_fields():
    return {key: list(value) for key, value in DOCK_FIELDS.items()}


def _config_document():
    return {"schema_version": 1, "source": "nexus:system.config.get", "dock": _dock_fields()}


def _toml_text(document):
    lines = [f"{key} = {json.dumps(value)}" for key, value in document.items() if key != "dock"]
    lines.extend(["", "[dock]"])
    lines.extend(f"{key} = {json.dumps(value)}" for key, value in document["dock"].items())
    return "\n".join(lines) + "\n"


def _payload():
    return {
        **_dock_fields(),
        "canonical_tags": {"frozen": "#frozen", "pinned": "#pinned"},
        "slice_postfixes": ["expand", "suppress"],
        "global_never_tags": ["#wfy-suppress"],
        "default_dock_parent_uuid": None,
        "default_markdown_folder": "E:\\notes",
        "project_maps_location": "01234567-89ab-4def-8123-456789abcdef",
    }


class FakeWorkflowy:
    def __init__(self, reply=None, failure=None):
        self.reply = reply
        self.failure = failure
        self.calls = []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if self.failure is not None:
            raise self.failure
        return self.reply


def _record(identifier, name, parent=None, priority=0):
    return {
        "id": identifier, "name": name, "note": "", "parent_id": parent,
        "priority": priority, "createdAt": 1, "modifiedAt": 2, "completed": False,
    }


def _tree_records():
    """Two hundred nodes, with active Dock folders and ordinary records beneath them."""
    root_id = "00000001-0000-4000-8000-000000000000"
    records = [_record(root_id, "[ap:HOIST1] Program #prog-root")]
    dock_id = root_id
    for number in range(1, 200):
        identifier = f"{number + 1:08x}-0000-4000-8000-000000000000"
        if number % 2:
            parent, name = root_id, f"Dock {number} #wfy-ns--local"
            dock_id = identifier
        else:
            parent, name = dock_id, f"Record {number}"
        records.append(_record(identifier, name, parent, number))
    return records


def _scry_reply(records):
    nodes = {row["id"]: {**row, "children": [], "children_status": "complete"} for row in records}
    for row in records[1:]:
        nodes[row["parent_id"]]["children"].append(nodes[row["id"]])
    root = nodes[records[0]["id"]]
    return {
        "root": {key: value for key, value in root.items() if key != "children"},
        "children": root["children"],
        "node_count": len(records),
        "export_root_children_status": "complete",
    }


def test_at06_configured_snapshot_and_immutable_vocabulary():
    api = _api()
    document = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    assert document == _config_document()
    vocabulary = api.load_dock_vocabulary()
    assert vocabulary.source == "configured_snapshot"
    assert vocabulary.schema_version == api.SCHEMA_VERSION == 1
    assert vocabulary.bases == ("wfy-ns", "mealplan-docks")
    assert vocabulary.local_postfixes == ("local",)
    assert vocabulary.favorite_postfixes == ("fav",)
    assert vocabulary.deprecated_postfixes == ("deprecated",)
    assert vocabulary.base_set == frozenset(vocabulary.bases)
    assert vocabulary.local_set == frozenset({"local"})
    assert vocabulary.favorite_set == frozenset({"fav"})
    assert vocabulary.deprecated_set == frozenset({"deprecated"})
    assert vocabulary.active_postfixes == frozenset({"local", "fav"})
    assert vocabulary.hash_bases == ("#wfy-ns", "#mealplan-docks")
    assert api.SOURCES == frozenset({"configured_snapshot", "nexus_config_get", "explicit_override"})
    with pytest.raises(FrozenInstanceError):
        vocabulary.source = "explicit_override"


@pytest.mark.parametrize("changed_key", ["mtime", "size"])
def test_at06_stat_key_reloads_configured_snapshot(tmp_path, changed_key):
    api = _api()
    document = _config_document()
    path = tmp_path / "nexus_vocab.toml"
    path.write_text(_toml_text(document), encoding="utf-8")
    first = api.load_dock_vocabulary(path=path)
    reread = api.load_dock_vocabulary(path=path)
    assert reread == first
    assert reread is not first
    before = path.stat()
    if changed_key == "mtime":
        document["dock"]["anchor_dock_tags"][0] = "#custom"
    else:
        document["dock"]["anchor_dock_tags"].append("#added")
    path.write_text(_toml_text(document), encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + (1_000_000_000 if changed_key == "mtime" else 0)))
    if changed_key == "mtime":
        assert path.stat().st_size == before.st_size
    else:
        assert path.stat().st_mtime_ns == before.st_mtime_ns
        assert path.stat().st_size != before.st_size
    second = api.load_dock_vocabulary(path=path)
    assert second is not first
    assert second.bases == tuple(tag.removeprefix("#") for tag in document["dock"]["anchor_dock_tags"])
    assert first.bases == ("wfy-ns", "mealplan-docks")


@pytest.mark.parametrize("case", [
    "bad-syntax", "unsupported-version", "boolean-version", "empty-bases",
    "postfixed-base", "unknown-top-level-key", "unknown-dock-key", "active-deprecated-overlap",
])
def test_at06_invalid_snapshot_raises_typed_config_error(tmp_path, case):
    api = _api()
    document = _config_document()
    if case == "unsupported-version":
        document["schema_version"] = 2
    elif case == "boolean-version":
        document["schema_version"] = True
    elif case == "empty-bases":
        document["dock"]["anchor_dock_tags"] = []
    elif case == "postfixed-base":
        document["dock"]["anchor_dock_tags"] = ["#wfy-ns--local"]
    elif case == "unknown-top-level-key":
        document["unexpected"] = "An unknown field."
    elif case == "unknown-dock-key":
        document["dock"]["unexpected"] = ["An unknown field."]
    elif case == "active-deprecated-overlap":
        document["dock"]["deprecated_dock_postfixes"] = ["deprecated", "fav"]
    path = tmp_path / "nexus_vocab.toml"
    path.write_text("[dock\n" if case == "bad-syntax" else _toml_text(document), encoding="utf-8")
    assert issubclass(api.InvalidNexusVocabConfig, api.NexusVocabError)
    assert issubclass(api.InvalidNexusVocabConfig, ValueError)
    with pytest.raises(api.InvalidNexusVocabConfig):
        api.load_dock_vocabulary(path=path)


def test_at06_normalization_deduplicates_without_extra_disjointness_rules(tmp_path):
    api = _api()
    document = _config_document()
    document["dock"] = {
        "anchor_dock_tags": [" #WFY-NS ", "wfy-ns", "#MEALPLAN-DOCKS"],
        "local_dock_postfixes": [" LOCAL ", "local"],
        "favorite_dock_postfixes": ["local"],
        "deprecated_dock_postfixes": [],
    }
    path = tmp_path / "nexus_vocab.toml"
    path.write_text(_toml_text(document), encoding="utf-8")
    vocabulary = api.load_dock_vocabulary(path=path)
    assert vocabulary.bases == ("wfy-ns", "mealplan-docks")
    assert vocabulary.local_postfixes == vocabulary.favorite_postfixes == ("local",)
    assert vocabulary.deprecated_postfixes == ()
    status = api.classify_dock_tags(["#wfy-ns--local"], vocabulary)
    assert status.is_dock and status.is_local and status.is_favorite


@pytest.mark.parametrize(("name", "expected", "local", "favorite", "deprecated"), DOCK_CASES)
def test_at07_allowlist_semantics_agree_across_all_consumers(name, expected, local, favorite, deprecated):
    api = _api()
    import oc_archive_inventory as inventory
    import oc_export_layout as layout

    vocabulary = api.load_dock_vocabulary()
    tags = api.trailing_tags(name)
    status = api.classify_dock_tags(tags, vocabulary)
    assert (status.is_dock, status.is_local, status.is_favorite, status.is_deprecated) == (
        expected, local, favorite, deprecated,
    )
    assert api.is_dock_tags(tags, vocabulary) is expected
    assert api.is_dock_tags((f"#{tag}" for tag in tags), vocabulary) is expected
    assert api.is_dock_name(name, vocabulary) is expected
    assert layout.is_dock(name, vocab=vocabulary) is expected
    assert inventory.inventory_row(_record("node", name), vocab=vocabulary)["is_dock"] is expected


def test_at07_status_preserves_matched_tag_and_base_encounter_order():
    api = _api()
    vocabulary = api.load_dock_vocabulary()
    status = api.classify_dock_tags([
        " #MEALPLAN-DOCKS--FAV ", "#wfy-ns--local", "wfy-ns",
        "#wfy-ns--deprecated", "#wfy-ns--other", "#git--nexus",
    ], vocabulary)
    assert status.bases == ("mealplan-docks", "wfy-ns")
    assert status.matched_tags == ("mealplan-docks--fav", "wfy-ns--local", "wfy-ns")
    assert status.is_dock and status.is_local and status.is_favorite and status.is_deprecated


def test_at08_realistic_wire_payload_and_exactly_one_fetch():
    api = _api()
    payload = _payload()
    decoded = api.decode_config_get(payload)
    assert decoded.source == "nexus_config_get"
    assert decoded.bases == ("wfy-ns", "mealplan-docks")
    assert decoded.local_postfixes == ("local",)
    assert decoded.favorite_postfixes == ("fav",)
    assert decoded.deprecated_postfixes == ("deprecated",)
    workflowy = FakeWorkflowy(json.dumps(payload))
    fetched = asyncio.run(api.fetch_dock_vocabulary(workflowy))
    assert fetched == decoded
    assert workflowy.calls == [("system", "config.get", {})]


def test_at08_diff_compares_vocabulary_not_source_and_reports_sorted_drift():
    api = _api()
    configured = api.load_dock_vocabulary()
    live = api.decode_config_get(_payload())
    empty = {"added": [], "removed": []}
    assert api.vocab_diff(live, configured) == {
        "matches": True, "bases": empty, "local_postfixes": empty,
        "favorite_postfixes": empty, "deprecated_postfixes": empty,
    }
    payload = _payload()
    payload.update({
        "anchor_dock_tags": ["#zeta", "#alpha"],
        "local_dock_postfixes": ["near"],
        "favorite_dock_postfixes": ["star", "fav"],
        "deprecated_dock_postfixes": [],
    })
    assert api.vocab_diff(api.decode_config_get(payload), configured) == {
        "matches": False,
        "bases": {"added": ["alpha", "zeta"], "removed": ["mealplan-docks", "wfy-ns"]},
        "local_postfixes": {"added": ["near"], "removed": ["local"]},
        "favorite_postfixes": {"added": ["star"], "removed": []},
        "deprecated_postfixes": {"added": [], "removed": ["deprecated"]},
    }


@pytest.mark.parametrize("mode", ["error-envelope", "structured-exception", "transport-error"])
def test_at09_unavailable_live_source_never_falls_back(monkeypatch, mode):
    api = _api()
    from workflowy_invocation import WorkflowyToolError

    error = {"code": "no_live_workflowy_tab", "message": "No live Workflowy tab is connected."}
    workflowy = FakeWorkflowy(json.dumps({"success": False, "error": error}))
    if mode == "structured-exception":
        workflowy = FakeWorkflowy(failure=WorkflowyToolError("The live call failed.", error=error))
    elif mode == "transport-error":
        workflowy = FakeWorkflowy(failure=OSError("The transport is unavailable."))

    def forbidden_fallback(*_args, **_kwargs):
        pytest.fail("The live fetch must not fall back to the configured snapshot.")

    monkeypatch.setattr(api, "load_dock_vocabulary", forbidden_fallback)
    assert issubclass(api.NexusVocabUnavailable, api.NexusVocabError)
    assert issubclass(api.NexusVocabUnavailable, RuntimeError)
    with pytest.raises(api.NexusVocabUnavailable) as raised:
        asyncio.run(api.fetch_dock_vocabulary(workflowy))
    assert raised.value.code == (None if mode == "transport-error" else "no_live_workflowy_tab")
    assert raised.value.error == ({} if mode == "transport-error" else error)
    assert workflowy.calls == [("system", "config.get", {})]


@pytest.mark.parametrize("case", [
    "malformed-json", "non-object", "missing-bases", "empty-bases",
    "missing-postfix-field", "non-list-postfix-field", "postfixed-base", "active-deprecated-overlap",
])
def test_at09_malformed_live_payload_never_falls_back(monkeypatch, case):
    api = _api()
    payload = _payload()
    if case == "missing-bases":
        del payload["anchor_dock_tags"]
    elif case == "empty-bases":
        payload["anchor_dock_tags"] = []
    elif case == "missing-postfix-field":
        del payload["deprecated_dock_postfixes"]
    elif case == "non-list-postfix-field":
        payload["local_dock_postfixes"] = "local"
    elif case == "postfixed-base":
        payload["anchor_dock_tags"] = ["#wfy-ns--local"]
    elif case == "active-deprecated-overlap":
        payload["deprecated_dock_postfixes"] = ["local"]
    reply = "{" if case == "malformed-json" else "[]" if case == "non-object" else json.dumps(payload)
    workflowy = FakeWorkflowy(reply)

    def forbidden_fallback(*_args, **_kwargs):
        pytest.fail("Malformed live data must not select the configured snapshot.")

    monkeypatch.setattr(api, "load_dock_vocabulary", forbidden_fallback)
    assert issubclass(api.InvalidNexusVocabPayload, api.NexusVocabError)
    assert issubclass(api.InvalidNexusVocabPayload, ValueError)
    with pytest.raises(api.InvalidNexusVocabPayload):
        asyncio.run(api.fetch_dock_vocabulary(workflowy))
    assert workflowy.calls == [("system", "config.get", {})]


@pytest.mark.parametrize("operation", ["scry", "snapshot", "place", "holds-unit"])
@pytest.mark.parametrize("supplied", [False, True], ids=["configured-default", "hoisted-vocabulary"])
def test_at10_two_hundred_nodes_share_one_snapshot_without_rpc(monkeypatch, operation, supplied):
    api = _api()
    import oc_archive_inventory as inventory
    import oc_export_layout as layout
    from oc_view import Workflowy

    records = _tree_records()
    root, _nodes = layout.build_tree(records, records[0]["id"])
    reply = _scry_reply(records)
    snapshot = {"nodes_export": {"nodes": records}}
    vocabulary = api.load_dock_vocabulary()
    original_stat = Path.stat
    stats, calls = [], []

    def counted_stat(path, *args, **kwargs):
        if path == api.DEFAULT_PATH:
            stats.append(path)
        return original_stat(path, *args, **kwargs)

    async def no_rpc(_self, family, verb, params=None, **_kwargs):
        calls.append((family, verb, params))
        pytest.fail("A local subtree walk must not call Workflowy.")

    async def no_connect(self):
        return self

    async def no_disconnect(_self, *_args):
        return None

    with monkeypatch.context() as scope:
        scope.setattr(Path, "stat", counted_stat)
        scope.setattr(Workflowy, "call", no_rpc)
        scope.setattr(Workflowy, "__aenter__", no_connect)
        scope.setattr(Workflowy, "__aexit__", no_disconnect)
        if operation == "scry":
            result = inventory.inventory_from_scry(reply, **({"dock_tags": vocabulary} if supplied else {}))
        elif operation == "snapshot":
            result = inventory.inventory_from_snapshot(
                snapshot, records[0]["id"], **({"dock_tags": vocabulary} if supplied else {}),
            )
        elif operation == "place":
            result = layout.place(root, "programs/fixture", **({"vocab": vocabulary} if supplied else {}))
        else:
            # U9I-1 (fde0b1693): holds_unit uses declared RootBoundaries, not Dock vocabulary tags.
            result = layout.holds_unit(root)
    if operation in ("scry", "snapshot"):
        assert len(result["rows"]) == 200
        assert sum(row["is_dock"] for row in result["rows"]) == 100
    elif operation == "place":
        assert len(result.owner) == 200
        assert len(result.folders) == 101
        assert len(result.records) == 99
    else:
        assert result is False
    assert len(stats) <= (0 if supplied else 1), stats
    assert calls == []


def test_at10_explicit_base_override_inherits_postfixes_and_preserves_empty_override():
    api = _api()
    import oc_archive_inventory as inventory
    import oc_export_layout as layout

    configured = api.load_dock_vocabulary()
    custom = api.vocabulary_from_bases([" #CUSTOM ", "custom"], base_vocab=configured)
    assert custom.source == "explicit_override"
    assert custom.bases == ("custom",)
    assert custom.local_postfixes == configured.local_postfixes
    assert custom.favorite_postfixes == configured.favorite_postfixes
    assert custom.deprecated_postfixes == configured.deprecated_postfixes
    for postfix, expected in (("", True), ("--local", True), ("--fav", True), ("--deprecated", False), ("--other", False)):
        name = "Dock #custom" + postfix
        assert api.is_dock_name(name, custom) is expected
        assert layout.is_dock(name, vocab=custom) is expected
        assert inventory.inventory_row(_record("node", name), dock_tags=["#custom"])["is_dock"] is expected
    empty = api.vocabulary_from_bases((), base_vocab=configured)
    assert empty.source == "explicit_override" and empty.bases == ()
    assert not api.is_dock_name("Dock #wfy-ns", empty)
    assert not inventory.inventory_row(_record("node", "Dock #wfy-ns"), dock_tags=())["is_dock"]
    assert inventory.inventory_row({**_record("node", "Dock"), "is_dock": True}, dock_tags=())["is_dock"]
    for invalid in ("#custom--local", "two words"):
        with pytest.raises(ValueError):
            api.vocabulary_from_bases([invalid], base_vocab=configured)


def test_at11_legacy_symbols_are_gone_and_p2_consumers_agree_standalone():
    import oc_archive_cut as cut
    import oc_archive_inventory as inventory
    import oc_export_layout as layout

    for module, symbol in (
        (inventory, "DOCK_TAGS"), (layout, "DOCK_FAMILIES"),
        (layout, "NOT_A_DOCK"), (cut, "DOCK_TAGS"),
    ):
        assert not hasattr(module, symbol), f"{module.__name__}.{symbol} must be deleted, not retained as a shim."
    for case in DOCK_CASES:
        name, expected, _local, _favorite, _deprecated = case.values
        assert layout.is_dock(name) is expected
        assert inventory.inventory_row(_record("node", name), dock_tags=None)["is_dock"] is expected
