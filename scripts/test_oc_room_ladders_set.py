"""Focused oc_room allocator ladders CLI tests: --dry-run plans with zero SQLite write and comma rungs split."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import oc_room
from engine.alloc import schema as alloc_schema
from engine.desk import schema as desk_schema
from engine.prog import cards as prog_cards
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store

MGR_ENV = {"OPENCODE_SESSION_ID": "ses_mgr_1"}
ALLOC_ENV = {"OPENCODE_SESSION_ID": "ses_alloc_1"}


def _make_store(tmp_path: Path) -> Path:
    db_path = tmp_path / "room_ladders.sqlite3"
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        purge_schema.ensure(store)
        desk_schema.ensure(store)
        alloc_schema.ensure(store)
        prog_cards.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions ("
                "id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort, "
                "program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at"
                ") VALUES ("
                "'ses_mgr_1', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL, "
                "NULL, NULL, NULL, NULL, 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0"
                "), ("
                "'ses_alloc_1', 'opencode', 'allocator', 'openai/gpt-6-sol', 1, 'b', NULL, "
                "NULL, NULL, NULL, NULL, 'role:allocator', 1, 1, 0, 'freestanding', 0, 100.0"
                ")"
            )
    return db_path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_ladders_set_dry_run_leaves_sqlite_unchanged_and_prints_plan(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    before = _sha(db_path)
    rc = oc_room.main(
        [
            "allocator", "ladders", "set", "impl", "--scope", "global", "--roles", "implementer",
            "--preferred", " agent-a , agent-b ", "--acceptable", "agent-c",
            "--db", str(db_path), "--dry-run", "--json",
        ],
        env=MGR_ENV,
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["data"]["dry_run"] is True
    assert out["data"]["action"] == "set"
    assert out["data"]["ladder_id"] == "global:*:impl"
    assert out["data"]["planned"]["operation"] == "create"
    assert [(r["tier"], r["ordinal"], r["agent"]) for r in out["data"]["planned"]["rungs"]] == [
        ("preferred", 0, "agent-a"),
        ("preferred", 1, "agent-b"),
        ("acceptable", 0, "agent-c"),
    ]
    assert _sha(db_path) == before
    items = Room.open(db_path).allocator_ladders()
    assert items["ok"] is True and items["items"] == []


def test_ladders_set_comma_rungs_persist_as_separate_entries(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    rc = oc_room.main(
        [
            "allocator", "ladders", "set", "impl", "--scope", "global", "--roles", "implementer",
            "--preferred", "agent-a,agent-b", "--preferred", " agent-c ",
            "--last-resort", "agent-d,agent-e",
            "--db", str(db_path), "--json",
        ],
        env=MGR_ENV,
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    ladder = next(row for row in out["items"] if row["ladder_id"] == "global:*:impl")
    assert {(r["tier"], r["ordinal"], r["agent"]) for r in ladder["rungs"]} == {
        ("preferred", 0, "agent-a"),
        ("preferred", 1, "agent-b"),
        ("preferred", 2, "agent-c"),
        ("last_resort", 0, "agent-d"),
        ("last_resort", 1, "agent-e"),
    }
    # Update the existing ladder through the same split path; no comma-concatenated agent is stored.
    rc2 = oc_room.main(
        [
            "allocator", "ladders", "set", "impl", "--scope", "global",
            "--preferred", "agent-f,agent-g",
            "--db", str(db_path), "--json",
        ],
        env=MGR_ENV,
    )
    assert rc2 == 0
    updated = next(
        row for row in json.loads(capsys.readouterr().out)["items"] if row["ladder_id"] == "global:*:impl"
    )
    assert [r["agent"] for r in updated["rungs"]] == ["agent-f", "agent-g"]
    assert all("," not in r["agent"] for r in updated["rungs"])


def test_ladders_rung_validation_and_remove_dry_run(tmp_path: Path, capsys):
    db_path = _make_store(tmp_path)
    for bad_arg in ("agent-a,,agent-b", "agent-a,agent-b,", "agent-a"):
        extra = ["--preferred", bad_arg] if bad_arg != "agent-a" else ["--preferred", "agent-a", "--preferred", "agent-a"]
        rc = oc_room.main(
            ["allocator", "ladders", "set", "impl", "--scope", "global", *extra,
             "--db", str(db_path), "--json"],
            env=MGR_ENV,
        )
        assert rc == 2
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is False and out["code"] == "invalid_argument"
    assert Room.open(db_path).allocator_ladders()["items"] == []

    assert oc_room.main(
        ["allocator", "ladders", "set", "impl", "--scope", "global",
         "--preferred", "agent-a,agent-b", "--db", str(db_path), "--json"],
        env=MGR_ENV,
    ) == 0
    capsys.readouterr()
    before = _sha(db_path)
    rc_dry = oc_room.main(
        ["allocator", "ladders", "remove", "impl", "--scope", "global", "--dry-run",
         "--db", str(db_path), "--json"]
    )
    assert rc_dry == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["dry_run"] is True and out["data"]["action"] == "remove"
    assert out["data"]["planned"] == {"ladder_id": "global:*:impl", "removed": 1}
    assert _sha(db_path) == before
    rc_missing = oc_room.main(
        ["allocator", "ladders", "remove", "absent", "--scope", "global", "--dry-run",
         "--db", str(db_path), "--json"]
    )
    assert rc_missing == 4
    assert json.loads(capsys.readouterr().out)["code"] == "conflict"
    assert _sha(db_path) == before
    rc_real = oc_room.main(
        ["allocator", "ladders", "remove", "impl", "--scope", "global",
         "--db", str(db_path), "--json"],
        env=MGR_ENV,
    )
    assert rc_real == 0 and json.loads(capsys.readouterr().out)["data"]["removed"] == 1


def test_global_ladder_commissioning_requires_primary_and_refuses_allocator_and_updates_cas(
    tmp_path: Path, capsys
):
    """T8: global:*:side_channel_veto commissioning admits role:primary only, refuses role:allocator, checks CAS, and renders mirror."""
    db_path = _make_store(tmp_path)

    # (a) role:allocator holder is refused no_authority (exit 3) with zero row created.
    rc_alloc = oc_room.main(
        [
            "allocator", "ladders", "set", "side_channel_veto",
            "--scope", "global",
            "--preferred", "neon-xhigh",
            "--acceptable", "opus55-xhigh",
            "--db", str(db_path), "--json",
        ],
        env=ALLOC_ENV,
    )
    assert rc_alloc == 3
    alloc_out = json.loads(capsys.readouterr().out)
    assert alloc_out["ok"] is False and alloc_out["code"] == "no_authority"
    assert Room.open(db_path).allocator_ladders()["items"] == []

    # (b) role:primary holder commits version=1, roles=[], bare rungs, zero last_resort.
    rc_mgr = oc_room.main(
        [
            "allocator", "ladders", "set", "side_channel_veto",
            "--scope", "global",
            "--preferred", "neon-xhigh",
            "--acceptable", "opus55-xhigh",
            "--db", str(db_path), "--json",
        ],
        env=MGR_ENV,
    )
    assert rc_mgr == 0
    mgr_out = json.loads(capsys.readouterr().out)
    assert mgr_out["ok"] is True
    row = next(item for item in mgr_out["items"] if item["ladder_id"] == "global:*:side_channel_veto")
    assert row["version"] == 1
    assert row["enabled"] == 1
    assert row["pinned"] == 0
    assert row["roles"] == []
    assert [(r["tier"], r["ordinal"], r["agent"]) for r in row["rungs"]] == [
        ("acceptable", 0, "opus55-xhigh"),
        ("preferred", 0, "neon-xhigh"),
    ] or sorted((r["tier"], r["ordinal"], r["agent"]) for r in row["rungs"]) == [
        ("acceptable", 0, "opus55-xhigh"),
        ("preferred", 0, "neon-xhigh"),
    ]
    assert not any(r["tier"] == "last_resort" for r in row["rungs"])
    assert all(r["model"] == "" and r["effort"] == "" and r["route_pool"] == "" for r in row["rungs"])

    # (c) Stale --expect-version 99 rung update is refused conflict (exit 4).
    rc_stale = oc_room.main(
        [
            "allocator", "ladders", "set", "side_channel_veto",
            "--scope", "global",
            "--preferred", "neon-xhigh",
            "--acceptable", "opus55-xhigh",
            "--expect-version", "99",
            "--db", str(db_path), "--json",
        ],
        env=MGR_ENV,
    )
    assert rc_stale == 4
    stale_out = json.loads(capsys.readouterr().out)
    assert stale_out["ok"] is False and stale_out["code"] == "conflict"

    # (d) Matching --expect-version 1 rung update succeeds and advances version to 2.
    rc_cas = oc_room.main(
        [
            "allocator", "ladders", "set", "side_channel_veto",
            "--scope", "global",
            "--preferred", "neon-xhigh",
            "--acceptable", "opus55-xhigh",
            "--expect-version", "1",
            "--db", str(db_path), "--json",
        ],
        env=MGR_ENV,
    )
    assert rc_cas == 0
    cas_out = json.loads(capsys.readouterr().out)
    row2 = next(item for item in cas_out["items"] if item["ladder_id"] == "global:*:side_channel_veto")
    assert row2["version"] == 2
    assert not any(r["tier"] == "last_resort" for r in row2["rungs"])

    # (e) export-mirrors --page ladders --dry-run renders side_channel_veto with zero last_resort.
    rc_mirror = oc_room.main(
        [
            "allocator", "export-mirrors", "--page", "ladders",
            "--dry-run", "--db", str(db_path), "--json",
        ],
        env=MGR_ENV,
    )
    assert rc_mirror == 0
    mirror_out = json.loads(capsys.readouterr().out)
    assert mirror_out["ok"] is True
    assert mirror_out["data"]["dry_run"] is True
    ladders_text = mirror_out["data"]["texts"]["ladders"]
    assert "side_channel_veto" in ladders_text
    assert "neon-xhigh" in ladders_text
    assert "opus55-xhigh" in ladders_text
    # Ensure the side_channel_veto section declares no last_resort rung.
    veto_block = ladders_text.split("side_channel_veto", 1)[1]
    assert "last_resort" not in veto_block or "last_resort: []" in veto_block or "last_resort: (none)" in veto_block
