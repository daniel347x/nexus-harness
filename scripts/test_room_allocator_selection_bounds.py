"""A29–A32: allocator readers select stored identities and scopes at Room before projection."""
from __future__ import annotations

import asyncio
import json

import pytest

import oc_allocator_queue
import oc_allocator_statements as statements
import oc_room
from engine.alloc import render as alloc_render
from engine.alloc.store import Allocator
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import ReadSnapshot, Store

TARGET_KEY = "queue-key-target"
TARGET_PROGRAM = "[ap:PROG01]"
TARGET_HOLD = "hold-target"
TARGET_LADDER = f"program:{TARGET_PROGRAM}:builders"
TARGET_DIRECTIVE = f"directive:{TARGET_PROGRAM}:1"
REMOVED_KEY = "queue-key-removed"
PROGRAM_NOISE = 2500
OVERLAY_NOISE = 2500
DIRECTIVE_NOISE = 5000
QUEUE_NOISE = 3000
GLOBAL_IDS = {"global:*:core", "global:*:deciding", "global:*:findings"}
GLOBAL_ORDER = ["global:*:core", "global:*:deciding", "global:*:findings"]
NOISE_TOTAL_LADDERS = PROGRAM_NOISE + OVERLAY_NOISE + 2


class Mirror:
    """In-memory Workflowy double capturing mirror note edits."""

    def __init__(self):
        self.pages = []

    async def edit_note(self, handle, *, note):
        self.pages.append((handle, note))
        return {"success": True}


class RoomProbe:
    """Record actual Room projections, SQL arguments and EXPLAIN QUERY PLAN for allocator reads."""

    def __init__(self, monkeypatch):
        self.projected = []
        self.reads = []
        self.plans = []
        original_alloc_json = Room._alloc_json
        original_read = ReadSnapshot.read

        def project(row):
            data = dict(row)
            if "hold_id" in data:
                kind, identity = "hold", data.get("hold_id")
            elif "ladder_id" in data:
                kind, identity = "ladder", data.get("ladder_id")
            elif "directive_id" in data:
                kind, identity = "directive", data.get("directive_id")
            else:
                kind, identity = "queue", data.get("queue_key")
            self.projected.append((kind, identity))
            return original_alloc_json(row)

        def read(snapshot, sql, args=()):
            rows = original_read(snapshot, sql, args)
            if sql.startswith("SELECT * FROM alloc_"):
                self.reads.append((sql, tuple(args), [dict(row) for row in rows]))
                plan_rows = original_read(snapshot, "EXPLAIN QUERY PLAN " + sql, args)
                self.plans.extend(dict(row)["detail"] for row in plan_rows)
            return rows

        monkeypatch.setattr(Room, "_alloc_json", staticmethod(project))
        monkeypatch.setattr(ReadSnapshot, "read", read)

    def reset(self):
        self.projected.clear()
        self.reads.clear()
        self.plans.clear()

    def projected_ids(self, kind):
        return [identity for item_kind, identity in self.projected if item_kind == kind]

    def sql_reads(self, table):
        prefix = f"SELECT * FROM {table}"
        return [(sql, args, rows) for sql, args, rows in self.reads if sql.startswith(prefix)]


def _seed_sessions(tx):
    tx.executemany(
        "INSERT INTO sessions(id, engine, role, live_state, started_at, last_activity_at, "
        "holds_seat, covered_seq, close_on_done) "
        "VALUES (?, 'opencode', 'worker', 'stopped', 1, 1, 0, 0, 0)",
        [(f"noise-session-{number:05d}",) for number in range(5000)],
    )
    tx.execute(
        "INSERT INTO sessions(id, engine, program, role, seat, holds_seat, covered_seq, close_on_done, live_state) "
        "VALUES ('ses_primary', 'opencode', NULL, 'manager', 'role:primary', 1, 0, 0, 'running')"
    )


def _seed_queue(tx):
    tx.executemany(
        "INSERT INTO alloc_queue(queue_key, program, words, note, class, care, state, "
        "start_cmd_json, sort_order, version, updated_at, updated_by) "
        "VALUES (?, ?, '', '', 'important', 'flexible', 'active', '[]', ?, 1, 1.0, 'fixture')",
        [
            (f"noise-key-{number:05d}", f"[ap:N{number:05d}]", number)
            for number in range(QUEUE_NOISE)
        ],
    )
    tx.executemany(
        "INSERT INTO alloc_holds(hold_id, queue_key, program, state, owner_seat, created_by, held_at, "
        "release_kind, release_at, reason_text, version, updated_at, updated_by) "
        "VALUES (?, ?, ?, 'active', 'role:allocator', 'fixture', ?, 'manual', NULL, '', 1, 1.0, 'fixture')",
        [
            (f"hold-noise-{number:05d}", f"noise-key-{number:05d}", f"[ap:N{number:05d}]", float(number))
            for number in range(QUEUE_NOISE)
        ],
    )
    tx.execute(
        "INSERT INTO alloc_queue(queue_key, program, words, note, class, care, state, "
        "start_cmd_json, sort_order, version, updated_at, updated_by) "
        "VALUES (?, NULL, '', '', 'important', 'flexible', 'active', '[]', 9000, 1, 1.0, 'fixture')",
        (TARGET_KEY,),
    )
    tx.execute(
        "INSERT INTO alloc_holds(hold_id, queue_key, program, state, owner_seat, created_by, held_at, "
        "release_kind, release_at, reason_text, version, updated_at, updated_by) "
        "VALUES (?, ?, NULL, 'active', 'role:primary', 'fixture', 50.0, 'manual', NULL, '', 1, 1.0, 'fixture')",
        (TARGET_HOLD, TARGET_KEY),
    )
    tx.execute(
        "INSERT INTO alloc_holds(hold_id, queue_key, program, state, owner_seat, created_by, held_at, "
        "release_kind, release_at, reason_text, version, updated_at, updated_by) "
        "VALUES ('hold-target-lifted', ?, NULL, 'lifted', 'role:primary', 'fixture', 40.0, 'manual', NULL, "
        "'', 1, 1.0, 'fixture')",
        (TARGET_KEY,),
    )
    tx.execute(
        "INSERT INTO alloc_queue(queue_key, program, words, note, class, care, state, "
        "start_cmd_json, sort_order, version, updated_at, updated_by) "
        "VALUES (?, ?, '', '', 'important', 'flexible', 'active', '[]', 9001, 1, 1.0, 'fixture')",
        (TARGET_PROGRAM, TARGET_PROGRAM),
    )
    tx.execute(
        "INSERT INTO alloc_holds(hold_id, queue_key, program, state, owner_seat, created_by, held_at, "
        "release_kind, release_at, reason_text, version, updated_at, updated_by) "
        "VALUES ('hold-program-target', ?, ?, 'active', 'role:primary', 'fixture', 60.0, 'manual', NULL, "
        "'', 1, 1.0, 'fixture')",
        (TARGET_PROGRAM, TARGET_PROGRAM),
    )
    tx.execute(
        "INSERT INTO alloc_queue(queue_key, program, words, note, class, care, state, "
        "start_cmd_json, sort_order, version, updated_at, updated_by) "
        "VALUES (?, NULL, '', '', 'important', 'flexible', 'removed', '[]', 9002, 1, 1.0, 'fixture')",
        (REMOVED_KEY,),
    )


def _seed_ladders(tx):
    program_ladders = [
        (f"program:[ap:N{number:05d}]:core", f"[ap:N{number:05d}]", "core", number)
        for number in range(PROGRAM_NOISE)
    ]
    overlay_ladders = [
        (f"crunch_overlay:boom:overlay-{number}", "boom", f"overlay-{number}", number)
        for number in range(OVERLAY_NOISE)
    ]
    tx.executemany(
        "INSERT INTO alloc_ladders(ladder_id, scope_kind, scope_key, ladder_name, roles_json, "
        "enabled, pinned, version, updated_at, updated_by) "
        "VALUES (?, 'program', ?, ?, '[\"worker\"]', 1, 0, 1, 1.0, 'fixture')",
        [(ladder_id, scope_key, name) for ladder_id, scope_key, name, _ in program_ladders],
    )
    tx.executemany(
        "INSERT INTO alloc_ladders(ladder_id, scope_kind, scope_key, ladder_name, roles_json, "
        "enabled, pinned, version, updated_at, updated_by) "
        "VALUES (?, 'crunch_overlay', ?, ?, '[\"worker\"]', 1, 0, 1, 1.0, 'fixture')",
        [(ladder_id, scope_key, name) for ladder_id, scope_key, name, _ in overlay_ladders],
    )
    tx.executemany(
        "INSERT INTO alloc_ladder_rungs(ladder_id, tier, ordinal, agent, model, effort, account, "
        "route_pool, banned) VALUES (?, 'preferred', 0, 'noise-agent', '', '', '', '', 0)",
        [(ladder_id,) for ladder_id, _, _, _ in program_ladders]
        + [(ladder_id,) for ladder_id, _, _, _ in overlay_ladders],
    )
    for ladder_id, scope_kind, scope_key, ladder_name, roles, enabled, pinned, rungs in (
        (
            "global:*:core", "global", "*", "core", ["implementer", "auditor"], 1, 0,
            (
                ("preferred", 0, "quick-neon-xhigh", 0),
                ("preferred", 1, "quick-banned", 1),
                ("acceptable", 0, "quick-sol61-high", 0),
            ),
        ),
        (
            "global:*:deciding", "global", "*", "deciding", ["adjudicator"], 1, 0,
            (("last_resort", 0, "quick-opus55-high", 0),),
        ),
        (
            "global:*:findings", "global", "*", "findings", ["finder"], 1, 0,
            (
                ("preferred", 0, "quick-sol61-high", 0),
                ("preferred", 1, "keep-agent", 0),
            ),
        ),
        (
            TARGET_LADDER, "program", TARGET_PROGRAM, "builders", [], 1, 0,
            (("preferred", 0, "quick-opus55-high", 0),),
        ),
        (
            f"program:{TARGET_PROGRAM}:findings", "program", TARGET_PROGRAM, "findings", ["finder"], 1, 0,
            (("preferred", 0, "quick-sol61-high", 0),),
        ),
    ):
        tx.execute(
            "INSERT INTO alloc_ladders(ladder_id, scope_kind, scope_key, ladder_name, roles_json, "
            "enabled, pinned, version, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1.0, 'fixture')",
            (ladder_id, scope_kind, scope_key, ladder_name, json.dumps(roles), enabled, pinned),
        )
        tx.executemany(
            "INSERT INTO alloc_ladder_rungs(ladder_id, tier, ordinal, agent, model, effort, account, "
            "route_pool, banned) VALUES (?, ?, ?, ?, '', '', '', '', ?)",
            [
                (ladder_id, tier, ordinal, agent, banned)
                for tier, ordinal, agent, banned in rungs
            ],
        )


def _seed_directives(tx):
    noise = [
        (f"directive-noise-{number:05d}", f"[ap:D{number:05d}]", 1000.0 + number, str(number + 10))
        for number in range(DIRECTIVE_NOISE)
    ]
    tx.executemany(
        "INSERT INTO alloc_directives(directive_id, directive_version, program, verb, disposition, "
        "supersedes_directive_id, message_id, has_lines, lines, lines_held_by_dan, has_audit_level, "
        "audit_level, has_seats, has_closed_families, closed_families_json, has_wait, wait_until, "
        "wait_reason, wait_account, why, has_line_summary, line_summary, has_message_body, message_body, "
        "created_at, created_by) "
        "VALUES (?, 1, ?, 'run', 'superseded', NULL, ?, 0, NULL, 0, 0, NULL, 0, 0, NULL, 0, NULL, '', '', "
        "'noise', 0, NULL, 0, NULL, ?, 'ses_primary')",
        [(directive_id, program, message_id, created_at) for directive_id, program, created_at, message_id in noise],
    )
    tx.executemany(
        "INSERT INTO alloc_directive_seats(directive_id, role_or_ladder, rank_order, agent, account, slot_count) "
        "VALUES (?, 'worker', 0, 'noise-agent', '', 1)",
        [(directive_id,) for directive_id, _, _, _ in noise],
    )
    tx.execute(
        "INSERT INTO alloc_directives(directive_id, directive_version, program, verb, disposition, "
        "supersedes_directive_id, message_id, has_lines, lines, lines_held_by_dan, has_audit_level, "
        "audit_level, has_seats, has_closed_families, closed_families_json, has_wait, wait_until, "
        "wait_reason, wait_account, why, has_line_summary, line_summary, has_message_body, message_body, "
        "created_at, created_by) "
        "VALUES (?, 1, ?, 'run', 'effective', NULL, '1', 1, 2, 0, 0, NULL, 1, 0, NULL, 0, NULL, '', '', "
        "'fixture', 0, NULL, 0, NULL, 1.0, 'ses_primary')",
        (TARGET_DIRECTIVE, TARGET_PROGRAM),
    )
    tx.executemany(
        "INSERT INTO alloc_directive_seats(directive_id, role_or_ladder, rank_order, agent, account, slot_count) "
        "VALUES (?, ?, ?, ?, '', ?)",
        [
            (TARGET_DIRECTIVE, "worker", 0, "agent-a", 1),
            (TARGET_DIRECTIVE, "auditor", 1, "agent-b", 2),
        ],
    )


@pytest.fixture
def allocator_world(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_primary")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    store = Store.open(create=True)
    try:
        state_schema.ensure(store)
        purge_schema.ensure(store)
        Allocator(store)
        with store.write("state") as tx:
            _seed_sessions(tx)
        with store.write("alloc") as tx:
            _seed_queue(tx)
            _seed_ladders(tx)
            _seed_directives(tx)
    finally:
        store.close()
    return tmp_path / "engine" / "engine.sqlite3"


def test_queue_key_arm_selects_exact_queue_and_active_hold(allocator_world, monkeypatch):
    probe = RoomProbe(monkeypatch)
    room = Room.open(allocator_world)
    try:
        entry, hold = oc_allocator_queue._entry_and_hold(room, TARGET_KEY)
        assert entry is not None and entry["queue_key"] == TARGET_KEY
        assert hold is not None and hold["hold_id"] == TARGET_HOLD
        assert probe.projected_ids("queue") == [TARGET_KEY]
        assert probe.projected_ids("hold") == [TARGET_HOLD]
        queue_reads = probe.sql_reads("alloc_queue")
        hold_reads = probe.sql_reads("alloc_holds")
        assert len(queue_reads) == 1 and len(hold_reads) == 1
        assert "WHERE queue_key=?" in queue_reads[0][0]
        assert queue_reads[0][1] == (TARGET_KEY,)
        assert TARGET_KEY not in queue_reads[0][0]
        assert "WHERE queue_key=? AND state='active'" in hold_reads[0][0]
        assert hold_reads[0][1] == (TARGET_KEY,)
        assert any("sqlite_autoindex_alloc_queue_1" in plan for plan in probe.plans)
        assert any("alloc_idx_holds_active_queue" in plan for plan in probe.plans)
        assert not any("SCAN alloc_queue" in plan or "SCAN alloc_holds" in plan for plan in probe.plans)

        # The exact-program arm keeps its program selection and its own index behavior.
        probe.reset()
        prog_entry, prog_hold = oc_allocator_queue._entry_and_hold(room, TARGET_PROGRAM)
        assert prog_entry is not None and prog_entry["program"] == TARGET_PROGRAM
        assert prog_hold is not None and prog_hold["program"] == TARGET_PROGRAM
        assert probe.projected_ids("queue") == [TARGET_PROGRAM]
        assert probe.projected_ids("hold") == ["hold-program-target"]
        assert probe.sql_reads("alloc_queue")[0][1] == (TARGET_PROGRAM,)
        assert probe.sql_reads("alloc_holds")[0][1] == (TARGET_PROGRAM,)
        assert any("sqlite_autoindex_alloc_queue_2" in plan for plan in probe.plans)
        assert any("alloc_idx_holds_program_state" in plan for plan in probe.plans)

        # Stored choices and defaults stay intact for the direct Room readers.
        assert room.allocator_queue(queue_key=TARGET_KEY)["items"][0]["queue_key"] == TARGET_KEY
        assert room.allocator_queue(queue_key=REMOVED_KEY)["items"] == []
        assert room.allocator_queue(queue_key=REMOVED_KEY, include_removed=True)["items"][0]["queue_key"] == REMOVED_KEY
        assert room.allocator_queue(queue_key=TARGET_KEY, program=TARGET_PROGRAM)["items"] == []
        bad_program = room.allocator_queue(program="not-an-ap")
        assert bad_program["ok"] is False and bad_program["code"] == "invalid_argument"
        assert room.allocator_queue(queue_key="")["items"] == []
        active_holds = room.allocator_holds(queue_key=TARGET_KEY, active_only=True)["items"]
        assert [row["hold_id"] for row in active_holds] == [TARGET_HOLD]
        all_holds = room.allocator_holds(queue_key=TARGET_KEY, active_only=False)["items"]
        assert {row["hold_id"] for row in all_holds} == {TARGET_HOLD, "hold-target-lifted"}
        assert room.allocator_holds(queue_key="")["items"] == []
        assert len(room.allocator_queue()["items"]) == QUEUE_NOISE + 2
        assert len(room.allocator_holds()["items"]) == QUEUE_NOISE + 2
    finally:
        room.store.close()


def test_ladders_snapshot_selects_only_global_raw_ladders(allocator_world, monkeypatch):
    probe = RoomProbe(monkeypatch)
    room = Room.open(allocator_world)
    try:
        snapshot = alloc_render.ladders_snapshot(room)
        assert [row["ladder_id"] for row in snapshot["ladders"]] == GLOBAL_ORDER
        assert {rung["ladder_id"] for rung in snapshot["rungs"]} == GLOBAL_IDS
        assert probe.projected_ids("ladder") == GLOBAL_ORDER
        ladder_reads = probe.sql_reads("alloc_ladders")
        rung_reads = probe.sql_reads("alloc_ladder_rungs")
        assert len(ladder_reads) == 1 and len(rung_reads) == 1
        assert "WHERE scope_kind=?" in ladder_reads[0][0]
        assert ladder_reads[0][1] == ("global",)
        assert {row["ladder_id"] for row in rung_reads[0][2]} == GLOBAL_IDS
        assert "scope_kind=?" in rung_reads[0][0] and rung_reads[0][1] == ("global",)
        assert any("sqlite_autoindex_alloc_ladders_2" in plan for plan in probe.plans)
        assert any("sqlite_autoindex_alloc_ladder_rungs_1" in plan for plan in probe.plans)
        assert not any("SCAN alloc_ladders" in plan or "SCAN alloc_ladder_rungs" in plan for plan in probe.plans)

        # Defaults and the exact ladder_id selector stay literal and complete where asked.
        assert len(room.allocator_ladders(resolved=False)["items"]) == NOISE_TOTAL_LADDERS + len(GLOBAL_IDS)
        selected = room.allocator_ladders(ladder_id=TARGET_LADDER, resolved=False)["items"]
        assert [row["ladder_id"] for row in selected] == [TARGET_LADDER]
        assert {rung["ladder_id"] for rung in selected[0]["rungs"]} == {TARGET_LADDER}
        assert room.allocator_ladders(ladder_id="missing-ladder", resolved=False)["items"] == []
        assert room.allocator_ladders(ladder_id="", resolved=False)["items"] == []
        assert room.allocator_ladders(scope_kind="", resolved=False)["items"] == []
        assert room.allocator_ladders(scope_kind="global", ladder_id=TARGET_LADDER, resolved=False)["items"] == []
        resolved = room.allocator_ladders(resolved=True)
        assert resolved["ok"] is True and "core" in resolved["data"]["ladders"]
        assert "no_chinese" not in resolved["data"]["ladders"]["core"]
    finally:
        room.store.close()


def test_statements_mirror_selects_only_global_ladders(allocator_world, monkeypatch):
    probe = RoomProbe(monkeypatch)
    mirror = Mirror()
    result = asyncio.run(statements._mirror_ladders(mirror))
    assert result["mirror_synced"] is True and result["handle"] == "[ap:UM3CSW]"
    assert mirror.pages and mirror.pages[0][0] == "[ap:UM3CSW]"
    text = mirror.pages[0][1]
    assert "core:" in text and "deciding:" in text and "findings:" in text
    assert "overlay-" not in text and "noise-agent" not in text
    assert probe.projected_ids("ladder") == GLOBAL_ORDER
    ladder_reads = probe.sql_reads("alloc_ladders")
    rung_reads = probe.sql_reads("alloc_ladder_rungs")
    assert len(ladder_reads) == 1 and "WHERE scope_kind=?" in ladder_reads[0][0]
    assert ladder_reads[0][1] == ("global",)
    assert {row["ladder_id"] for row in rung_reads[0][2]} == GLOBAL_IDS
    assert any("sqlite_autoindex_alloc_ladders_2" in plan for plan in probe.plans)
    assert any("sqlite_autoindex_alloc_ladder_rungs_1" in plan for plan in probe.plans)
    assert not any("SCAN alloc_ladders" in plan or "SCAN alloc_ladder_rungs" in plan for plan in probe.plans)


def test_statements_never_selects_only_global_ladders(allocator_world, monkeypatch):
    probe = RoomProbe(monkeypatch)
    changed = asyncio.run(statements.never(None, "quick-sol61-high", "findings"))
    assert changed is True
    assert probe.projected_ids("ladder") == GLOBAL_ORDER
    ladder_reads = probe.sql_reads("alloc_ladders")
    rung_reads = probe.sql_reads("alloc_ladder_rungs")
    assert len(ladder_reads) == 1 and "WHERE scope_kind=?" in ladder_reads[0][0]
    assert ladder_reads[0][1] == ("global",)
    assert {row["ladder_id"] for row in rung_reads[0][2]} == GLOBAL_IDS
    assert any("sqlite_autoindex_alloc_ladders_2" in plan for plan in probe.plans)
    assert any("sqlite_autoindex_alloc_ladder_rungs_1" in plan for plan in probe.plans)
    assert not any("SCAN alloc_ladders" in plan or "SCAN alloc_ladder_rungs" in plan for plan in probe.plans)
    probe.reset()
    room = Room.open(allocator_world)
    try:
        rows = {row["ladder_id"]: row for row in room.allocator_ladders(scope_kind="global", resolved=False)["items"]}
        assert [rung["agent"] for rung in rows["global:*:findings"]["rungs"]] == ["keep-agent"]
        assert "quick-sol61-high" in [rung["agent"] for rung in rows["global:*:core"]["rungs"]]
        program_findings = room.allocator_ladders(
            ladder_id=f"program:{TARGET_PROGRAM}:findings", resolved=False
        )["items"][0]
        assert [rung["agent"] for rung in program_findings["rungs"]] == ["quick-sol61-high"]
    finally:
        room.store.close()


def test_statements_pin_selects_exact_program_ladder(allocator_world, monkeypatch):
    probe = RoomProbe(monkeypatch)
    changed = asyncio.run(statements.pin(None, TARGET_PROGRAM, "builders", enabled=1))
    assert changed is True
    assert probe.projected_ids("ladder") == [TARGET_LADDER]
    ladder_reads = probe.sql_reads("alloc_ladders")
    rung_reads = probe.sql_reads("alloc_ladder_rungs")
    assert len(ladder_reads) == 1 and "WHERE ladder_id=?" in ladder_reads[0][0]
    assert ladder_reads[0][1] == (TARGET_LADDER, TARGET_PROGRAM)
    assert {row["ladder_id"] for row in rung_reads[0][2]} == {TARGET_LADDER}
    assert any("sqlite_autoindex_alloc_ladders_1" in plan for plan in probe.plans)
    assert any("sqlite_autoindex_alloc_ladder_rungs_1" in plan for plan in probe.plans)
    assert not any("SCAN alloc_ladders" in plan or "SCAN alloc_ladder_rungs" in plan for plan in probe.plans)
    probe.reset()
    changed_new = asyncio.run(statements.pin(None, TARGET_PROGRAM, "new-ladders", enabled=1))
    assert changed_new is True
    assert probe.projected_ids("ladder") == []
    assert probe.sql_reads("alloc_ladders")[0][1] == (f"program:{TARGET_PROGRAM}:new-ladders", TARGET_PROGRAM)
    room = Room.open(allocator_world)
    try:
        updated = room.allocator_ladders(ladder_id=TARGET_LADDER, resolved=False)["items"][0]
        assert (updated["pinned"], updated["version"], updated["scope_kind"], updated["scope_key"]) == (
            1, 2, "program", TARGET_PROGRAM,
        )
        created = room.allocator_ladders(ladder_id=f"program:{TARGET_PROGRAM}:new-ladders", resolved=False)["items"][0]
        assert (created["pinned"], created["scope_kind"], created["scope_key"]) == (1, "program", TARGET_PROGRAM)
    finally:
        room.store.close()


@pytest.mark.parametrize(
    "case, argv_tail, expected_ladders, expected_sql, expected_index",
    [
        (
            "set_global_dry",
            ["set", "core", "--scope", "global", "--preferred", "agent-x", "--dry-run"],
            {"global:*:core"},
            "WHERE ladder_id=?",
            "sqlite_autoindex_alloc_ladders_1",
        ),
        (
            "remove_single_dry",
            ["remove", "core", "--scope", "global", "--dry-run"],
            {"global:*:core"},
            "WHERE ladder_id=?",
            "sqlite_autoindex_alloc_ladders_1",
        ),
        (
            "remove_all_dry",
            ["remove", "--all", "--scope", "global", "--dry-run"],
            GLOBAL_IDS,
            "WHERE scope_kind=?",
            "sqlite_autoindex_alloc_ladders_2",
        ),
        (
            "remove_all_real",
            ["remove", "--all", "--scope", "global"],
            GLOBAL_IDS,
            "WHERE scope_kind=?",
            "sqlite_autoindex_alloc_ladders_2",
        ),
    ],
)
def test_room_ladder_arms_select_exact_or_scope_ladders(
    allocator_world, monkeypatch, capsys, case, argv_tail, expected_ladders, expected_sql, expected_index
):
    probe = RoomProbe(monkeypatch)
    rc = oc_room.main(
        ["allocator", "ladders", *argv_tail, "--db", str(allocator_world), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_primary"},
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True, (case, out)
    if case == "set_global_dry":
        assert out["data"]["ladder_id"] == "global:*:core"
        assert out["data"]["planned"]["operation"] == "update"
    elif case == "remove_single_dry":
        assert out["data"]["planned"] == {"ladder_id": "global:*:core", "removed": 1}
    elif case == "remove_all_dry":
        assert out["data"]["planned"]["removed"] == len(GLOBAL_IDS)
        assert set(out["data"]["planned"]["ladder_ids"]) == GLOBAL_IDS
    else:
        assert out["data"]["removed"] == len(GLOBAL_IDS)

    assert set(probe.projected_ids("ladder")) == expected_ladders
    ladder_reads = probe.sql_reads("alloc_ladders")
    assert len(ladder_reads) == 1
    assert expected_sql in ladder_reads[0][0]
    expected_args = (next(iter(expected_ladders)),) if "ladder_id" in expected_sql else ("global",)
    assert ladder_reads[0][1] == expected_args
    rung_reads = probe.sql_reads("alloc_ladder_rungs")
    assert rung_reads and all({row["ladder_id"] for row in rows} <= expected_ladders for _, _, rows in rung_reads)
    assert any(expected_index in plan for plan in probe.plans)
    assert any("sqlite_autoindex_alloc_ladder_rungs_1" in plan for plan in probe.plans)
    assert not any("SCAN alloc_ladders" in plan or "SCAN alloc_ladder_rungs" in plan for plan in probe.plans)

    room = Room.open(allocator_world)
    try:
        if case == "remove_all_real":
            assert room.allocator_ladders(scope_kind="global", resolved=False)["items"] == []
        else:
            assert len(room.allocator_ladders(scope_kind="global", resolved=False)["items"]) == len(GLOBAL_IDS)
    finally:
        room.store.close()


def test_directive_get_selects_id_beyond_old_first_hundred(allocator_world, monkeypatch, capsys):
    probe = RoomProbe(monkeypatch)
    rc = oc_room.main(
        ["allocator", "directive", "get", TARGET_DIRECTIVE, "--db", str(allocator_world), "--json"]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True, out
    assert out["data"]["directive_id"] == TARGET_DIRECTIVE
    assert [(seat["rank_order"], seat["role_or_ladder"], seat["agent"], seat["slot_count"])
            for seat in out["data"]["seats"]] == [
        (0, "worker", "agent-a", 1),
        (1, "auditor", "agent-b", 2),
    ]
    assert probe.projected_ids("directive") == [TARGET_DIRECTIVE]
    directive_reads = probe.sql_reads("alloc_directives")
    seat_reads = probe.sql_reads("alloc_directive_seats")
    assert len(directive_reads) == 1 and "WHERE directive_id=?" in directive_reads[0][0]
    assert directive_reads[0][1] == (TARGET_DIRECTIVE, 20)
    assert TARGET_DIRECTIVE not in directive_reads[0][0]
    assert len(seat_reads) == 1 and "WHERE directive_id = ?" in seat_reads[0][0]
    assert {row["directive_id"] for row in seat_reads[0][2]} == {TARGET_DIRECTIVE}
    assert len(seat_reads[0][2]) == 2
    assert any("sqlite_autoindex_alloc_directives_1" in plan for plan in probe.plans)
    assert any("sqlite_autoindex_alloc_directive_seats_1" in plan for plan in probe.plans)
    assert not any("SCAN alloc_directives" in plan or "SCAN alloc_directive_seats" in plan for plan in probe.plans)

    probe.reset()
    room = Room.open(allocator_world)
    try:
        selected = room.allocator_directives(directive_id=TARGET_DIRECTIVE)
        assert [row["directive_id"] for row in selected["items"]] == [TARGET_DIRECTIVE]
        assert [seat["rank_order"] for seat in selected["items"][0]["seats"]] == [0, 1]
        assert room.allocator_directives(directive_id=TARGET_DIRECTIVE, limit=1)["items"][0]["directive_id"] == (
            TARGET_DIRECTIVE
        )
        assert room.allocator_directives(directive_id=TARGET_DIRECTIVE, program="[ap:D00000]")["items"] == []
        assert room.allocator_directives(directive_id="missing-directive")["items"] == []
        assert room.allocator_directives(directive_id="")["items"] == []
        default = room.allocator_directives()
        assert len(default["items"]) == 20
        assert default["items"][0]["directive_id"] == f"directive-noise-{DIRECTIVE_NOISE - 1:05d}"
        programming = room.allocator_directives(program=TARGET_PROGRAM)
        assert [row["directive_id"] for row in programming["items"]] == [TARGET_DIRECTIVE]
    finally:
        room.store.close()
    missing = oc_room.main(
        ["allocator", "directive", "get", "missing-directive", "--db", str(allocator_world), "--json"]
    )
    missing_out = json.loads(capsys.readouterr().out)
    assert missing == 1 and missing_out["ok"] is False and missing_out["code"] == "not_found"
