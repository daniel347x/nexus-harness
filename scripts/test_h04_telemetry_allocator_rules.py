"""Immutable H04 P3 acceptance contract, UnitBrief [ap:JAXQOI] rev 2, section 6.

The private tables and fallback rules below are frozen test oracles from
3852cb64, byte-identical at 999e9c50a; production consumers must delete them.
ANALYST.tower is the Brief's explicit additive correction, not an accidental
claim that its old missing telemetry projection was already TOWER ANALYST.
"""
from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from test_h04_role_codes_registry import (
    FROZEN_ROWS,
    SYNTHETIC_FIELDS,
    SYNTHETIC_ROW,
    registry,
    synthetic_registry,
    write_registry,
)


FROZEN_STAMP_ROW_ROLES = {
    "IMPL.step_up": "STEP UP IMPLEMENTER",
    "IMPL.acceptance_tests": "TEST AUTHOR",
    "SPEC_AUTHOR.write": "SPEC AUTHOR",
    "PROMPT_AUTHOR": "PROMPT AUTHOR",
    "CONSOLIDATOR.report": "CONSOLIDATOR",
    "AUDIT_CONSOL.single": "CONSOLIDATION AUDITOR",
    "AUDIT_REMED.focused": "FOCUSED AUDITOR",
    "AUDIT_IMPL.closure": "CLOSURE AUDITOR",
    "AUDIT_IMPL.single": "WHOLE UNIT AUDITOR",
    "AUDIT_SPEC.single": "SPEC AUDITOR",
    "AUDIT_SPEC.strictness": "STRICTNESS",
    "AUDIT_SPEC.readiness": "READINESS READER",
    "ANALYST.test_analyst": "TEST ANALYST",
    "ANALYST.wallclock": "WALL-CLOCK OPTIMIZER",
    "READER.navigator": "NAVIGATOR",
    "READER.planner": "PLANNER",
    "PROSE.prose": "PROSE WORKER",
    "PROSE.docs": "DOCUMENTATION MAINTAINER",
    "PREPASS.base": "PRE PASS",
    "SURVEY.support": "SUPPORT",
    "RECON_FALLBACK": "RECON",
}
FROZEN_TELEMETRY_FAMILIES = {
    "IMPL": "IMPLEMENTER",
    "CONDUCTOR": "CONDUCTOR",
    "HELPER": "HELPER",
    "MANAGER": "MANAGER",
    "SPEC_AUTHOR": "SPEC AUTHOR",
    "CONSOLIDATOR": "CONSOLIDATOR",
    "PREPASS": "PRE PASS",
    "SURVEY": "SUPPORT",
}
FROZEN_SUPPORTED = frozenset({"IMPLEMENTER", "STEP DOWN IMPLEMENTER", "STEP UP IMPLEMENTER"})
FROZEN_ALLOCATOR_SEAT_KINDS = {
    "Conductor": "conductor",
    "Conductor fork": "conductor",
    "adjudicator": "deciding",
    "strictness pass": "deciding",
    "prompt author": "deciding",
    "planner": "deciding",
    "focused auditor": "deciding",
    "consolidation auditor": "deciding",
    "spec author": "exhaustive",
    "findings auditor": "exhaustive",
    "implementer": "implementer",
    "prose worker": "implementer",
    "RECON": "recon",
    "pre-pass / base": "recon",
    "pre-pass fork": "recon",
    "consolidator": "consolidator",
    "navigator": "navigator",
    "test analyst": "test_analyst",
    "helper": "helper",
    "wall-clock optimizer": "test_analyst",
    "fleet optimizer": "test_analyst",
    "quick worker": "quick_worker",
}
FROZEN_ROLE_GROUPS = {
    "CONDUCTOR": "conductor",
    "MANAGER": "manager",
    "PROMPT_AUTHOR": "authors",
    "PREPASS": "authors",
    "SPEC_AUTHOR": "authors",
    "AUDIT_IMPL": "auditors",
    "AUDIT_REMED": "auditors",
    "AUDIT_SPEC": "auditors",
    "AUDIT_WAVE": "auditors",
    "AUDIT_CONSOL": "auditors",
    "AUDIT_OTHER": "auditors",
    "IMPL": "doing",
}
FROZEN_ROLE_BLOCKS = {
    "IMPL": "implementers",
    "PROSE": "implementers",
    "RESEARCH": "implementers",
    "SPEC_AUTHOR": "authors",
    "PROMPT_AUTHOR": "authors",
    "READER.planner": "authors",
    "CONDUCTOR": "conductor",
    "CONSOLIDATOR": "support",
    "READER.navigator": "support",
    "RECON_FALLBACK": "support",
    "SURVEY": "support",
    "ANALYST": "support",
    "PREPASS": "support",
    "HELPER": "helpers",
    "MEASURE_HELPER": "helpers",
}
FROZEN_BLOCKS = ("implementers", "authors", "findings", "deciding", "conductor", "support", "helpers")


def _frozen_telemetry_role(code):
    """Independent oracle for the old explicit-first and family/sub fallback."""
    if not code:
        return None
    if code in FROZEN_STAMP_ROW_ROLES:
        return FROZEN_STAMP_ROW_ROLES[code]
    family, _, position = code.partition(".")
    if family in FROZEN_TELEMETRY_FAMILIES:
        return FROZEN_TELEMETRY_FAMILIES[family]
    if family.startswith("AUDIT_"):
        return {"findings": "FINDINGS AUDITOR", "adjudicator": "ADJUDICATOR"}.get(position, "AUDITOR")
    return None


def _frozen_group_and_block(row):
    """Preserve the old display and allocator fallback rules, including case."""
    code = str(row or "").strip()
    family, _, position = code.partition(".")
    upper = family.upper()
    group = FROZEN_ROLE_GROUPS.get(upper, "auditors" if upper.startswith("AUDIT") else "other")
    if code in FROZEN_ROLE_BLOCKS:
        block = FROZEN_ROLE_BLOCKS[code]
    elif upper.startswith("AUDIT"):
        block = "deciding" if position.lower() in ("adjudicator", "verdict_writer") else "findings"
    else:
        block = FROZEN_ROLE_BLOCKS.get(upper, "unknown")
    return group, block


def _rate_table(rows):
    """Real allocator consumer with only model-file lookup replaced by a fixture."""
    allocator = importlib.import_module("oc_allocator")
    agents = SimpleNamespace(model=lambda name, where: "openai/h04-fixture")
    return allocator.RateTable(
        rows, agents, [("openai/", "h04")], {"h04": "points"},
    )


def _rate(role, mid=2.0):
    return {
        "agent": "h04-agent", "seat": role, "band": "fixture",
        "per_hour": {"low": mid / 2, "mid": mid, "high": mid * 1.5},
    }


@pytest.mark.parametrize("code", list(FROZEN_ROWS))
def test_every_frozen_code_keeps_telemetry_parity_except_the_named_tower_and_veto_additions(code):
    stamp = registry()
    telemetry = importlib.import_module("oc_telemetry")
    named = {"ANALYST.tower": "TOWER ANALYST", "ANALYST.veto": "SIDE-CHANNEL VETO"}
    expected = named[code] if code in named else _frozen_telemetry_role(code)
    assert stamp.telemetry_role(code) == expected
    assert telemetry._row_to_role(code) == expected


@pytest.mark.parametrize(
    "code",
    [
        None, "", "UNKNOWN_FAM.missing",
        *FROZEN_TELEMETRY_FAMILIES,
        *(f"{family}.unlisted_h04_position" for family in FROZEN_TELEMETRY_FAMILIES),
        "AUDIT_FUTURE", "AUDIT_FUTURE.findings", "AUDIT_FUTURE.adjudicator",
        "AUDIT_FUTURE.unlisted_h04_position", "AUDIT_WAVE.verdict_writer",
    ],
)
def test_telemetry_family_and_sub_position_fallbacks_are_preserved(code):
    stamp = registry()
    telemetry = importlib.import_module("oc_telemetry")
    expected = _frozen_telemetry_role(code)
    assert stamp.telemetry_role(code) == expected
    assert telemetry._row_to_role(code) == expected


def test_supported_telemetry_roles_remain_exactly_the_three_implementer_roles():
    stamp = registry()
    telemetry = importlib.import_module("oc_telemetry")
    assert stamp.telemetry_supported_roles() == FROZEN_SUPPORTED
    assert isinstance(stamp.telemetry_supported_roles(), frozenset)
    for role in (*FROZEN_SUPPORTED, "TEST AUTHOR", "CONDUCTOR", "HELPER", "SPEC AUTHOR", None):
        assert stamp.is_telemetry_supported(role) is (role in FROZEN_SUPPORTED)
    members = [
        {"sid": f"ses_h04_supported_{n}", "seat_role": role, "title": "A retitled fixture"}
        for n, role in enumerate(
            ("IMPLEMENTER", "STEP DOWN IMPLEMENTER", "STEP UP IMPLEMENTER", "TEST AUTHOR", "SPEC AUTHOR")
        )
    ]
    targets, skipped = telemetry.program_targets(SimpleNamespace(program=lambda _: members), "[ap:H04FIX]")
    assert [item["sid"] for item in targets] == [item["sid"] for item in members[:3]]
    assert [item["role"] for item in skipped] == ["TEST AUTHOR", "SPEC AUTHOR"]


@pytest.mark.parametrize(
    "role, expected",
    [*FROZEN_ALLOCATOR_SEAT_KINDS.items(), ("Manager", None), ("fork / forklift", None)],
)
def test_every_frozen_allocator_role_keeps_its_solver_seat_kind(role, expected):
    stamp = registry()
    assert stamp.allocator_seat_kind(role) == expected
    table = _rate_table([_rate(role)])
    rows, thin = table.problem_rows()
    assert thin == []
    if role == "Manager":
        assert rows == []
    else:
        assert {row.get("seat") for row in rows} == ({expected, None} if expected else {None})
        assert all(row["per_hour"] == {"low": 1.0, "mid": 2.0, "high": 3.0} for row in rows)


@pytest.mark.parametrize(
    "code",
    [
        *FROZEN_ROWS,
        None, "", "unknown", "UNKNOWN_FAM.missing", "IMPL.unlisted_h04_position",
        "AUDIT", "AUDIT_FUTURE.findings", "AUDIT_FUTURE.adjudicator", "AUDIT_FUTURE.verdict_writer",
        "AUDIT_FUTURE.unlisted_h04_position", " audit_future.ADJUDICATOR ",
        "audit_future.VERDICT_WRITER", "READER.unlisted_h04_position",
    ],
)
def test_every_frozen_row_and_audit_fallback_keeps_display_group_and_allocator_block(code):
    stamp = registry()
    rules = importlib.import_module("engine.meta.rules")
    group, block = _frozen_group_and_block(code)
    assert stamp.display_group(code) == group
    assert stamp.allocator_block(code) == block
    assert rules.role_group(code) == group
    assert rules.role_block(code) == block
    assert rules.BLOCKS == FROZEN_BLOCKS


def test_telemetry_allocator_and_rules_delete_their_private_role_maps():
    for name, retired in (
        ("oc_telemetry", ("_STAMP_ROW_ROLES",)),
        ("oc_allocator", ("SEAT_KINDS",)),
        ("engine.meta.rules", ("ROLE_GROUPS", "ROLE_BLOCKS")),
    ):
        module = importlib.import_module(name)
        for attribute in retired:
            assert not hasattr(module, attribute), f"H04 retires {name}.{attribute}"


def test_one_synthetic_row_reaches_already_imported_telemetry_allocator_and_rules(tmp_path, monkeypatch):
    telemetry = importlib.import_module("oc_telemetry")
    rules = importlib.import_module("engine.meta.rules")
    importlib.import_module("oc_allocator")
    stamp, _, _ = synthetic_registry(tmp_path, monkeypatch)
    role = SYNTHETIC_FIELDS["ledger_seat_role"]
    assert stamp.telemetry_role(SYNTHETIC_ROW) == SYNTHETIC_FIELDS["telemetry_role"]
    assert telemetry._row_to_role(SYNTHETIC_ROW) == SYNTHETIC_FIELDS["telemetry_role"]
    assert stamp.allocator_seat_kind(role) == "navigator"
    assert stamp.allocator_seat_kind(None, row=SYNTHETIC_ROW) == "navigator"
    rows, thin = _rate_table([_rate(role)]).problem_rows()
    assert thin == [] and {row.get("seat") for row in rows} == {"navigator", None}
    assert rules.role_group(SYNTHETIC_ROW) == "authors"
    assert rules.role_block(SYNTHETIC_ROW) == "helpers"
    assert stamp.display_group(SYNTHETIC_ROW) == "authors"
    assert stamp.allocator_block(SYNTHETIC_ROW) == "helpers"


def test_live_telemetry_support_uses_the_registry_not_a_frozen_supported_set(tmp_path, monkeypatch):
    telemetry = importlib.import_module("oc_telemetry")
    stamp, path, data = synthetic_registry(tmp_path, monkeypatch)
    session = {"sid": "ses_h04_supported_witness", "row": SYNTHETIC_ROW, "title": "A retitled fixture"}
    inventory = SimpleNamespace(program=lambda _: [session])
    role = SYNTHETIC_FIELDS["telemetry_role"]
    assert stamp.is_telemetry_supported(role) is True
    assert stamp.telemetry_supported_roles() == FROZEN_SUPPORTED | {role}
    assert telemetry.program_targets(inventory, "[ap:H04FIX]") == ([session], [])
    data["rows"][SYNTHETIC_ROW]["telemetry_supported"] = False
    write_registry(path, data)
    assert stamp.is_telemetry_supported(role) is False
    assert stamp.telemetry_supported_roles() == FROZEN_SUPPORTED
    targets, skipped = telemetry.program_targets(inventory, "[ap:H04FIX]")
    assert targets == [] and [item["role"] for item in skipped] == [role]


def test_synthetic_allocator_kind_controls_running_rate_blend(tmp_path, monkeypatch):
    synthetic_registry(tmp_path, monkeypatch)
    table = _rate_table([_rate("navigator", 7), _rate("helper", 31)])
    # No exact cell or legacy role exists for the witness. Its registry kind
    # must choose the navigator blend, not the agent's mixed seatless average.
    assert table.running("h04-agent", SYNTHETIC_FIELDS["ledger_seat_role"], "unseen", "points") == 7


def test_synthetic_allocator_kind_controls_hand_rate_tail(tmp_path, monkeypatch):
    allocator = importlib.import_module("oc_allocator")
    synthetic_registry(tmp_path, monkeypatch)
    pools = [{"id": "h04-pool", "group": "h04", "unit": "points"}]
    running = {
        "sessions": [{
            "sid": "ses_h04_tail", "agent": "h04-agent",
            "seat_role": SYNTHETIC_FIELDS["ledger_seat_role"], "pool": "h04-pool",
        }]
    }
    hand = {("h04-agent", "navigator"): 7.0, ("h04-agent", None): 29.0}
    tails, notes = allocator.running_tail(running, pools, _rate_table([]), hand, set(), set(), 0, 4, 2)
    assert notes == []
    assert tails["h04-pool"] == {
        "now": 7.0, "sessions": 1, "steady": 0.0, "lump": 14.0, "per_hour": 3.5,
    }


def test_synthetic_allocator_kind_controls_compliance_against_the_right_seat(tmp_path, monkeypatch):
    allocator = importlib.import_module("oc_allocator")
    synthetic_registry(tmp_path, monkeypatch)
    programs = [
        (
            "h04-program", "H04 program", "full",
            {"navigator": {"h04-allowed": 1}, "helper": {"h04-other": 1}},
            set(),
        )
    ]
    running = {
        "sessions": [{
            "sid": "ses_h04_wrong_kind", "agent": "h04-other",
            "seat_role": SYNTHETIC_FIELDS["ledger_seat_role"],
            "owner_kind": "program", "program": "h04-program",
        }]
    }
    rows, notes = allocator._compliance(programs, running, None)
    assert notes == []
    assert rows[0]["status"] == "off-allocation"
    assert rows[0]["off_allocation"] == [{
        "sid": "ses_h04_wrong_kind", "agent": "h04-other",
        "seat_role": SYNTHETIC_FIELDS["ledger_seat_role"],
        "why": "allocated h04-allowed as navigator",
    }]
