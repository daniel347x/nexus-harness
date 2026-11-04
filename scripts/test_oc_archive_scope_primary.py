"""WO-1 / AI-17: diagnostic labels never select or demote real scope primaries.

The fixture is the audit's open unit with a finished child socket and no FINAL
inside that socket. A sibling handle-first scope permits freezing the socket's
move before the current state changes; naming U itself at freeze time would
correctly prevent that move from ever being planned.
"""
import asyncio

import pytest

import oc_archive_cut as A
import oc_archive_inventory as I
import test_oc_archive_narrow as N


UNIT = "0000000d-1111-4111-8111-111111111111"
SOCKET = "0000000e-1111-4111-8111-111111111111"
OTHER = "0000000f-1111-4111-8111-111111111111"

# id, entry, an actually admitted unresolved token (not arbitrary label prose).
FAMILY = [
    ("wo1-emoji-caps", "🔵 ACTIVE [ap:UNIT00]", "ACTIVE"),
    ("wo1-caps-colon", "ACTIVE: [ap:UNIT00]", "ACTIVE"),
    ("wo1-unit-current", "U35: CURRENT [ap:UNIT00]", "CURRENT"),
    ("wo1-parentheses", "(RUNNING) [ap:UNIT00] U35", "RUNNING"),
    ("wo1-priority", "#1 PRIORITY [ap:UNIT00]", "PRIORITY"),
    ("wo1-quote-status", "> STATUS ACTIVE [ap:UNIT00]", "STATUS"),
    ("ai17-word", "Wave [ap:UNIT00]", "Wave"),
    ("ai17-caps", "ACTIVE [ap:UNIT00]", "ACTIVE"),
    ("ai17-unit-number", "Unit U35 [ap:UNIT00]", "Unit"),
    ("ai17-emoji-number", "🔵 STAGE2 [ap:UNIT00]", "STAGE2"),
    ("mixed-case", "Active: [ap:UNIT00]", None),
    ("date", "2026-11-04 [ap:UNIT00]", None),
    ("unit-number", "U35 [ap:UNIT00]", "U35"),
    ("emoji", "🔵 [ap:UNIT00]", None),
    ("dash", "- [ap:UNIT00]", None),
    ("asterisk-note", "* [ap:UNIT00] — note", None),
    ("handle-colon", "[ap:UNIT00]:", None),
    ("bare-core", "UNIT00", None),
    ("caps-bare-core", "ACTIVE UNIT00", "ACTIVE"),
    ("compact-short", "RUN UNIT00", "RUN"),
    ("two-handles", "[ap:UNIT00] [ap:OTHER0]", None),
    ("label-two-handles", "ACTIVE [ap:UNIT00] [ap:OTHER0]", "ACTIVE"),
    ("later-citation", "[ap:UNIT00] — cites [ap:OTHER0]", None),
    ("label-later-citation", "Wave [ap:UNIT00] — cites [ap:OTHER0]", "Wave"),
    ("handle-first", "[ap:UNIT00]", None),
    ("handle-first-description", "[ap:UNIT00] U35 OPEN, Implementation", None),
]
NESTED = [
    ("nested-word", ["[ap:UNIT00]", "Wave [ap:OTHER0]"], "Wave"),
    ("nested-caps", ["[ap:UNIT00]", "ACTIVE [ap:OTHER0]"], "ACTIVE"),
    ("nested-number", ["[ap:UNIT00]", "🔵 STAGE2 [ap:OTHER0]"], "STAGE2"),
]
NO_HANDLE = [("no-handle-word", "ACTIVE"), ("no-handle-date", "2026-11-04"), ("empty", "")]


@pytest.fixture(autouse=True)
def isolated_readers(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "nexus_backups"))
    for key, value in (("scope_unit", UNIT), ("scope_socket", SOCKET), ("scope_other", OTHER)):
        monkeypatch.setitem(N.IDS, key, value)


def scope_fake(*, nested=False, ambiguous=False, unit_dock=False):
    """Reuse the shipped file-reader fake, with only three owned inline records."""
    wf = N.Fake()
    # The shipped fake's real AP is WAVE: rename that unrelated identity so the
    # test label "Wave" is actually unresolved, not a valid earlier reference.
    wf.rows[N.IDS["wave"]]["name"] = "[ap:ARCHIVE0] closed container"
    def row(identifier, core, parent, note=""):
        return {"id": identifier, "name": f"[ap:{core}] record", "parent_id": parent, "note": note,
                "createdAt": 1, "modifiedAt": 1, "completed": False}
    wf.rows[UNIT] = row(UNIT, "DUP00" if ambiguous else "UNIT00", N.IDS["root"])
    if unit_dock:
        wf.rows[UNIT]["name"] += " #wfy-ns--local"
    wf.rows[SOCKET] = row(SOCKET, "SOCK00", UNIT, "## Result\ndone")
    wf.rows[OTHER] = row(OTHER, "DUP00" if ambiguous else "OTHER0", UNIT if nested else N.IDS["root"])
    wf.rows[N.IDS["state"]]["note"] = N.state_note(active_scopes=["[ap:ONE]"])
    return wf


async def observe_scope_case(entries, directory, *, nested=False, ambiguous=False, unit_dock=False):
    """The same observer runs against ccdbc59, the rejected pin and final bytes."""
    wf = scope_fake(nested=nested, ambiguous=ambiguous, unit_dock=unit_dock)
    root, _, frozen = await N.planned(wf, directory / "initial")
    entry = next(e for e in frozen["program"] + frozen["working"] if e["row"]["id"] == SOCKET)
    wf.rows[N.IDS["state"]]["note"] = N.state_note(active_scopes=entries)
    proof = await A.read_move_evidence(wf, root, entry, scry_dir=directory / "narrow")
    current, _, rows, interface, state = await A.read_program(wf, N.IDS["root"], scry_dir=directory / "full")
    output = A.plan_cut(current, rows, interface, state)
    moved = {i for e in output["program"] + output["working"] for i in e["member_ids"]}
    classes = [c for e in output["scope_entries"] for c in e["classifications"]]
    return {"entry_primaries": [e["primary_ids"] for e in output["scope_entries"]],
            "all_classes": classes,
            "unit_classes": [c for c in classes if c["id"] == UNIT],
            "other_classes": [c for c in classes if c["id"] == OTHER],
            "terminal_ids": sorted({c["id"] for c in classes if c["reason"] == "active_scope_terminal"}),
            "subtree_ids": sorted({c["id"] for c in classes if c["extent"] == "subtree"}),
            "socket_moved": SOCKET in moved, "narrow_eligible": proof["eligible"],
            "narrow_reasons": proof["reasons"], "narrow_warnings": proof.get("warnings", []),
            "warnings": output["warnings"]}


@pytest.mark.parametrize("name,entry,warning", FAMILY, ids=[c[0] for c in FAMILY])
def test_primary_family_retains_the_open_unit_in_plan_and_current_recheck(name, entry, warning, tmp_path):
    result = asyncio.run(observe_scope_case([entry], tmp_path))
    assert result["entry_primaries"] == [[UNIT]]
    assert result["unit_classes"] == [{"id": UNIT, "reason": "active_scope_terminal", "extent": "subtree"}]
    assert not result["socket_moved"] and not result["narrow_eligible"]
    assert result["narrow_reasons"]
    if warning:
        assert any(warning + " not found" in w for w in result["warnings"])
        assert any(warning + " not found" in w for w in result["narrow_warnings"])
    if "[ap:OTHER0]" in entry:
        assert result["other_classes"] == [{"id": OTHER, "reason": "active_scope_support", "extent": "connective"}]


@pytest.mark.parametrize("name,entries,warning", NESTED, ids=[c[0] for c in NESTED])
def test_new_primary_never_softens_an_old_terminal_ancestor(name, entries, warning, tmp_path):
    result = asyncio.run(observe_scope_case(entries, tmp_path, nested=True))
    assert result["entry_primaries"] == [[UNIT], [OTHER]]
    assert result["unit_classes"] == [{"id": UNIT, "reason": "active_scope_terminal", "extent": "subtree"}]
    assert result["other_classes"] == [{"id": OTHER, "reason": "active_scope_terminal", "extent": "subtree"}]
    assert not result["socket_moved"] and not result["narrow_eligible"]
    assert any(warning + " not found" in w for w in result["warnings"])


@pytest.mark.parametrize("name,entry", NO_HANDLE, ids=[c[0] for c in NO_HANDLE])
def test_no_resolving_token_creates_no_invented_keep(name, entry, tmp_path):
    result = asyncio.run(observe_scope_case([entry], tmp_path))
    assert result["entry_primaries"] == [[]] and result["unit_classes"] == []
    assert result["socket_moved"] and result["narrow_eligible"]
    assert result["warnings"]


def test_a_real_first_reference_stays_primary_and_a_later_unit_is_only_support(tmp_path):
    result = asyncio.run(observe_scope_case(["OTHER0 [ap:UNIT00]"], tmp_path))
    assert result["entry_primaries"] == [[OTHER]]
    assert result["unit_classes"] == [{"id": UNIT, "reason": "active_scope_support", "extent": "connective"}]
    assert result["socket_moved"] and result["narrow_eligible"]


def test_ambiguous_first_real_token_keeps_every_candidate_not_a_later_reference(tmp_path):
    result = asyncio.run(observe_scope_case(["ACTIVE [ap:DUP00]"], tmp_path, ambiguous=True))
    assert set(result["entry_primaries"][0]) == {UNIT, OTHER}
    assert set(result["terminal_ids"]) == {UNIT, OTHER}
    assert not result["socket_moved"] and not result["narrow_eligible"]
    assert any("ambiguous" in w for w in result["warnings"])


def test_one_scope_helper_owns_primary_terminal_anchor_and_explicit_roles():
    index = I.HandleIndex([{"id": UNIT, "name": "[ap:UNIT00] unit"},
                           {"id": OTHER, "name": "[ap:OTHER0] support"}])
    normal = I.scope_entry_handles("[ap:UNIT00] [ap:OTHER0]", index)
    assert normal["primary_ids"] == normal["anchor_primary_ids"] == [UNIT]
    assert normal["terminal_primary_ids"] == []
    newly = I.scope_entry_handles("Wave [ap:UNIT00] [ap:OTHER0]", index)
    assert newly["primary_ids"] == newly["terminal_primary_ids"] == [UNIT]
    assert newly["anchor_primary_ids"] == [] and newly["ids"] == [UNIT, OTHER]
    explicit = I.scope_entry_handles("ACTIVE subtree([ap:UNIT00] QQQQQQ)", index)
    assert explicit["explicit_subtree_ids"] == explicit["terminal_primary_ids"] == [UNIT]
    unknown = I.scope_entry_handles("QQQQQQ", index)
    assert all(unknown[k] == [] for k in ("primary_ids", "terminal_primary_ids", "anchor_primary_ids", "ids", "explicit_subtree_ids"))


@pytest.mark.parametrize("kind,entry,primary", [("root", "Wave [ap:ROOT]", N.IDS["root"]),
    ("dock", "Wave [ap:UNIT00]", UNIT)])
def test_newly_recognized_root_or_dock_is_terminal_in_both_readers(kind, entry, primary, tmp_path):
    result = asyncio.run(observe_scope_case([entry], tmp_path, unit_dock=kind == "dock"))
    assert result["entry_primaries"] == [[primary]]
    assert result["all_classes"] == [{"id": primary, "reason": "active_scope_terminal", "extent": "subtree"}]
    assert not result["socket_moved"] and not result["narrow_eligible"]
    assert "active_scope_terminal" in result["narrow_reasons"]
