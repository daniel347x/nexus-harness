"""Immutable H04 P2 acceptance contract, UnitBrief [ap:JAXQOI] rev 2, section 6.

Frozen projections are from 3852cb64 and are unchanged at 999e9c50a.
Each parity case exercises the new producer as well as the existing consumer:
it therefore fails before H04 without collection errors or conditional skips.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import sqlite3

import pytest

from test_h04_role_codes_registry import (
    FROZEN_ROWS,
    SYNTHETIC_FIELDS,
    SYNTHETIC_ROW,
    registry,
    registry_copy,
    synthetic_registry,
    write_registry,
)


FROZEN_ROW_SEAT_ROLES = {
    "ANALYST.wallclock": "wall-clock optimizer",
    "ANALYST.test_analyst": "test analyst",
    "READER.navigator": "Navigator",
    "READER.planner": "planner",
    "PROSE.prose": "prose worker",
    "PROSE.docs": "documentation maintainer",
    "PREPASS.base": "pre-pass / base",
    "PREPASS": "pre-pass / base",
    "FORKLIFT": "fork / forklift",
    "FORKLIFT.seed_launch": "fork / forklift",
    "IMPL.primary": "implementer",
    "IMPL.repair": "implementer",
    "IMPL.repair_chain": "implementer",
    "IMPL.step_up": "step up implementer",
    "IMPL.acceptance_tests": "test author",
    "SPEC_AUTHOR.write": "spec author",
    "SPEC_AUTHOR.revise": "spec author",
    "SPEC_AUTHOR": "spec author",
    "PROMPT_AUTHOR": "prompt author",
    "CONSOLIDATOR.report": "consolidator",
    "CONSOLIDATOR": "consolidator",
    "AUDIT_CONSOL.single": "consolidation auditor",
    "AUDIT_CONSOL": "consolidation auditor",
    "AUDIT_SPEC.strictness": "strictness pass",
    "AUDIT_SPEC.readiness": "readiness reader",
    "AUDIT_SPEC.single": "spec auditor",
    "AUDIT_SPEC": "auditor",
    "AUDIT_IMPL.piece_check": "piece checker",
    "AUDIT_IMPL.closure": "closure auditor",
    "AUDIT_IMPL.single": "whole unit auditor",
    "AUDIT_IMPL": "auditor",
    "AUDIT_REMED.focused": "focused auditor",
    "AUDIT_REMED": "auditor",
    "AUDIT_WAVE": "auditor",
    "AUDIT_SPEC.findings": "findings auditor",
    "AUDIT_IMPL.findings": "findings auditor",
    "AUDIT_REMED.findings": "findings auditor",
    "AUDIT_SPEC.adjudicator": "adjudicator",
    "AUDIT_IMPL.adjudicator": "adjudicator",
    "AUDIT_REMED.adjudicator": "adjudicator",
    "RECON_FALLBACK": "RECON",
}
FROZEN_EXTRA_SEAT_ROLES = {
    "pre pass": "pre-pass / base",
    "pre-pass": "pre-pass / base",
    "base": "pre-pass / base",
    "adjudicator": "adjudicator / verdict",
    "verdict": "adjudicator / verdict",
    "verdict writer": "adjudicator / verdict",
    "navigator": "Navigator",
    "wall clock optimizer": "wall-clock optimizer",
    "wallclock optimizer": "wall-clock optimizer",
    "test analyst": "test analyst",
    "planner": "planner",
    "findings auditor": "findings auditor",
    "prose worker": "prose worker",
}
# role_of_label still precedes the legacy alias lookup. In particular, the
# alias value "Navigator" and the metadata reading "navigator" are not the same.
FROZEN_METADATA_ROLE_READINGS = {
    **FROZEN_EXTRA_SEAT_ROLES,
    "adjudicator": "adjudicator",
    "navigator": "navigator",
}
FROZEN_ROW_KINDS = {
    "CONDUCTOR": "conductor",
    "SPEC_AUTHOR": "spec",
    "AUDIT_SPEC": "spec",
    "IMPL": "implementation",
    "AUDIT_IMPL": "audit",
    "AUDIT_WAVE": "audit",
    "AUDIT_OTHER": "audit",
    "AUDIT_REMED": "remediation",
    "CONSOLIDATOR": "consolidation",
    "AUDIT_CONSOL": "consolidation",
    "PROMPT_AUTHOR": "authoring",
    "PREPASS": "authoring",
    "RESEARCH": "research",
    "PROSE": "prose",
    "ANALYST": "sidecar",
    "READER": "sidecar",
    "SURVEY": "sidecar",
    "RECON_FALLBACK": "sidecar",
    "MEASURE_HELPER": "helper",
    "HOUSEKEEPING": "sidecar",
    "EXPERIMENT_SUBJECT": "experiment",
    "MANAGER": "manager",
    "MGR_TOOL": "manager",
    "FORKLIFT": "manager",
    "HELPER": "helper",
    "NO_NODE": "other",
}
FROZEN_SEAT_KINDS = {
    "Conductor": "conductor",
    "implementer": "implementation",
    "step down implementer": "implementation",
    "test author": "implementation",
    "findings auditor": "audit",
    "adjudicator": "audit",
    "adjudicator / verdict": "audit",
    "piece checker": "audit",
    "focused auditor": "remediation",
    "spec author": "spec",
    "series author": "spec",
    "strictness pass": "spec",
    "readiness reader": "spec",
    "consolidator": "consolidation",
    "consolidation auditor": "consolidation",
    "prompt author": "authoring",
    "pre-pass / base": "authoring",
    "pre-pass fork": "authoring",
    "test analyst": "sidecar",
    "wall-clock optimizer": "sidecar",
    "fleet optimizer": "sidecar",
    "navigator": "sidecar",
    "planner": "sidecar",
    "RECON": "sidecar",
    "prose worker": "prose",
    "helper": "helper",
    "Manager": "manager",
    "fork / forklift": "manager",
    "allocator": "manager",
    "inbox agent": "manager",
}


@pytest.mark.parametrize("code, expected", list(FROZEN_ROW_SEAT_ROLES.items()))
def test_every_frozen_launch_row_keeps_its_ledger_role_and_evidence(code, expected):
    stamp = registry()
    sources = importlib.import_module("usage_db_sources")
    assert stamp.ledger_seat_role(code) == expected
    session = {"title": "Retitled acceptance fixture", "metadata": {"kind": "seat"}}
    assert sources.role(session, row=code) == (expected, "Launch row")
    session["metadata"].update(stamp_v=1, row=code)
    assert sources.role(session) == (expected, "Launch row")


@pytest.mark.parametrize("raw, expected", list(FROZEN_EXTRA_SEAT_ROLES.items()))
def test_every_frozen_legacy_alias_keeps_projection_and_metadata_precedence(raw, expected):
    stamp = registry()
    sources = importlib.import_module("usage_db_sources")
    assert stamp.resolve_seat_role_alias(raw) == expected
    session = {
        "title": "Retitled acceptance fixture",
        "metadata": {"kind": "seat", "seat_role": raw},
    }
    assert sources.role(session) == (
        FROZEN_METADATA_ROLE_READINGS[raw], "Stored seat role metadata",
    )


@pytest.mark.parametrize("family, expected", list(FROZEN_ROW_KINDS.items()))
def test_every_frozen_family_and_its_rows_keep_kind_and_row_basis(family, expected):
    stamp = registry()
    lines = importlib.import_module("usage_db_lines")
    codes = [code for code in FROZEN_ROWS if code.split(".", 1)[0] == family]
    for code in codes:
        kind = "remediation" if code == "IMPL.repair_chain" else expected
        assert stamp.work_kind(row_code=code, seat_role="helper") == (kind, "row"), code
        assert lines.kind_of(code, "helper", "Misleading implementation title") == (kind, "row"), code


@pytest.mark.parametrize("seat_role, expected", list(FROZEN_SEAT_KINDS.items()))
def test_every_frozen_seat_role_keeps_kind_and_seat_role_basis(seat_role, expected):
    stamp = registry()
    lines = importlib.import_module("usage_db_lines")
    assert stamp.work_kind(row_code=None, seat_role=seat_role) == (expected, "seat role")
    assert lines.kind_of(None, seat_role) == (expected, "seat role")
    assert lines.kind_of("UNKNOWN_FAM.missing", seat_role) == (expected, "seat role")


def test_unknown_typed_evidence_keeps_the_exact_unknown_tuple():
    stamp = registry()
    lines = importlib.import_module("usage_db_lines")
    expected = ("unknown", "no row or seat role")
    assert stamp.work_kind(row_code=None, seat_role=None) == expected
    assert lines.kind_of(None, None, "IMPLEMENTER or spec author in prose") == expected
    assert lines.kind_of("UNKNOWN_FAM.missing", "not a registered seat role") == expected


def test_usage_consumers_delete_all_four_private_role_tables():
    sources = importlib.import_module("usage_db_sources")
    lines = importlib.import_module("usage_db_lines")
    for module, names in (
        (sources, ("ROW_SEAT_ROLES", "EXTRA_SEAT_ROLES")),
        (lines, ("ROW_KINDS", "SEAT_KINDS")),
    ):
        for name in names:
            assert not hasattr(module, name), f"H04 retires {module.__name__}.{name}"


def test_one_synthetic_row_reaches_both_already_imported_usage_consumers(tmp_path, monkeypatch):
    sources = importlib.import_module("usage_db_sources")
    lines = importlib.import_module("usage_db_lines")
    stamp, _, _ = synthetic_registry(tmp_path, monkeypatch)
    session = {
        "title": "An arbitrary retitled session",
        "metadata": {"quick": True, "stamp_v": 1, "row": SYNTHETIC_ROW},
    }
    assert stamp.ledger_seat_role(SYNTHETIC_ROW) == SYNTHETIC_FIELDS["ledger_seat_role"]
    assert sources.role(session) == (SYNTHETIC_FIELDS["ledger_seat_role"], "Launch row")
    assert lines.kind_of(SYNTHETIC_ROW, "helper") == ("research", "row")
    assert stamp.work_kind(row_code=SYNTHETIC_ROW, seat_role="helper") == ("research", "row")


@pytest.mark.parametrize(
    "code, ledger_role, kind",
    [
        ("ANALYST.tower", "Tower analyst", "sidecar"),
        ("IMPL.merge", "implementer", "implementation"),
    ],
)
def test_brief_named_previously_missing_stamped_rows_resolve(code, ledger_role, kind):
    stamp = registry()
    sources = importlib.import_module("usage_db_sources")
    lines = importlib.import_module("usage_db_lines")
    assert stamp.ledger_seat_role(code) == ledger_role
    assert sources.role({"metadata": {"quick": True}}, row=code) == (ledger_role, "Launch row")
    assert lines.kind_of(code, None) == (kind, "row")


def test_standing_role_rows_and_lanes_still_come_from_the_separate_toml(tmp_path, monkeypatch):
    registry().catalog()
    sources = importlib.import_module("usage_db_sources")
    from engine.seats import roles

    assert Path(roles.ROLES_PATH).name == "standing_roles.toml"
    path = tmp_path / "standing_roles.toml"
    text = (
        '[role.h04_observer]\ntitle = "Observer"\ndock = "12345678"\n'
        'template = ""\nladder = "h04_observer"\nrow = "ANALYST.tower"\n'
        'target = 0.3\ngrace = "1m"\n'
    )
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("OC_STANDING_ROLES", str(path))
    assert sources.standing_row_roles() == {"ANALYST.tower": "h04_observer"}
    assert sources.standing_row_lanes() == {"ANALYST.TOWER": "h04_observer"}
    path.write_text(text.replace("ANALYST.tower", "IMPL.merge"), encoding="utf-8")
    assert sources.standing_row_roles() == {"IMPL.merge": "h04_observer"}
    assert sources.standing_row_lanes() == {"IMPL.MERGE": "h04_observer"}
    assert sources.role({"metadata": {"quick": True}}, row="IMPL.merge") == (
        "h04_observer", "Launch row",
    )


def test_registry_reload_does_not_reattribute_pre_cutover_ledger_rows(tmp_path, monkeypatch):
    stamp, path, data = registry_copy(tmp_path)
    monkeypatch.setattr(stamp, "DEFAULT_ROLE_CODES_PATH", path)
    stamp.catalog()
    sources = importlib.import_module("usage_db_sources")
    from usage_db_store import connect

    db = connect(tmp_path / "usage.sqlite")
    source = sqlite3.connect(":memory:")
    source.row_factory = sqlite3.Row
    try:
        source.execute(
            "CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, agent TEXT, model TEXT, "
            "metadata TEXT, time_created INTEGER, time_updated INTEGER, fork_session_id TEXT, fork_boundary TEXT)"
        )
        for sid, metadata, parent in (
            ("ses_h04_legacy_base", {"kind": "seat", "pre_pass": True}, None),
            ("ses_h04_legacy_fork", {"kind": "fork"}, "ses_h04_legacy_base"),
            ("ses_h04_legacy_quick", {"quick": True}, None),
        ):
            source.execute(
                "INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?)",
                (sid, None, "A historical title", "quick-worker", "{}", json.dumps(metadata), 1, 2, parent, None),
            )
        sources.classify_sessions(db, source, {})
        db.execute(
            "INSERT INTO calls (id, session_id, timestamp, input_uncached, output, source) "
            "VALUES ('opencode:h04_old_call', 'ses_h04_legacy_quick', 1, 17, 9, 'opencode')"
        )
        tables = ("sessions", "programs", "calls")
        before = {
            table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in tables
        }
        assert {
            row["seat_role"] for row in db.execute("SELECT seat_role FROM sessions")
        } == {"pre-pass / base", "pre-pass fork", "quick worker"}
        data["rows"][SYNTHETIC_ROW] = dict(SYNTHETIC_FIELDS)
        write_registry(path, data)
        assert stamp.get_row(SYNTHETIC_ROW).code == SYNTHETIC_ROW
        sources.classify_sessions(db, source, {})
        after = {
            table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in tables
        }
        assert after == before
        for row in db.execute("SELECT metadata, stamp_v FROM sessions"):
            metadata = json.loads(row["metadata"])
            assert "accounting_owner" not in metadata and "lifetime_class" not in metadata
            assert row["stamp_v"] is None
    finally:
        source.close()
        db.close()
