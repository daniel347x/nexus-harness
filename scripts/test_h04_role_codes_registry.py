"""Immutable H04 P1 acceptance contract, UnitBrief [ap:JAXQOI] rev 2, section 6.

The snapshots below were frozen from 3852cb644fe14d0ea50496abad21694e5a6af8a2.
All six H04 production files are byte-identical at the tests-first base,
999e9c50ab8311428926ee4739b4af3ef641742e. Expected data never comes from the
implementation under test, retired consumer constants, or Git at test time.

Only the Brief's declared schema failures are tested; unknown-key policies,
new role-name restrictions and additional forbidden imports are not invented.
"""
from __future__ import annotations

from dataclasses import FrozenInstanceError
import importlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
from types import MappingProxyType

import pytest


ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_ROW = "IMPL.synthetic_h04"
SYNTHETIC_FIELDS = {
    "label": "H04 synthetic work",
    "seat_role_id": "h04_synthetic_implementer",
    "ledger_seat_role": "h04 synthetic implementer",
    "work_kind": "research",
    "telemetry_role": "H04 SYNTHETIC IMPLEMENTER",
    "telemetry_supported": True,
    "allocator_seat_kind": "navigator",
    "display_group": "authors",
    "allocator_block": "helpers",
    "assignment_purpose": "research",
    "relay_group": "leg",
    "reply_to_program": True,
}

FROZEN_T3_ROW_NAMES = {
    "IMPL": "Implementer",
    "RESEARCH": "Research and analysis",
    "PROSE": "Prose",
    "PREPASS": "Pre-pass base",
    "SPEC_AUTHOR": "Spec author",
    "PROMPT_AUTHOR": "Prompt author",
    "CONSOLIDATOR": "Consolidator",
    "CONDUCTOR": "Conductor",
    "MGR_TOOL": "Manager tools and relays",
    "READER": "Readers and planners",
    "SURVEY": "Readers and planners",
    "AUDIT_IMPL": "Auditor of an implementation",
    "AUDIT_SPEC": "Auditor of a specification",
    "AUDIT_REMED": "Auditor of a remediation (chain round)",
    "AUDIT_WAVE": "Auditor of a wave's whole result",
    "AUDIT_CONSOL": "Auditor of a consolidation",
    "AUDIT_OTHER": "Auditor, other judgments",
    "ANALYST": "Analysts",
    "EXPERIMENT_SUBJECT": "Experiment subjects",
    "HOUSEKEEPING": "Operations housekeeping",
    "FORKLIFT": "Forklift agent",
    "MANAGER": "Manager",
    "RECON_FALLBACK": "Reconnaissance",
}

# Preserve document order, including the auto-helper insertion point and the
# case-distinct HELPER.conductor / HELPER.Conductor pair. There are 27 families,
# 105 explicit entries and 22 unique helpers from 23 t3 family declarations.
FROZEN_ROWS = {
    "FORKLIFT": "Forklift",
    "FORKLIFT.seed_launch": "seeds and launches a program",
    "MGR_TOOL": "Manager tool",
    "MGR_TOOL.boom": "boom (a program summary for the Manager)",
    "MGR_TOOL.finder": "finder",
    "MGR_TOOL.desk_report": "automatic Desk report writer",
    "MGR_TOOL.watch": "watch",
    "MGR_TOOL.allocator": "allocator agent (Allocator-NNN)",
    "MGR_TOOL.inbox": "inbox agent (Inbox-NNN)",
    "MGR_TOOL.status": "story-so-far and status checks",
    "MGR_TOOL.steer_relay": "steer and relay",
    "PREPASS": "Pre-pass",
    "PREPASS.base": "pre-pass base",
    "PROMPT_AUTHOR": "prompt author",
    "CONSOLIDATOR": "Consolidator",
    "CONSOLIDATOR.report": "consolidation report",
    "CONSOLIDATOR.fan_in": "fan-in of parallel candidates",
    "SPEC_AUTHOR": "Spec author",
    "SPEC_AUTHOR.write": "writes a specification",
    "SPEC_AUTHOR.revise": "revises a specification",
    "SPEC_AUTHOR.experiment_design": "experiment design",
    "AUDIT_SPEC": "Specification audit",
    "AUDIT_SPEC.single": "single auditor",
    "AUDIT_SPEC.findings": "findings auditor",
    "AUDIT_SPEC.adjudicator": "adjudicator",
    "AUDIT_SPEC.strictness": "strictness pass",
    "AUDIT_SPEC.readiness": (
        "reads a plan as its implementer would, before the build (a relay series or an ordinary leg)"
    ),
    "AUDIT_IMPL": "Implementation audit",
    "AUDIT_IMPL.single": "single auditor",
    "AUDIT_IMPL.findings": "findings auditor",
    "AUDIT_IMPL.adjudicator": "adjudicator",
    "AUDIT_IMPL.closure": "closure audit",
    "AUDIT_IMPL.piece_check": "checks one finished relay piece before its dependants start",
    "AUDIT_REMED": "Remediation audit",
    "AUDIT_REMED.focused": "focused auditor",
    "AUDIT_REMED.findings": "findings auditor",
    "AUDIT_REMED.adjudicator": "adjudicator",
    "AUDIT_WAVE": "Wave audit",
    "AUDIT_WAVE.integration": "integration audit",
    "AUDIT_WAVE.generator": "Waypoint generator",
    "AUDIT_WAVE.fill_shard": "Waypoint fill shard",
    "AUDIT_WAVE.verdict_writer": "Waypoint verdict writer",
    "AUDIT_CONSOL": "Consolidation audit",
    "AUDIT_CONSOL.single": "single auditor",
    "AUDIT_OTHER": "Other audit",
    "AUDIT_OTHER.census": "census",
    "AUDIT_OTHER.ledger_review": "Ledger review",
    "AUDIT_OTHER.plan_review": "plan and program reviews",
    "AUDIT_OTHER.sealed_set": "sealed-set custody",
    "AUDIT_OTHER.other": "other audit",
    "IMPL": "Implementer",
    "IMPL.primary": "builds something new",
    "IMPL.repair": "fixes a defect, outside a chain",
    "IMPL.repair_chain": "fixes one chain round's work order",
    "IMPL.merge": "merges or lands branches",
    "IMPL.deploy": "deploys, restarts, installs",
    "IMPL.revise": "revises its own Result",
    "IMPL.step_up": "takes a piece a cheaper implementer handed up",
    "IMPL.acceptance_tests": "writes a relay series' acceptance tests before its legs",
    "RESEARCH": "Research",
    "RESEARCH.measure": "measures or counts",
    "RESEARCH.design": "design survey",
    "RESEARCH.evaluate": "evaluates options",
    "RESEARCH.experiment": "runs a pre-registered experiment",
    "RESEARCH.ideation": "ideation",
    "RESEARCH.diagnosis": "diagnosis",
    "RESEARCH.explain": "explanation for Dan",
    "RESEARCH.scouting": "outside scouting",
    "EXPERIMENT_SUBJECT": "Experiment subject",
    "EXPERIMENT_SUBJECT.replay": "replay run",
    "EXPERIMENT_SUBJECT.trial": "trial",
    "EXPERIMENT_SUBJECT.model_check": "model check",
    "ANALYST": "Analyst",
    "ANALYST.test_analyst": "test analyst",
    "ANALYST.wallclock": "wall-clock optimizer",
    "ANALYST.tower": "Tower architecture clearance",
    "ANALYST.veto": "side-channel veto",
    "ANALYST.test_runner": "test runner and evidence collector",
    "READER": "Readers and planners",
    "READER.navigator": "navigator",
    "READER.planner": "planner",
    "PROSE": "Prose",
    "PROSE.prose": "prose for the human",
    "PROSE.docs": "documentation",
    "PROSE.presentation": "presentation",
    "HOUSEKEEPING": "Housekeeping",
    "HOUSEKEEPING.operations": "machines",
    "HOUSEKEEPING.curation": "Workflowy and program curation",
    "SURVEY": "Survey",
    "SURVEY.support": "support survey (one-off reconnaissance for another seat)",
    "RECON_FALLBACK": "fallback row",
    "UNCLEAR": "unclear (reader-only)",
    "CONDUCTOR": "Conductor",
    "CONDUCTOR.fork": "Conductor fork",
    "MANAGER": "Manager",
    "MANAGER.native_subagent": "Manager's native subagent (reader-only)",
    "HELPER": "Helper",
    "HELPER.quick": "helper of a quick worker",
    "HELPER.seat": "helper of a program seat, dispatched worker or lead",
    "HELPER.fork": "helper of a Manager's fork",
    "HELPER.conductor": "helper of a Conductor",
    **{
        f"HELPER.{name}": f"helpers of: {name}"
        for name in dict.fromkeys(FROZEN_T3_ROW_NAMES.values())
    },
    "MEASURE_HELPER": "measurement helper",
    "NO_NODE": "No node by design",
    "NO_NODE.tap": "tap",
    "NO_NODE.probe": "probe",
    "NO_NODE.warm": "parked warm base",
}
FROZEN_READER_ONLY_ROWS = {"UNCLEAR", "MANAGER.native_subagent"}
FROZEN_AUTO_HELPER_ROWS = frozenset(
    f"HELPER.{name}" for name in dict.fromkeys(FROZEN_T3_ROW_NAMES.values())
)
FROZEN_ROLE_ROWS = {
    "implementer": "IMPL.primary",
    "step down implementer": "IMPL.primary",
    "step up implementer": "IMPL.step_up",
    "spec author": "SPEC_AUTHOR.write",
    "series author": "SPEC_AUTHOR.write",
    "test author": "IMPL.acceptance_tests",
    "prompt author": "PROMPT_AUTHOR",
    "consolidator": "CONSOLIDATOR.report",
    "consolidation auditor": "AUDIT_CONSOL.single",
    "test analyst": "ANALYST.test_analyst",
    "wall-clock optimizer": "ANALYST.wallclock",
    "wall clock optimizer": "ANALYST.wallclock",
    "wallclock optimizer": "ANALYST.wallclock",
    "side channel veto": "ANALYST.veto",
    "navigator": "READER.navigator",
    "planner": "READER.planner",
    "prose worker": "PROSE.prose",
    "documentation maintainer": "PROSE.docs",
    "pre pass": "PREPASS.base",
    "support": "SURVEY.support",
    "recon": "RECON_FALLBACK",
}
FROZEN_AUDIT_ROLES = {
    "general auditor": (None, "single"),
    "findings auditor": (None, "findings"),
    "adjudicator": (None, "adjudicator"),
    "focused auditor": ("AUDIT_REMED", "focused"),
    "closure auditor": ("AUDIT_IMPL", "closure"),
    "whole unit auditor": ("AUDIT_IMPL", "single"),
    "spec auditor": ("AUDIT_SPEC", "single"),
    "strictness": ("AUDIT_SPEC", "strictness"),
    "readiness reader": ("AUDIT_SPEC", "readiness"),
    "piece checker": ("AUDIT_IMPL", "piece_check"),
    "consolidation auditor": ("AUDIT_CONSOL", "single"),
}


def registry():
    """Require the new producer inside a test body, never during collection."""
    stamp = importlib.import_module("oc_stamp")
    assert callable(getattr(stamp, "catalog", None)), (
        "H04 requires the JSON-backed oc_stamp.catalog producer"
    )
    return stamp


def write_registry(path, data):
    """Write a private fixture with a deterministic changed stat key, without sleeps."""
    old = path.stat() if path.exists() else None
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if old is not None:
        current = path.stat()
        os.utime(path, ns=(current.st_atime_ns, max(current.st_mtime_ns, old.st_mtime_ns + 1_000_000)))


def registry_copy(tmp_path):
    """Copy the actual declarative registry; no embedded replacement registry is used."""
    stamp = registry()
    path = tmp_path / "stamp_rows.json"
    data = json.loads(Path(stamp.DEFAULT_ROLE_CODES_PATH).read_text(encoding="utf-8"))
    write_registry(path, data)
    return stamp, path, data


def synthetic_registry(tmp_path, monkeypatch):
    """Warm the producer, then add exactly one row with non-family projections."""
    stamp, path, data = registry_copy(tmp_path)
    monkeypatch.setattr(stamp, "DEFAULT_ROLE_CODES_PATH", path)
    stamp.catalog()
    assert SYNTHETIC_ROW not in stamp.ROWS
    data["rows"][SYNTHETIC_ROW] = dict(SYNTHETIC_FIELDS)
    write_registry(path, data)
    return stamp, path, data


def test_exact_frozen_codebook_tables_and_document_order():
    stamp = registry()
    rows = stamp.catalog()
    assert list(stamp.ROWS.items()) == list(FROZEN_ROWS.items())
    assert list(rows) == list(FROZEN_ROWS)
    assert {code: row.label for code, row in rows.items()} == FROZEN_ROWS
    assert dict(stamp.T3_ROW_NAMES) == FROZEN_T3_ROW_NAMES
    assert set(stamp.READER_ONLY_ROWS) == FROZEN_READER_ONLY_ROWS
    assert frozenset(stamp.AUTO_HELPER_ROWS) == FROZEN_AUTO_HELPER_ROWS
    assert dict(stamp.ROLE_ROWS) == FROZEN_ROLE_ROWS
    assert dict(stamp.AUDIT_ROLES) == FROZEN_AUDIT_ROLES
    assert {code for code, row in rows.items() if row.reader_only} == FROZEN_READER_ONLY_ROWS
    assert {code for code, row in rows.items() if row.auto_helper} == FROZEN_AUTO_HELPER_ROWS


def test_one_authoritative_json_path_and_complete_declarative_population():
    stamp = registry()
    expected = ROOT / "config" / "stamp_rows.json"
    assert Path(stamp.DEFAULT_ROLE_CODES_PATH).resolve() == expected.resolve()
    assert expected.is_file()
    assert not (ROOT / "config" / "role_codes.toml").exists()
    data = json.loads(expected.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert list(data["families"]) == [code for code in FROZEN_ROWS if "." not in code]
    assert set(data["rows"]) == {
        code for code in FROZEN_ROWS if "." in code and code not in FROZEN_AUTO_HELPER_ROWS
    }
    assert data["role_words"] == FROZEN_ROLE_ROWS
    assert {
        name: (body.get("family"), body["position"])
        for name, body in data["audit_roles"].items()
    } == FROZEN_AUDIT_ROLES
    assert "seat_role_aliases" in data
    assert "manual_ap" not in data and "conductor_acts" not in data


def test_catalog_and_row_descriptors_are_immutable_but_rows_view_is_live(tmp_path, monkeypatch):
    stamp, path, data = registry_copy(tmp_path)
    monkeypatch.setattr(stamp, "DEFAULT_ROLE_CODES_PATH", path)
    before = stamp.catalog()
    held_rows = stamp.ROWS
    assert isinstance(before, MappingProxyType)
    with pytest.raises(TypeError):
        before["IMPL.primary"] = None
    with pytest.raises(FrozenInstanceError):
        before["IMPL.primary"].label = "A forbidden in-memory change"
    with pytest.raises(TypeError):
        held_rows["IMPL.primary"] = "A forbidden in-memory change"
    data["rows"][SYNTHETIC_ROW] = {"label": "An inherited synthetic row"}
    write_registry(path, data)
    assert held_rows[SYNTHETIC_ROW] == "An inherited synthetic row"
    assert held_rows.get(SYNTHETIC_ROW) == "An inherited synthetic row"
    assert (SYNTHETIC_ROW, "An inherited synthetic row") in held_rows.items()
    assert SYNTHETIC_ROW in dict(held_rows)
    assert SYNTHETIC_ROW not in before
    assert stamp.get_row(SYNTHETIC_ROW).family == "IMPL"
    assert stamp.get_row(SYNTHETIC_ROW).work_kind == stamp.get_row("IMPL").work_kind
    assert stamp.get_row(SYNTHETIC_ROW).reply_to_program is False
    assert stamp.get_row(SYNTHETIC_ROW).reader_only is False


def test_synthetic_row_reaches_validators_options_and_session_kind_references(tmp_path, monkeypatch):
    stamp = registry()
    import session_kinds
    held_rows = stamp.ROWS
    stamp, _, _ = synthetic_registry(tmp_path, monkeypatch)
    assert SYNTHETIC_ROW in held_rows
    assert stamp.check_row(" impl.SYNTHETIC_H04 ") == (SYNTHETIC_ROW, None)
    assert stamp.row_refusal(SYNTHETIC_ROW, required=True) == (SYNTHETIC_ROW, None)
    assert ".synthetic_h04" in stamp.row_options(include_all=True)
    assert SYNTHETIC_ROW in stamp.row_options(verbose=True, include_all=True)
    path = tmp_path / "session_kinds.toml"
    path.write_text(
        'list_version = 1\n[kinds.h04_witness]\nlifetime_class = "job"\n'
        'accounting_owner = "manager"\ndefault_row = "IMPL.synthetic_h04"\n'
        'description = "An H04 row-reference witness."\n',
        encoding="utf-8",
    )
    assert session_kinds.get_kind("h04_witness", path=path).default_row == SYNTHETIC_ROW
    assert stamp.seat_role_id(SYNTHETIC_ROW) == SYNTHETIC_FIELDS["seat_role_id"]
    assert stamp.reply_to_program(SYNTHETIC_ROW) is True


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("IMPL.primary", "IMPL.primary"),
        (" impl.PRIMARY ", "IMPL.primary"),
        ("HELPER.Conductor", "HELPER.Conductor"),
        ("HELPER.conductor", "HELPER.conductor"),
        ("helper.CONDUCTOR", "HELPER.conductor"),
        (None, None),
        ("NOT_A_FAMILY.missing", None),
    ],
)
def test_get_row_keeps_exact_first_then_folded_lookup(raw, expected):
    stamp = registry()
    row = stamp.get_row(raw)
    assert (row.code if row is not None else None) == expected


def test_inheritance_row_overrides_and_unique_auto_helper_projections(tmp_path, monkeypatch):
    stamp, _, _ = synthetic_registry(tmp_path, monkeypatch)
    row = stamp.get_row(SYNTHETIC_ROW)
    for name, value in SYNTHETIC_FIELDS.items():
        assert getattr(row, name) == value, name
    assert row.code == SYNTHETIC_ROW and row.family == "IMPL"
    helper = stamp.get_row("HELPER.Readers and planners")
    assert helper.auto_helper is True and helper.label == "helpers of: Readers and planners"
    parent = stamp.get_row("HELPER")
    for name in (
        "seat_role_id", "ledger_seat_role", "work_kind", "telemetry_role", "telemetry_supported",
        "allocator_seat_kind", "display_group", "allocator_block", "assignment_purpose",
    ):
        assert getattr(helper, name) == getattr(parent, name), name
    assert stamp.t3_helper_row("READER.navigator") == "HELPER.Readers and planners"
    assert stamp.t3_helper_row("SURVEY.support") == "HELPER.Readers and planners"


def test_default_catalog_has_zero_extra_resolves_and_at_most_one_stat_per_call(monkeypatch):
    stamp = registry()
    warm = stamp.catalog()
    counts = {"resolve": 0, "stat": 0}
    real_resolve, real_stat = Path.resolve, os.stat

    def resolve(path, *args, **kwargs):
        counts["resolve"] += 1
        return real_resolve(path, *args, **kwargs)

    def stat(path, *args, **kwargs):
        counts["stat"] += 1
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", resolve)
        patch.setattr(os, "stat", stat)
        observed = [stamp.catalog() for _ in range(5)]
    assert all(rows is warm for rows in observed)
    assert counts["resolve"] == 0
    assert counts["stat"] <= 5


def test_explicit_and_monkeypatched_paths_resolve_fresh(tmp_path, monkeypatch):
    stamp, path, _ = registry_copy(tmp_path)
    calls = []
    real_resolve = Path.resolve

    def resolve(where, *args, **kwargs):
        calls.append(where)
        return real_resolve(where, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", resolve)
        explicit = stamp.catalog(path=path)
        explicit_calls = len(calls)
        calls.clear()
        patch.setattr(stamp, "DEFAULT_ROLE_CODES_PATH", path)
        default = stamp.catalog()
        default_calls = len(calls)
    assert explicit_calls >= 1 and default_calls >= 1
    assert explicit["IMPL.primary"] == default["IMPL.primary"]


def test_original_default_path_reloads_after_edit_without_a_resident_restart(tmp_path, monkeypatch):
    stamp = registry()
    # Copy the actual producer unchanged so its original import-time default
    # path can be edited without ever writing the checkout's production file.
    root = tmp_path / "private-repo"
    (root / "scripts").mkdir(parents=True)
    (root / "config").mkdir()
    source = root / "scripts" / "oc_stamp.py"
    path = root / "config" / "stamp_rows.json"
    shutil.copyfile(stamp.__file__, source)
    shutil.copyfile(stamp.DEFAULT_ROLE_CODES_PATH, path)
    name = "_h04_private_stamp"
    spec = importlib.util.spec_from_file_location(name, source)
    assert spec is not None and spec.loader is not None
    private = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, private)
    spec.loader.exec_module(private)
    assert Path(private.DEFAULT_ROLE_CODES_PATH).resolve() == path.resolve()
    before = private.catalog()
    held_rows = private.ROWS
    data = json.loads(path.read_text(encoding="utf-8"))
    data["rows"][SYNTHETIC_ROW] = {"label": "A live default-path edit"}
    write_registry(path, data)
    assert private.catalog() is not before
    assert held_rows[SYNTHETIC_ROW] == "A live default-path edit"
    assert private.check_row(SYNTHETIC_ROW) == (SYNTHETIC_ROW, None)


def test_cache_key_includes_resolved_path_nanosecond_mtime_and_size(tmp_path):
    stamp, first, data = registry_copy(tmp_path)
    data["rows"]["IMPL.primary"]["label"] = "H04 one"
    write_registry(first, data)
    first_stat = first.stat()
    first_rows = stamp.catalog(path=first)
    second = tmp_path / "second.json"
    data["rows"]["IMPL.primary"]["label"] = "H04 two"
    write_registry(second, data)
    os.utime(second, ns=(first_stat.st_atime_ns, first_stat.st_mtime_ns))
    assert second.stat().st_size == first_stat.st_size
    assert stamp.catalog(path=second)["IMPL.primary"].label == "H04 two"
    data["rows"]["IMPL.primary"]["label"] = "H04 six"
    write_registry(second, data)
    os.utime(second, ns=(first_stat.st_atime_ns, first_stat.st_mtime_ns + 1_000_000))
    assert second.stat().st_size == first_stat.st_size
    assert stamp.catalog(path=second)["IMPL.primary"].label == "H04 six"
    previous = second.stat()
    data["rows"]["IMPL.primary"]["label"] = "H04 changed size"
    write_registry(second, data)
    os.utime(second, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert second.stat().st_size != previous.st_size
    assert stamp.catalog(path=second)["IMPL.primary"].label == "H04 changed size"
    assert stamp.catalog(path=first)["IMPL.primary"].label == "H04 one"
    assert first_rows["IMPL.primary"].label == "H04 one"


@pytest.mark.parametrize("version", [0, 2, "1", True, None])
def test_bad_schema_version_fails_closed_after_a_valid_load(tmp_path, version):
    stamp, path, data = registry_copy(tmp_path)
    stamp.catalog(path=path)
    data["schema_version"] = version
    write_registry(path, data)
    assert issubclass(stamp.InvalidRoleCodesConfig, ValueError)
    with pytest.raises(stamp.InvalidRoleCodesConfig):
        stamp.catalog(path=path)


@pytest.mark.parametrize(
    "field, invalid",
    [
        ("work_kind", "not_a_work_kind"),
        ("display_group", "not_a_display_group"),
        ("allocator_block", "not_an_allocator_block"),
        ("allocator_seat_kind", "not_an_allocator_seat_kind"),
        ("assignment_purpose", "not_an_assignment_purpose"),
        ("relay_group", "not_a_relay_group"),
    ],
)
@pytest.mark.parametrize("location", ["family", "row"])
def test_declared_closed_enumerations_fail_closed(tmp_path, field, invalid, location):
    stamp, path, data = registry_copy(tmp_path)
    stamp.catalog(path=path)
    target = data["families"]["IMPL"] if location == "family" else data["rows"]["IMPL.primary"]
    target[field] = invalid
    write_registry(path, data)
    with pytest.raises(stamp.InvalidRoleCodesConfig):
        stamp.catalog(path=path)


@pytest.mark.parametrize("field", ["reader_only", "telemetry_supported", "reply_to_program"])
@pytest.mark.parametrize("value", [0, 1, "false", None])
@pytest.mark.parametrize("location", ["family", "row"])
def test_non_boolean_flags_fail_closed(tmp_path, field, value, location):
    stamp, path, data = registry_copy(tmp_path)
    stamp.catalog(path=path)
    target = data["families"]["IMPL"] if location == "family" else data["rows"]["IMPL.primary"]
    target[field] = value
    write_registry(path, data)
    with pytest.raises(stamp.InvalidRoleCodesConfig):
        stamp.catalog(path=path)


@pytest.mark.parametrize("fault", ["corrupt JSON", "duplicate row", "unknown family"])
def test_corrupt_duplicate_or_orphan_row_never_uses_a_fallback(tmp_path, fault):
    stamp, path, data = registry_copy(tmp_path)
    stamp.catalog(path=path)
    if fault == "corrupt JSON":
        path.write_text('{"schema_version": 1, "families": ', encoding="utf-8")
    elif fault == "duplicate row":
        # JSON object member duplication must be detected before json.loads can
        # silently choose the second definition.
        members = [f"{json.dumps(key)}: {json.dumps(value)}" for key, value in data.items() if key != "rows"]
        duplicate = '"IMPL.primary": {"label": "A duplicate code"}, '
        members.append('"rows": {' + duplicate + json.dumps(data["rows"])[1:])
        path.write_text("{" + ", ".join(members) + "}\n", encoding="utf-8")
    else:
        data["rows"]["UNKNOWN_FAM.synthetic_h04"] = {"label": "An orphan row"}
        write_registry(path, data)
    with pytest.raises(stamp.InvalidRoleCodesConfig):
        stamp.catalog(path=path)


def test_bare_isolated_python_loads_only_the_producer_and_stdlib():
    # Run with the system Python, not the test runner's dependency-rich venv.
    python = shutil.which("python3")
    assert python is not None
    code = textwrap.dedent(
        """
        import ast
        import importlib
        import json
        from pathlib import Path
        import sys

        sys.path.insert(0, sys.argv[1])
        before = set(sys.modules)
        stamp = importlib.import_module("oc_stamp")
        assert callable(getattr(stamp, "catalog", None)), "H04 catalog is missing"
        rows = stamp.catalog()
        assert "IMPL.primary" in rows
        assert stamp.check_row("impl.PRIMARY") == ("IMPL.primary", None)
        assert stamp.work_kind("IMPL.repair_chain") == ("remediation", "row")
        json.dumps(stamp.descriptor_dict())
        forbidden = [
            name for name in sys.modules
            if name == "session_kinds" or name == "tomllib"
            or name == "engine" or name.startswith("engine.")
        ]
        assert not forbidden, forbidden
        non_stdlib = sorted({
            name.split(".", 1)[0] for name in set(sys.modules) - before
            if name.split(".", 1)[0] not in sys.stdlib_module_names
            and name.split(".", 1)[0] not in {"oc_stamp", "__main__"}
        })
        assert not non_stdlib, non_stdlib
        # Deferred imports of the specifically forbidden modules count too.
        tree = ast.parse(Path(stamp.__file__).read_text(encoding="utf-8"))
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append(node.module or "")
        assert not any(
            name.split(".", 1)[0] in {"session_kinds", "engine", "tomllib"}
            for name in imports
        ), imports
        # A deferred local UI helper is not a third-party dependency. Do not
        # invent an additional ban on repository modules beyond the Brief.
        scripts = Path(sys.argv[1])
        third_party = {
            name.split(".", 1)[0] for name in imports if name
            and name.split(".", 1)[0] not in sys.stdlib_module_names
            and not (scripts / (name.split(".", 1)[0] + ".py")).is_file()
            and not (scripts / name.split(".", 1)[0] / "__init__.py").is_file()
        }
        assert not third_party, third_party
        print("H04 isolated producer and stdlib import proof passed")
        """
    )
    answer = subprocess.run(
        [python, "-I", "-c", code, str(ROOT / "scripts")],
        capture_output=True, text=True, timeout=30,
    )
    assert answer.returncode == 0, answer.stdout + answer.stderr


def _descriptor_entries(value):
    """Accept a mapping or a list projection; section 3 does not lock its layout."""
    if isinstance(value, dict):
        if isinstance(value.get("code"), str):
            yield value["code"], value
        for key, child in value.items():
            if isinstance(child, dict):
                yield key, child
            yield from _descriptor_entries(child)
    elif isinstance(value, list):
        for child in value:
            yield from _descriptor_entries(child)


def test_descriptor_is_json_serializable_and_keeps_wallclock_and_tower_reply_policy():
    stamp = registry()
    value = json.loads(json.dumps(stamp.descriptor_dict()))
    assert isinstance(value, dict)
    entries = dict(_descriptor_entries(value))
    assert set(FROZEN_ROWS) <= set(entries)
    assert entries["ANALYST.wallclock"]["reply_to_program"] is True
    assert entries["ANALYST.tower"]["reply_to_program"] is False
    assert stamp.reply_to_program("ANALYST.wallclock") is True
    assert stamp.reply_to_program("ANALYST.tower") is False
