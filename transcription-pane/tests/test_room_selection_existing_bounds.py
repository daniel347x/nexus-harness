"""Existing Room selectors at the App's read owners (A08, A13, A14, A15, A16, A27).

Every proof opens a private file-backed Store, seeds at least 5,000 unrelated stopped
sessions plus thousands of unrelated rows of the actual queried type, calls the real
consumer against a real Room, and instruments only spies that delegate to the real
implementation. No elapsed-time threshold is asserted.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

_PANE_DIR = str(Path(__file__).resolve().parent.parent)
_SCRIPTS_DIR = str(Path(__file__).resolve().parents[2] / "scripts")
for _p in (_PANE_DIR, _SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import boom_bridge
import claude_accounts
import pane_program_cards
import universe

from engine import prog as prog_schema
from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _repo_phone_addresses(monkeypatch, tmp_path):
    """Keep report addresses offline from repo config rather than live pane-remote.json."""
    import phone_links_server

    monkeypatch.setattr(phone_links_server, "LIVE_REMOTE_CONFIG", tmp_path / "no-live-copy.json")


def _open_store(tmp_path: Path) -> Store:
    """One private file-backed Store with every schema these readers touch."""
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    purge_schema.ensure(store)
    prog_schema.ensure(store)
    return store


def _seed_stopped(tx, count: int = 5000, *, prefix: str = "unrelated") -> None:
    """Unrelated stopped session rows that no selected consumer may project."""
    for number in range(count):
        tx.execute(
            "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, "
            "close_on_done, live_state, started_at, last_activity_at) "
            "VALUES (?, 'opencode', 'worker', 'freestanding', 0, 0, 0, 'stopped', 100.0, ?)",
            (f"{prefix}-{number:05}", float(number)),
        )


def _plan_details(store: Store, sql: str, args=()) -> str:
    """The real SQLite plan at one selector question; asserts existing keysets only, never a new index."""
    return " | ".join(row[3] for row in store.read("EXPLAIN QUERY PLAN " + sql, args))


# --------------------------------------------------------------------------- A08


def test_account_switch_running_accounts_reads_each_supported_engine(tmp_path, monkeypatch):
    """A08: Claude and Antigravity are counted from two engine-filtered running reads."""
    with _open_store(tmp_path) as store:
        with store.write("state") as tx:
            _seed_stopped(tx, 5000)
            for number in range(3000):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, "
                    "close_on_done, live_state, started_at, last_activity_at) "
                    "VALUES (?, 'opencode', 'worker', 'freestanding', 0, 0, 0, 'running', 100.0, ?)",
                    (f"other-running-{number:05}", float(number)),
                )
            selected = [
                ("claude", "work"),
                ("claude", None),
                ("claude", "personal"),
                ("antigravity", "work"),
                ("antigravity", "work"),
                ("antigravity", "personal"),
                ("antigravity", "Not A Label"),
            ]
            for number, (engine, login) in enumerate(selected):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, "
                    "close_on_done, live_state, started_at, last_activity_at, login) "
                    "VALUES (?, ?, 'worker', 'freestanding', 0, 0, 0, 'running', 100.0, ?, ?)",
                    (f"selected-{number:02}", engine, float(number), login),
                )
        room = Room.over(store, clock=lambda: NOW)
        projected = []
        original = room._project_session_view

        def project(row, **kwargs):
            projected.append((row["id"], row["engine"]))
            return original(row, **kwargs)

        monkeypatch.setattr(room, "_project_session_view", project)
        result = claude_accounts.AccountSwitch(room=lambda: room)._running_accounts(room)
        plan = _plan_details(
            store, "SELECT * FROM sessions WHERE live_state = 'running' AND engine = ?", ("claude",),
        )
        assert "idx_sessions_open_engine_role" in plan
        assert [sid for sid, _engine in projected] == [f"selected-{n:02}" for n in range(7)]
        assert {engine for _sid, engine in projected} == {"claude", "antigravity"}
        assert result == {
            "accounts": [{"label": "personal", "count": 2}, {"label": "work", "count": 3}],
            "complete": False,
            "unrecorded": 2,
        }


# --------------------------------------------------------------------------- A13


def test_membership_selects_program_and_session_mark_prefixes(tmp_path, monkeypatch):
    """A13: membership reads only the star/showcase program and session namespaces."""
    with _open_store(tmp_path) as store:
        with store.write("state") as tx:
            _seed_stopped(tx, 5000)
        expected = set()
        with store.write("mark") as tx:
            for number in range(2500):
                for kind in ("star", "showcase"):
                    tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, ?, 1)",
                               (f"turn:ses_other@msg_{number}", kind))
                    tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, ?, 1)",
                               (f"view:vw_{number:08x}", kind))
                    tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, ?, 1)",
                               (f"model:vendor{number}/model{number}", kind))
            for number in range(520):  # crosses the 500-row mark page
                subject = f"session:ses_sel{number:04d}"
                expected.add(subject)
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', ?)",
                           (subject, 1000.0 + number))
            for number in range(510):
                subject = f"program:[ap:MG{number:04d}]"
                expected.add(subject)
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', ?)",
                           (subject, 2000.0 + number))
            for number in range(5):
                subject = f"session:ses_show{number:02d}"
                expected.add(subject)
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'showcase', 1)",
                           (subject,))
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, set_at, cleared_at) VALUES (?, 'showcase', 1, 2)",
                ("program:[ap:CLR000]",),
            )
        room = Room.over(store, clock=lambda: NOW)
        observed = []
        original = room._mark_item

        def project(row):
            observed.append(row["subject"])
            return original(row)

        monkeypatch.setattr(room, "_mark_item", project)
        result = universe.membership(room)
        plan = _plan_details(
            store,
            "SELECT * FROM mark_marks WHERE kind=? AND substr(subject, 1, ?)=? AND cleared_at IS NULL "
            "ORDER BY id ASC LIMIT ?",
            ("star", 8, "program:", 501),
        )
        assert "mark_marks_kind_active" in plan
        assert set(result) == expected and len(result) == len(expected)
        assert len(observed) == len(expected)
        assert set(observed) == expected


# --------------------------------------------------------------------------- A14


SEALED_COUNT = 250
UNRELATED_OPEN = 3000


def _seed_sealed_programs(store: Store) -> None:
    with store.write("state") as tx:
        _seed_stopped(tx, 5000)
        for number in range(UNRELATED_OPEN):
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, title, stance) "
                "VALUES (?, 'full', 'open', ?, 'done')",
                (f"[ap:OP{number:04d}]", f"Open {number}"),
            )
        for number in range(SEALED_COUNT):
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, title, stance, sealed_at, sealed_by) "
                "VALUES (?, 'full', 'sealed', ?, 'done', ?, ?)",
                (f"[ap:SL{number:04d}]", f"Sealed {number}",
                 1000.0 + number, f"ses_sealer_{number % 3}"),
            )


@pytest.mark.parametrize("consumer", ["universe.cores", "cards.block"])
def test_sealed_program_readers_select_sealed_lifecycle_before_projection(tmp_path, monkeypatch, consumer):
    """A14a-b: both sealed readers page only sealed program rows."""
    with _open_store(tmp_path) as store:
        _seed_sealed_programs(store)
        room = Room.over(store, clock=lambda: NOW)
        projected = []
        original = room._project_program_row

        def project(row, lead_row, **kwargs):
            projected.append(row["id"])
            return original(row, lead_row, **kwargs)

        monkeypatch.setattr(room, "_project_program_row", project)
        plan = _plan_details(store, "SELECT * FROM programs WHERE id >= '' ORDER BY id ASC LIMIT ?", (201,))
        assert "sqlite_autoindex_programs_1" in plan
        if consumer == "universe.cores":
            result = universe.sealed_cores(room)
            assert result == {f"SL{number:04d}" for number in range(SEALED_COUNT)}
        else:
            result = pane_program_cards.seal_block(room)
            assert result == {
                "sealed": {
                    f"SL{number:04d}": {
                        "sealed_at": 1000.0 + number,
                        "sealed_by": f"ses_sealer_{number % 3}",
                    }
                    for number in range(SEALED_COUNT)
                },
                "reopened": None,
                "queue": None,
                "scan_as_of": None,
            }
        assert len(projected) <= SEALED_COUNT + 2  # one keyset lookahead per page boundary
        assert set(projected) == {f"[ap:SL{number:04d}]" for number in range(SEALED_COUNT)}


# --------------------------------------------------------------------------- A15


STARRED_OPEN = 520
SEALED_STARRED = 12
STALE_STAR = "[ap:GONE01]"


def test_snapshot_reads_starred_and_sealed_programs_not_unstarred_open_rows(tmp_path, monkeypatch):
    """A15: snapshot pages the starred selection plus sealed inventory, never unstarred open programs."""
    with _open_store(tmp_path) as store:
        with store.write("state") as tx:
            _seed_stopped(tx, 5000)
            for number in range(UNRELATED_OPEN):
                tx.execute(
                    "INSERT INTO programs(id, kind, lifecycle, title, stance) "
                    "VALUES (?, 'full', 'open', ?, 'done')",
                    (f"[ap:UO{number:04d}]", f"Unstarred {number}"),
                )
            for number in range(SEALED_COUNT):
                tx.execute(
                    "INSERT INTO programs(id, kind, lifecycle, title, stance, sealed_at, sealed_by) "
                    "VALUES (?, 'full', 'sealed', ?, 'done', ?, ?)",
                    (f"[ap:SL{number:04d}]", f"Sealed {number}",
                     1000.0 + number, f"ses_sealer_{number % 3}"),
                )
            for number in range(STARRED_OPEN):
                tx.execute(
                    "INSERT INTO programs(id, kind, lifecycle, title, stance) "
                    "VALUES (?, 'full', 'open', ?, 'done')",
                    (f"[ap:SO{number:04d}]", f"Starred {number}"),
                )
        stars = []
        with store.write("mark") as tx:
            for number in range(3000):  # unrelated star marks of the queried kind
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 1)",
                           (f"turn:ses_other@msg_{number}",))
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 1)",
                           (f"view:vw_{number:08x}",))
            for number in range(SEALED_STARRED):
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', ?)",
                           (f"program:[ap:SL{number:04d}]", 1500.0 + number))
                stars.append((1500.0 + number, f"SL{number:04d}"))
            tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 1999.0)",
                       (f"program:{STALE_STAR}",))
            for number in range(STARRED_OPEN):
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', ?)",
                           (f"program:[ap:SO{number:04d}]", 2000.0 + number))
                stars.append((2000.0 + number, f"SO{number:04d}"))
        stars.sort(key=lambda item: (item[0], f"program:[ap:{item[1]}]"))
        expected_cores = [core for _set_at, core in stars]
        expected_projected = (
            {f"[ap:SL{number:04d}]" for number in range(SEALED_STARRED)}
            | {f"[ap:SO{number:04d}]" for number in range(STARRED_OPEN)}
            | {f"[ap:SL{number:04d}]" for number in range(SEALED_COUNT)}
        )
        room = Room.over(store, clock=lambda: NOW)
        projected = []
        original = room._project_program_row

        def project(row, lead_row, **kwargs):
            projected.append(row["id"])
            return original(row, lead_row, **kwargs)

        monkeypatch.setattr(room, "_project_program_row", project)
        snap = pane_program_cards.snapshot(room)
        star_plan = _plan_details(
            store,
            "SELECT * FROM programs WHERE id >= '' AND id IN (SELECT substr(subject, 9) FROM mark_marks "
            "INDEXED BY mark_marks_kind_active WHERE kind = ? AND cleared_at IS NULL "
            "AND subject >= 'program:' AND subject < 'program;') ORDER BY id ASC LIMIT ?",
            ("star", 201),
        )
        assert "mark_marks_kind_active" in star_plan and "sqlite_autoindex_programs_1" in star_plan
        assert "sqlite_autoindex_programs_1" in _plan_details(
            store, "SELECT * FROM programs WHERE id >= '' ORDER BY id ASC LIMIT ?", (201,),
        )
        assert set(projected) == expected_projected
        assert len(projected) <= (STARRED_OPEN + SEALED_STARRED + SEALED_COUNT) + 3
        assert all(not row_id.startswith("[ap:UO") for row_id in projected)
        assert set(snap) == {"schemaVersion", "as_of", "cores", "programs", "card_cores", "seals"}
        assert snap["cores"] == expected_cores
        assert list(snap["programs"]) == expected_cores
        assert snap["card_cores"] == []
        assert snap["seals"] == {
            "sealed": {
                f"SL{number:04d}": {
                    "sealed_at": 1000.0 + number,
                    "sealed_by": f"ses_sealer_{number % 3}",
                }
                for number in range(SEALED_COUNT)
            },
            "reopened": None,
            "queue": None,
            "scan_as_of": None,
        }
        for core in expected_cores:
            entry = snap["programs"][core]
            assert entry["core"] == core and entry["root"] == f"[ap:{core}]"
            assert entry["starred"] is True and entry["card"] is None
            assert entry["lifecycle"] == ("sealed" if core.startswith("SL") else "open")
            assert entry["sealed"] is core.startswith("SL")
        assert "GONE01" not in snap["programs"]
        assert "GONE01" not in snap["seals"]["sealed"]


# --------------------------------------------------------------------------- A16


def test_program_card_checks_exact_program_star_subject(tmp_path, monkeypatch):
    """A16: one core's star is read by exact subject, never every program star."""
    with _open_store(tmp_path) as store:
        with store.write("state") as tx:
            _seed_stopped(tx, 5000)
            for pid, title in (("[ap:STAR01]", "Star Target"), ("[ap:OTHR01]", "Other Target")):
                tx.execute(
                    "INSERT INTO programs(id, kind, lifecycle, title, stance) "
                    "VALUES (?, 'full', 'open', ?, 'done')",
                    (pid, title),
                )
        with store.write("mark") as tx:
            for number in range(3000):
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 1)",
                           (f"program:[ap:OT{number:04d}]",))
                tx.execute("INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 1)",
                           (f"turn:ses_other@msg_{number}",))
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, set_at) VALUES ('program:[ap:STAR01]', 'star', 500.0)"
            )
        room = Room.over(store, clock=lambda: NOW)
        observed = []
        original = room._mark_item

        def project(row):
            observed.append(row["subject"])
            return original(row)

        monkeypatch.setattr(room, "_mark_item", project)
        starred = pane_program_cards.program_card(room, "STAR01")
        exact_plan = _plan_details(
            store,
            "SELECT * FROM mark_marks WHERE kind=? AND subject=? AND cleared_at IS NULL ORDER BY id ASC LIMIT ?",
            ("star", "program:[ap:STAR01]", 21),
        )
        assert "mark_marks_kind_active" in exact_plan
        assert starred["starred"] is True
        assert starred["core"] == "STAR01" and starred["title"] == "Star Target"
        assert starred["card"] is None
        assert observed == ["program:[ap:STAR01]"]
        other = pane_program_cards.program_card(room, "OTHR01")
        assert other["starred"] is False and other["core"] == "OTHR01"
        assert observed == ["program:[ap:STAR01]"]


# --------------------------------------------------------------------------- A27


def test_boom_bridge_program_read_drops_unused_run_history(tmp_path, monkeypatch):
    """A27: the program mode reads the latest run, account and body without include_runs."""
    import engine.room as room_module

    program_uuid = "11111111-2222-4333-8444-555555555555"
    handle = "[ap:BOOMAA]"
    with _open_store(tmp_path) as store:
        with store.write("state") as tx:
            _seed_stopped(tx, 5000)
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_boom_programs(program_uuid, program, updated_at) VALUES (?, ?, 100.0)",
                (program_uuid, handle),
            )
            tx.execute(
                "INSERT INTO prog_boom_accounts(program_uuid, program, account_key, is_standing) "
                "VALUES (?, ?, 'standing', 1)",
                (program_uuid, handle),
            )
            for number in range(3000):
                tx.execute(
                    "INSERT INTO prog_boom_runs(run_id, program_uuid, program, account_key, is_standing, "
                    "request_sha256, mode, kind, state, config_model, config_effort, config_policy, "
                    "started_at, updated_at, error_detail, failed_stage, error_code) "
                    "VALUES (?, ?, ?, 'standing', 1, 'sha', 'summary', 'full', 'failed', 'm', 'high', "
                    "'standard', ?, ?, ?, ?, ?)",
                    (
                        f"run-{number:05d}", program_uuid, handle, 1000.0 + number, 1000.0 + number,
                        "build failed" if number == 2999 else "old failure",
                        "gatherer" if number == 2999 else None,
                        "boom_x" if number == 2999 else None,
                    ),
                )
        room = Room.over(store, clock=lambda: 20000.0)
        boom_calls = []
        original_boom = room.boom

        def boom(handle_arg, **kwargs):
            boom_calls.append((handle_arg, dict(kwargs)))
            return original_boom(handle_arg, **kwargs)

        monkeypatch.setattr(room, "boom", boom)
        projected_runs = []
        original_project = room_module._project_boom_run

        def project(row, **kwargs):
            projected_runs.append(row["run_id"])
            return original_project(row, **kwargs)

        monkeypatch.setattr(room_module, "_project_boom_run", project)
        bridge = boom_bridge.BoomBridge(room=room, clock=lambda: 20000.0)
        code, result = bridge.answer({"schemaVersion": 1, "mode": "program", "handle": handle})
        assert code == 200
        assert boom_calls == [(handle, {"body": True})]
        account_plan = _plan_details(
            store, "SELECT * FROM prog_boom_accounts WHERE program_uuid = ? AND is_standing = 1",
            (program_uuid,),
        )
        latest_plan = _plan_details(
            store,
            "SELECT * FROM prog_boom_runs WHERE program_uuid = ? AND is_standing = 1 "
            "ORDER BY started_at DESC, run_id DESC LIMIT 1",
            (program_uuid,),
        )
        assert "prog_boom_accounts_standing" in account_plan
        assert "prog_boom_runs_program_started" in latest_plan
        assert projected_runs == ["run-02999"]
        assert result["schemaVersion"] == 1 and result["mode"] == "program" and result["status"] == "ok"
        assert result["servedAt"] == 20_000_000 and result["cacheHit"] is False
        assert result["entries"] == [{
            "handle": handle,
            "title": handle,
            "detail": {
                "summary": {
                    "status": "unavailable",
                    "error": "build failed",
                    "retryEligibility": {
                        "automaticEligible": True,
                        "retryEligibleAt": None,
                        "failedCooldownActive": False,
                        "explicitRefreshAllowed": True,
                    },
                    "update": {
                        "runId": "run-02999",
                        "state": "failed",
                        "error": "build failed",
                        "failedStage": "gatherer",
                        "errorCode": "boom_x",
                        "writerState": "none",
                        "publicationState": "pending",
                    },
                },
            },
        }]
