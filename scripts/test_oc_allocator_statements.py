"""Contract tests for oc_allocator_statements (C2 / U6-P3): Room-only read, fenced pin/hold/set/never, explicit publish."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from engine.alloc import Allocator
from engine.purge import schema as purge_schema
from engine.state import StateRefused, schema as state_schema
from engine.store import Store
import oc_allocator_statements as statements


class Mirror:
    """In-memory Workflowy double capturing note edits and node.edit calls."""

    def __init__(self, *, fail: Exception | None = None):
        self.fail = fail
        self.pages: list[tuple[str, str]] = []
        self.notes: dict[str, str] = {"[ap:CKPT01]": "old cockpit"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def edit_note(self, handle, *, note):
        if self.fail is not None:
            raise self.fail
        self.pages.append((handle, note))
        return {"success": True}

    async def read_note(self, handle):
        return self.notes.get(handle, "")

    async def call(self, family, verb, params):
        assert (family, verb) == ("node", "edit")
        self.pages.append((params["node_handle"], params["note"]))
        return {"success": True, "edits_applied": 1}


def finish(value):
    return asyncio.run(value)


def _seed_store(store: Store) -> None:
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session / Room.program projects purge_state from purges.
    purge_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        for pid in ("[ap:PROG01]", "[ap:PROG02]"):
            tx.execute(
                "INSERT OR IGNORE INTO programs (id, kind, title, lifecycle, excluded_families) "
                "VALUES (?, 'full', ?, 'open', '[]')",
                (pid, f"Program {pid}"),
            )
        for sid, prog, role, seat, holds_seat in (
            ("ses_primary", None, "manager", "role:primary", 1),
            ("ses_alloc", None, "allocator", "role:allocator", 1),
            ("ses_cond1", "[ap:PROG01]", "conductor", "program:[ap:PROG01]", 1),
            ("ses_other", "[ap:PROG02]", "conductor", "program:[ap:PROG02]", 1),
        ):
            tx.execute(
                "INSERT OR IGNORE INTO sessions "
                "(id, engine, program, role, seat, holds_seat, covered_seq, close_on_done, live_state) "
                "VALUES (?, 'opencode', ?, ?, ?, ?, 0, 0, 'running')",
                (sid, prog, role, seat, holds_seat),
            )


@pytest.fixture(autouse=True)
def _isolated_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_primary")
    store = Store.open(create=True)
    try:
        _seed_store(store)
    finally:
        store.close()


def rows(table, where="", args=()):
    store = Store.open()
    try:
        return [dict(row) for row in store.read(f"SELECT * FROM {table} {where}", args)]
    finally:
        store.close()


def seed_queue(*programs, **extra):
    store = Store.open()
    try:
        alloc = Allocator(store)
        for idx, program in enumerate(programs):
            alloc.create_queue_entry(
                row={
                    "queue_key": program,
                    "program": program,
                    "words": f"words {program}",
                    "class": "important",
                    "care": "flexible",
                    "sort_order": idx,
                    **extra,
                },
                caller="ses_primary",
                env={},
            )
    finally:
        store.close()


def seed_global_ladder(name: str, tiers: dict[str, list[str]], *, roles=()):
    store = Store.open()
    try:
        alloc = Allocator(store)
        ladder_id = f"global:{name}"
        rungs = []
        for tier, agents in tiers.items():
            for ordinal, agent in enumerate(agents):
                rungs.append({
                    "ladder_id": ladder_id,
                    "tier": tier,
                    "ordinal": ordinal,
                    "agent": agent,
                })
        alloc.create_ladder(
            row={
                "ladder_id": ladder_id,
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": name,
                "roles_json": list(roles),
                "enabled": 1,
                "pinned": 0,
            },
            rungs=rungs,
            caller="ses_primary",
            env={},
        )
    finally:
        store.close()


def test_read_composes_strictly_from_room_and_writes_only_explicit_out(tmp_path):
    seed_queue("[ap:PROG01]")
    seed_global_ladder("implementers", {"preferred": ["quick-opus55-high", "quick-sol61-high"]}, roles=["implementer"])

    out_path = tmp_path / "statements.json"
    result = finish(statements.read(out=out_path))
    assert result["schema"] == "allocator-statements/1"
    assert [e["program"] for e in result["queue"]["entries"]] == ["[ap:PROG01]"]
    assert result["ladders"]["block"]["seat_ladders"]["implementers"]["preferred"] == [
        "quick-opus55-high",
        "quick-sol61-high",
    ]
    assert result["programs"]["[ap:PROG01]"]["conductor_session"] == "ses_cond1"
    assert result["programs"]["[ap:PROG01]"]["conductor_model"] == "not known"
    assert json.loads(out_path.read_text(encoding="utf-8")) == result


def test_pin_requires_enabled_and_publishes_room_ladders_mirror():
    wf = Mirror()
    with pytest.raises(ValueError, match="enabled"):
        finish(statements.pin(wf, "[ap:PROG01]", "builders"))

    assert finish(statements.pin(wf, "[ap:PROG01]", "builders", enabled=1)) is True
    ladder = rows("alloc_ladders", "WHERE ladder_id=?", ("program:[ap:PROG01]:builders",))[0]
    assert (ladder["scope_kind"], ladder["scope_key"], ladder["pinned"], ladder["enabled"], ladder["updated_by"]) == (
        "program",
        "[ap:PROG01]",
        1,
        1,
        "ses_primary",
    )
    assert wf.pages and wf.pages[0][0] == "[ap:UM3CSW]"
    assert finish(statements.pin(wf, "[ap:PROG01]", "builders", enabled=1)) is False
    assert finish(statements.pin(wf, "[ap:PROG01]", "builders", off=True)) is True
    assert rows("alloc_ladders", "WHERE ladder_id=?", ("program:[ap:PROG01]:builders",))[0]["pinned"] == 0
    assert finish(statements.pin(wf, "[ap:PROG01]", "builders", off=True)) is False


def test_hold_and_set_change_only_their_typed_columns_and_refuse_ordinary():
    seed_queue("[ap:PROG01]")
    wf = Mirror()
    assert finish(statements.hold(wf, "[ap:PROG01]", "3")) is True
    assert rows("alloc_queue")[0]["lines_fixed"] == 3
    assert rows("alloc_queue")[0]["updated_by"] == "ses_primary"
    assert finish(statements.hold(wf, "[ap:PROG01]", "off")) is True
    assert rows("alloc_queue")[0]["lines_fixed"] is None

    assert finish(statements.set(wf, "[ap:PROG01]", "class", "critical")) is True
    assert rows("alloc_queue")[0]["class"] == "critical"

    with pytest.raises(ValueError, match="ordinary"):
        finish(statements.set(wf, "[ap:PROG01]", "class", "ordinary"))
    assert rows("alloc_queue")[0]["class"] == "critical"

    assert finish(statements.set(wf, "[ap:PROG01]", "care", "8")) is True
    assert rows("alloc_queue")[0]["care"] == "careful"
    assert finish(statements.set(wf, "[ap:PROG01]", "care", "careful")) is False
    assert wf.pages and all(handle == "[ap:153CP4]" for handle, _ in wf.pages)


def test_a_correction_names_a_missing_entry_instead_of_writing_one():
    wf = Mirror()
    with pytest.raises(ValueError, match="no allocator queue entry"):
        finish(statements.hold(wf, "[ap:PROG01]", 1))
    assert not wf.pages


def test_never_removes_only_the_named_seat_from_named_global_ladder_under_primary():
    seed_global_ladder(
        "findings",
        {"preferred": ["quick-sol61-high", "quick-glm53sub-flash-high"]},
        roles=["finder"],
    )
    seed_global_ladder(
        "deciding",
        {"acceptable": ["quick-glm53sub-flash-high", "quick-sol61-high"]},
        roles=["adjudicator"],
    )
    wf = Mirror()
    # Non-primary caller (role:allocator) is refused on global ladder edit
    with pytest.raises(StateRefused) as err:
        finish(statements.never(wf, "quick-glm53sub-flash-high", "findings", caller="ses_alloc", env={}))
    assert err.value.code == "no_authority"

    assert finish(statements.never(wf, "quick-glm53sub-flash-high", "findings")) is True
    findings_rungs = rows("alloc_ladder_rungs", "WHERE ladder_id='global:findings'")
    deciding_rungs = rows("alloc_ladder_rungs", "WHERE ladder_id='global:deciding'")
    assert [r["agent"] for r in findings_rungs] == ["quick-sol61-high"]
    assert {r["agent"] for r in deciding_rungs} == {"quick-glm53sub-flash-high", "quick-sol61-high"}


def test_publish_requires_explicit_cockpit_node_without_env(tmp_path):
    cockpit_file = tmp_path / "cockpit.md"
    cockpit_file.write_text("# Cockpit\n", encoding="utf-8")
    wf = Mirror()
    with pytest.raises(ValueError, match="--cockpit-node"):
        finish(statements.publish(wf, str(cockpit_file)))

    handle = finish(statements.publish(wf, str(cockpit_file), {"cockpit_node": "[ap:CKPT01]"}))
    assert handle == "[ap:CKPT01]"
    assert wf.pages == [("[ap:CKPT01]", "# Cockpit\n")]


@pytest.mark.parametrize("verb", ["read", "settings", "pin", "hold", "never", "set", "publish"])
def test_every_statements_verb_answers_help(verb):
    assert statements.main([verb, "--help"]) == 0


def test_main_settings_reports_without_a_state_file(capsys):
    rc = statements.main(["settings", "--ladders", "[ap:UM3CSW]", "--queue", "[ap:153CP4]"])
    assert rc == 0
    assert "engine.sqlite3" in capsys.readouterr().err


def test_main_read_error_exits_two_without_a_file(tmp_path, monkeypatch, capsys):
    out_file = tmp_path / "out.json"

    async def _boom(*a, **kw):
        raise RuntimeError("store unreadable")

    monkeypatch.setattr(statements, "read", _boom)
    assert statements.main(["read", "--out", str(out_file)]) == 2
    assert not out_file.exists()
    assert "store unreadable" in capsys.readouterr().err
