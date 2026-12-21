"""Contract tests for Unit 6 checkpoint 6d · C1 (U6-P7): read-only posture, statements Room reads, and queue check deletion.

Covers all 10 locked posture Room-read tests plus oc_allocator_statements._program/read (with LOCK [ap:HC042L] 4(d)
requested_model/_ladder/_rung beside model) and oc_allocator_queue.check deletion. Strictly offline on tmp_path and
in-memory SQLite stores with zero network, Workflowy, or live-store access.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import json
from pathlib import Path
import sqlite3
import stat
import subprocess
from typing import Any

import pytest

import chatgpt_accounts
from claude_headless import accounts as claude_accounts
from claude_headless import census as claude_census
import oc_posture

SCRIPTS_DIR = Path(__file__).resolve().parent
POSTURE_SRC = (SCRIPTS_DIR / "oc_posture.py").read_text(encoding="utf-8")
STATEMENTS_SRC = (SCRIPTS_DIR / "oc_allocator_statements.py").read_text(encoding="utf-8")
QUEUE_SRC = (SCRIPTS_DIR / "oc_allocator_queue.py").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _isolate_live_owners(tmp_path, monkeypatch):
    """Ensure zero posture test ever reads live HOME registries, Neon login token, or live OpenCode HTTP."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(claude_census, "NEON_LOGIN_PATH", tmp_path / "neon-oauth-token.json")

    def _offline_integrations(route: str, timeout: int | None = None):
        raise ConnectionRefusedError("offline in tests")

    monkeypatch.setattr(chatgpt_accounts, "_public_integrations", _offline_integrations)


def _make_usage_db(path: Path, *, rows_calls: list[tuple] = (), rows_sessions: list[tuple] = (),
                   rows_programs: list[tuple] = (), include_calls_table: bool = True) -> Path:
    conn = sqlite3.connect(str(path))
    try:
        if include_calls_table:
            conn.execute(
                """CREATE TABLE calls (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    provider TEXT,
                    billing_account TEXT,
                    api_proxy_usd REAL,
                    glm_credits REAL
                )"""
            )
        conn.execute(
            """CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                program_root TEXT,
                stamp_program TEXT,
                seat_role TEXT,
                stamp_launcher TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE programs (
                id TEXT PRIMARY KEY,
                name TEXT
            )"""
        )
        if include_calls_table and rows_calls:
            conn.executemany(
                "INSERT INTO calls (id, session_id, timestamp, provider, billing_account, api_proxy_usd, glm_credits) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows_calls,
            )
        if rows_sessions:
            conn.executemany(
                "INSERT INTO sessions (id, program_root, stamp_program, seat_role, stamp_launcher) "
                "VALUES (?, ?, ?, ?, ?)",
                rows_sessions,
            )
        if rows_programs:
            conn.executemany("INSERT INTO programs (id, name) VALUES (?, ?)", rows_programs)
        conn.commit()
    finally:
        conn.close()
    return path


class _DummyStore:
    def close(self) -> None:
        pass


class _StubRoom:
    """In-memory Room stub speaking exact 2b Room envelopes and recording every method call."""

    def __init__(
        self,
        *,
        queue_rows: list[dict] | None = None,
        hold_rows: list[dict] | None = None,
        spike_rows: list[dict] | None = None,
        program_rows: list[dict] | None = None,
        sessions_by_id: dict[str, dict] | None = None,
        queue_error: dict | None = None,
        holds_error: dict | None = None,
        spikes_error: dict | None = None,
        programs_error: dict | None = None,
        program_errors: dict[str, dict] | None = None,
        session_errors: dict[str, dict] | None = None,
        login_selection_row: dict | None = None,
        login_selection_error: dict | None = None,
    ) -> None:
        self.store = _DummyStore()
        self.calls: list[str] = []
        self._queue_rows = list(queue_rows or ())
        self._hold_rows = list(hold_rows or ())
        self._spike_rows = list(spike_rows or ())
        self._program_rows = list(program_rows or ())
        self._programs_by_id = {row["id"]: row for row in self._program_rows if "id" in row}
        self._sessions_by_id = dict(sessions_by_id or {})
        self._queue_error = queue_error
        self._holds_error = holds_error
        self._spikes_error = spikes_error
        self._programs_error = programs_error
        self._program_errors = dict(program_errors or {})
        self._session_errors = dict(session_errors or {})
        self._login_selection_row = login_selection_row
        self._login_selection_error = login_selection_error

    def allocator_queue(self, **kwargs: Any) -> dict:
        self.calls.append("allocator_queue")
        if self._queue_error is not None:
            return self._queue_error
        return {"ok": True, "items": list(self._queue_rows), "data": {"items": list(self._queue_rows)}, "error": None}

    def allocator_holds(self, **kwargs: Any) -> dict:
        self.calls.append("allocator_holds")
        if self._holds_error is not None:
            return self._holds_error
        return {"ok": True, "items": list(self._hold_rows), "data": {"items": list(self._hold_rows)}, "error": None}

    def allocator_spikes(self, **kwargs: Any) -> dict:
        self.calls.append("allocator_spikes")
        if self._spikes_error is not None:
            return self._spikes_error
        return {"ok": True, "items": list(self._spike_rows), "data": {"items": list(self._spike_rows)}, "error": None}

    def programs(self, *, include_sealed: bool = False, limit: int = 200, cursor: str | None = None, **kwargs: Any) -> dict:
        self.calls.append("programs")
        if self._programs_error is not None:
            return self._programs_error
        rows = [
            row for row in self._program_rows
            if include_sealed or row.get("lifecycle") != "sealed"
        ]
        return {"ok": True, "items": rows, "has_more": False, "next_cursor": None, "data": {"items": rows}, "error": None}

    def program(self, handle: str, *, live: bool = True, **kwargs: Any) -> dict:
        self.calls.append(f"program:{handle}")
        if handle in self._program_errors:
            return self._program_errors[handle]
        row = self._programs_by_id.get(handle)
        if row is None:
            return {"ok": False, "code": "not_found", "error": {"code": "not_found", "message": f"program not found: {handle}"}}
        return {"ok": True, "data": dict(row), "error": None}

    def session(self, sid: str, *, live: bool = True, **kwargs: Any) -> dict:
        self.calls.append(f"session:{sid}")
        if sid in self._session_errors:
            return self._session_errors[sid]
        row = self._sessions_by_id.get(sid)
        if row is None:
            return {"ok": False, "code": "not_found", "error": {"code": "not_found", "message": f"session not found: {sid}"}}
        return {"ok": True, "data": dict(row), "error": None}

    def login_selection(self, **kwargs: Any) -> dict:
        self.calls.append("login_selection")
        if self._login_selection_error is not None:
            return self._login_selection_error
        return {
            "ok": True,
            "data": dict(self._login_selection_row) if self._login_selection_row is not None else None,
            "error": None,
        }


def test_pause_unreadable_is_unknown(tmp_path):
    """Unreadable or absent paused_until reads 'unknown', never unpaused (False)."""
    now = 1_797_300_000.0
    assert oc_posture._pause_state(None, now) == "unknown"
    assert oc_posture._pause_state({}, now) == "unknown"
    assert oc_posture._pause_state({"paused_until": True}, now) == "unknown"
    assert oc_posture._pause_state({"paused_until": False}, now) == "unknown"
    assert oc_posture._pause_state({"paused_until": ""}, now) == "unknown"
    assert oc_posture._pause_state({"paused_until": "not-a-timestamp"}, now) == "unknown"
    assert oc_posture._pause_state({"paused_until": float("nan")}, now) == "unknown"
    assert oc_posture._pause_state({"paused_until": float("inf")}, now) == "unknown"
    assert oc_posture._pause_state({"paused_until": []}, now) == "unknown"

    assert oc_posture._pause_state({"paused_until": None}, now) is False
    assert oc_posture._pause_state({"paused_until": now - 10.0}, now) is False
    assert oc_posture._pause_state({"paused_until": "2020-01-01T00:00:00Z"}, now) is False
    assert oc_posture._pause_state({"paused_until": now + 600.0}, now) is True
    assert oc_posture._pause_state({"paused_until": "2099-01-01T00:00:00Z"}, now) is True
    assert oc_posture._pause_state({"paused_until": "forever"}, now) is True

    db = _make_usage_db(tmp_path / "usage.sqlite")
    room = _StubRoom(
        queue_rows=[
            {"queue_key": "[ap:P1]", "program": "[ap:P1]", "words": "BadPause", "class": "important", "care": "strict"},
            {"queue_key": "[ap:P2]", "program": "[ap:P2]", "words": "AbsentRoom", "class": "important", "care": "strict"},
            {"queue_key": "[ap:P3]", "program": "[ap:P3]", "words": "Forever", "class": "important", "care": "strict"},
            {"queue_key": "[ap:P4]", "program": "[ap:P4]", "words": "Clear", "class": "important", "care": "strict"},
        ],
        program_rows=[
            {"id": "[ap:P1]", "lifecycle": "open", "paused_until": "corrupt-ts", "shows": "idle", "kind": "full", "title": "BadPause"},
            {"id": "[ap:P3]", "lifecycle": "open", "paused_until": "forever", "shows": "paused", "kind": "full", "title": "Forever"},
            {"id": "[ap:P4]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "full", "title": "Clear"},
        ],
    )
    with oc_posture.open_usage_db_ro(db) as conn:
        report = oc_posture.build_posture(conn, now=now, room=room, provider_readings=[])
    by_id = {p["program"]: p for p in report["programs"]}
    assert by_id["[ap:P1]"]["paused"] == "unknown"
    assert by_id["[ap:P2]"]["paused"] == "unknown"
    assert by_id["[ap:P3]"]["paused"] is True
    assert by_id["[ap:P4]"]["paused"] is False


def test_role_from_session_or_not_recorded(tmp_path):
    """Spend roles come strictly from Room.session(sid, live=False).role, else 'not recorded'; Room errors raise."""
    now = 1_797_300_000.0
    db = _make_usage_db(
        tmp_path / "usage.sqlite",
        rows_calls=[
            ("c1", "ses_impl", now - 60, "anthropic", "work", 1.25, None),
            ("c2", "ses_missing", now - 50, "anthropic", "work", 0.75, None),
            ("c3", "ses_null_role", now - 40, "anthropic", "work", 0.50, None),
            ("c4", "ses_mgr", now - 30, "openai", "acct1", 2.00, None),
            ("c5", "ses_lane", now - 20, "openai", "acct1", 0.40, None),
        ],
        rows_sessions=[
            ("ses_impl", "[ap:AAA111]", "[ap:AAA111]", "legacy_wrong_role", None),
            ("ses_missing", "[ap:AAA111]", "[ap:AAA111]", "legacy_wrong_role", None),
            ("ses_null_role", None, "[ap:AAA111]", "legacy_wrong_role", None),
            ("ses_mgr", "manager:primary", None, "manager", None),
            ("ses_lane", "lane:inbox", None, "inbox", None),
        ],
        rows_programs=[("[ap:AAA111]", "Alpha")],
    )
    room = _StubRoom(
        program_rows=[{"id": "[ap:AAA111]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "full", "title": "Alpha"}],
        sessions_by_id={
            "ses_impl": {"id": "ses_impl", "role": "implementer"},
            "ses_null_role": {"id": "ses_null_role", "role": None},
        },
    )
    with oc_posture.open_usage_db_ro(db) as conn:
        report = oc_posture.build_posture(conn, now=now, room=room, provider_readings=[])

    prog = next(p for p in report["programs"] if p["program"] == "[ap:AAA111]")
    roles = prog["spend"]["families"]["claude"]["roles"]
    assert set(roles.keys()) == {"implementer", "not recorded"}
    assert "legacy_wrong_role" not in roles
    assert roles["implementer"]["usd"] == pytest.approx(1.25)
    assert roles["implementer"]["calls"] == 1
    assert roles["not recorded"]["usd"] == pytest.approx(1.25)
    assert roles["not recorded"]["calls"] == 2
    assert roles["not recorded"]["sessions"] == 2
    assert report["outside_programs"]["chatgpt"]["Managers"]["usd"] == pytest.approx(2.00)
    assert report["outside_programs"]["chatgpt"]["inbox"]["usd"] == pytest.approx(0.40)

    # Non-not_found Room.session errors must raise loudly instead of turning into 'not recorded'.
    bad_room = _StubRoom(
        program_rows=[{"id": "[ap:AAA111]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "full", "title": "Alpha"}],
        session_errors={"ses_impl": {"ok": False, "error": {"code": "unknown_coverage", "message": "store unreadable"}}},
    )
    with oc_posture.open_usage_db_ro(db) as conn:
        with pytest.raises(RuntimeError, match="store unreadable"):
            oc_posture.build_posture(conn, now=now, room=bad_room, provider_readings=[])


def test_read_path_writes_nothing(tmp_path):
    """oc_posture has zero Store/Allocator write calls and never mutates spikes or usage.sqlite."""
    tree = ast.parse(POSTURE_SRC)
    called_attrs = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    called_names = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    for forbidden in ("mark_spike_started", "_mark_spikes_started", "Allocator"):
        assert forbidden not in called_attrs
        assert forbidden not in called_names
    assert "Store.open" not in POSTURE_SRC
    for sql_verb in ("INSERT ", "UPDATE ", "DELETE ", "CREATE TABLE"):
        assert sql_verb not in POSTURE_SRC

    now = 1_797_300_000.0
    db = _make_usage_db(
        tmp_path / "usage.sqlite",
        rows_calls=[("c1", "ses_1", now - 60, "anthropic", "work", 5.0, None)],
        rows_sessions=[("ses_1", "[ap:SPK1]", "[ap:SPK1]", "worker", None)],
    )
    db.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        room = _StubRoom(
            queue_rows=[{"queue_key": "[ap:SPK1]", "program": "[ap:SPK1]", "words": "Spike", "class": "critical", "care": "strict"}],
            spike_rows=[{
                "spike_id": "spk-1", "state": "pending", "starts_at": now - 100,
                "release_by": now + 3600, "pace": 0.5, "programs": ["[ap:SPK1]"], "families": ["claude"], "note": "planned",
            }],
            program_rows=[{"id": "[ap:SPK1]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "full", "title": "Spike"}],
            sessions_by_id={"ses_1": {"id": "ses_1", "role": "implementer"}},
        )
        with oc_posture.open_usage_db_ro(db) as conn:
            report = oc_posture.build_posture(conn, now=now, room=room, provider_readings=[])
        # Pending spike stays strictly its stored 'pending' state — zero spend-triggered mutation.
        assert report["spikes"] == [{
            "spike_id": "spk-1",
            "state": "pending",
            "starts_at": now - 100,
            "from": oc_posture.iso(now - 100),
            "release_by": now + 3600,
            "pace": 0.5,
            "programs": ["[ap:SPK1]"],
            "families": ["claude"],
            "note": "planned",
        }]
        assert all(
            c in ("allocator_queue", "allocator_holds", "allocator_spikes", "programs", "login_selection")
            or c.startswith(("program:", "session:"))
            for c in room.calls
        )
    finally:
        db.chmod(stat.S_IRUSR | stat.S_IWUSR)


def test_absent_queue_row_not_recorded(tmp_path):
    """Unlisted programs carry queue_status='not recorded' with None class/care/unlined; listed rows default nothing."""
    now = 1_797_300_000.0
    db = _make_usage_db(
        tmp_path / "usage.sqlite",
        rows_calls=[("c1", "ses_u", now - 30, "anthropic", "work", 1.0, None)],
        rows_sessions=[("ses_u", "[ap:UNLIST1]", "[ap:UNLIST1]", None, None)],
    )
    room = _StubRoom(
        queue_rows=[{
            "queue_key": "[ap:LISTED1]", "program": "[ap:LISTED1]", "words": "ListedNulls",
            "class": None, "care": None, "unlined": None,
        }],
        hold_rows=[{
            "program": "[ap:LISTED1]", "state": "active", "reason_text": "paused by Dan",
            "release_kind": None, "release_at": None, "owner_seat": "role:primary", "created_by": "cc-1", "blockers": [],
        }],
        program_rows=[
            {"id": "[ap:LISTED1]", "lifecycle": "open", "paused_until": None, "shows": "idle", "kind": "full", "title": "ListedNulls"},
            {"id": "[ap:UNLIST1]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "quick", "title": "Unlisted"},
        ],
        sessions_by_id={"ses_u": {"id": "ses_u", "role": "worker"}},
    )
    queue, _, _ = oc_posture.read_queue_from_room(room=room)
    assert queue["entries"][0]["class"] is None
    assert queue["entries"][0]["care"] is None
    assert queue["entries"][0]["unlined"] is None
    assert queue["entries"][0]["release_kind"] is None
    assert queue["entries"][0]["release"] is None

    with oc_posture.open_usage_db_ro(db) as conn:
        report = oc_posture.build_posture(conn, now=now, room=room, provider_readings=[])
    by_id = {p["program"]: p for p in report["programs"]}
    unlisted = by_id["[ap:UNLIST1]"]
    assert unlisted["listed"] is False
    assert unlisted["queue_status"] == "not recorded"
    assert unlisted["class"] is None
    assert unlisted["care"] is None
    assert unlisted["unlined"] is None
    assert unlisted["held"] is False
    assert "governed at defaults" not in json.dumps(report)


def test_posture_decides_nothing_and_has_no_band(tmp_path, monkeypatch):
    """Posture emits zero bands/proposals/runaways, only stored contradictions in drift, and names failed provider reads."""
    now = 1_797_300_000.0
    db = _make_usage_db(tmp_path / "usage.sqlite")
    room = _StubRoom(
        queue_rows=[
            {"queue_key": "[ap:SEALED1]", "program": "[ap:SEALED1]", "words": "Old", "class": "important", "care": "strict"},
            {"queue_key": "[ap:NOREASON]", "program": "[ap:NOREASON]", "words": "Held", "class": "critical", "care": "strict"},
        ],
        hold_rows=[{
            "program": "[ap:NOREASON]", "state": "active", "reason_text": "",
            "release_kind": "manual", "owner_seat": "role:primary", "created_by": "cc-1", "blockers": [],
        }],
        spike_rows=[{
            "spike_id": "spk-exp", "state": "expired", "starts_at": now - 7200,
            "release_by": now - 3600, "pace": 0.4, "programs": ["[ap:NOREASON]"], "families": ["claude"], "note": "old",
        }],
        program_rows=[
            {"id": "[ap:SEALED1]", "lifecycle": "sealed", "paused_until": None, "shows": "sealed", "kind": "full", "title": "Old"},
            {"id": "[ap:NOREASON]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "full", "title": "Held"},
            {"id": "[ap:QUIET_UNLISTED]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "full", "title": "Quiet"},
        ],
    )
    import oc_usage_api

    def fake_read_provider(name, **kwargs):
        assert "wake" not in kwargs and "force" not in kwargs
        if name == "kimi":
            return {"ok": True, "provider": "kimi", "windows": [{"id": "5h", "percent_used": 12.0}], "balances": []}
        raise RuntimeError("socket refused")

    monkeypatch.setattr(oc_usage_api, "read_provider", fake_read_provider)
    meters = oc_posture.read_provider_meters(
        providers=["claude", "kimi", "go"],
        now=now,
        room=room,
        claude_registry_path=tmp_path / "missing-claude-accounts.json",
    )
    by_prov = {m["provider"]: m for m in meters}
    assert by_prov["claude"]["status"] == "not_known"
    assert "pending F1" not in by_prov["claude"]["error"]
    assert "FileNotFoundError" in by_prov["claude"]["error"]
    assert by_prov["kimi"]["status"] == "ok"
    assert by_prov["go"]["status"] == "not_known"
    assert "socket refused" in by_prov["go"]["error"]

    with oc_posture.open_usage_db_ro(db) as conn:
        report = oc_posture.build_posture(conn, now=now, room=room, provider_readings=meters)

    for forbidden_key in (
        "band", "decided_by", "aim", "buffer_points_a_day", "next_wake_minutes", "ratio", "line", "lowered_line",
        "proposals", "logins", "runaways", "hold_released", "release_status", "released_holds", "families",
    ):
        assert forbidden_key not in report

    # Drift contains ONLY the three stored contradictions (sealed listed row, empty hold reason, expired spike).
    assert len(report["drift"]) == 3
    assert any("sealed" in d for d in report["drift"])
    assert any("no reason" in d for d in report["drift"])
    assert any("spk-exp" in d and "expired" in d for d in report["drift"])
    assert not any("24 h" in d or "held but running" in d or "not on the status page" in d for d in report["drift"])


def test_no_selected_login_fallback(tmp_path, monkeypatch):
    """selected_logins is deleted; decoy claude-account.json and usage.sqlite rows never populate selected logins."""
    assert not hasattr(oc_posture, "selected_logins")
    assert "claude-account.json" not in POSTURE_SRC

    xdg = tmp_path / "xdg"
    (xdg / "opencode-companion").mkdir(parents=True)
    (xdg / "opencode-companion" / "claude-account.json").write_text(
        json.dumps({"label": "work", "selected_at": 1_797_200_000.0}),
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))

    now = 1_797_300_000.0
    db = _make_usage_db(
        tmp_path / "usage.sqlite",
        rows_calls=[
            ("c1", "s1", now - 60, "anthropic", "work", 1.0, None),
            ("c2", "s2", now - 50, "openai", "gpt-acct", 2.0, None),
        ],
        rows_sessions=[("s1", None, None, None, None), ("s2", None, None, None, None)],
    )
    room = _StubRoom()
    with oc_posture.open_usage_db_ro(db) as conn:
        report = oc_posture.build_posture(conn, now=now, room=room, provider_readings=[])
    assert report["selected"]["claude"] == "not known (unrecorded)"
    assert report["selected"]["chatgpt"].startswith("not known (")
    assert "work" not in report["selected"]["claude"]
    assert "gpt-acct" not in report["selected"]["chatgpt"]


def test_no_propose_logins_runaways_or_read_view():
    """All heuristic, proposal, band, runaway, read_view, and deleted-module imports are gone from oc_posture."""
    deleted_symbols = (
        "propose_logins", "_room_lost", "_crossing_hours", "read_view", "read_logins", "read_seals",
        "_band", "family_table", "neon_logins", "login_line", "spike_state", "spike_factor", "role_group",
        "_reader_configured", "_mark_spikes_started", "hold_release", "last_calls", "first_spend_after",
        "primary_family_points", "api_point_rates", "period_hours", "meter_point_scale",
        "AIM", "BUFFER_POINTS_A_DAY", "NEXT_WAKE_MINUTES", "LANDED_AFTER", "STALE_AFTER",
        "QUIET_DRIFT", "SPIKE_EARLY", "COLD_BELOW", "HOT_OVER", "WALL_MARGIN", "REFILL_WITHIN_H",
        "BANDS", "GROUPS", "STATE_DIR",
    )
    for name in deleted_symbols:
        assert not hasattr(oc_posture, name), f"deleted symbol still present on oc_posture: {name}"

    tree = ast.parse(POSTURE_SRC)
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)
    for forbidden_mod in (
        "engine.meta", "engine.meta.rules", "usage_db_quota", "oc_subscriptions",
        "oc_seal_ledger", "program_cards", "oc_view_now", "oc_backend", "usage_db_sources",
    ):
        assert forbidden_mod not in imported_modules, f"forbidden import in oc_posture.py: {forbidden_mod}"
    assert "pending F1 design" not in POSTURE_SRC


def test_room_error_refuses_not_swallowed(tmp_path, monkeypatch, capsys):
    """Room errors raise RuntimeError from readers and cause oc_posture.main to exit 2 (never swallow)."""
    err = {"ok": False, "error": {"code": "unknown_coverage", "message": "engine store locked"}}

    for kw in ({"queue_error": err}, {"holds_error": err}, {"spikes_error": err}):
        with pytest.raises(RuntimeError, match="engine store locked"):
            oc_posture.read_queue_from_room(room=_StubRoom(**kw))

    with pytest.raises(RuntimeError, match="engine store locked"):
        oc_posture.read_programs_from_room(room=_StubRoom(programs_error=err))

    db = _make_usage_db(tmp_path / "usage.sqlite")

    def boom_open():
        raise RuntimeError("store file missing")

    monkeypatch.setattr(oc_posture, "_open_room", boom_open)
    with pytest.raises(RuntimeError, match="store file missing"):
        oc_posture.read_queue_from_room()
    rc_open = oc_posture.main(["--json", "--db", str(db)])
    assert rc_open == 2
    payload_open = json.loads(capsys.readouterr().out)
    assert payload_open["ok"] is False
    assert payload_open["error"]["code"] == "unknown_coverage"
    assert "store file missing" in payload_open["error"]["message"]

    monkeypatch.setattr(oc_posture, "_open_room", lambda: _StubRoom(queue_error=err))

    rc_json = oc_posture.main(["--json", "--db", str(db)])
    assert rc_json == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "unknown_coverage"
    assert "engine store locked" in payload["error"]["message"]

    rc_txt = oc_posture.main(["--db", str(db)])
    assert rc_txt == 2
    assert "engine store locked" in capsys.readouterr().err

    monkeypatch.setattr(oc_posture, "_open_room", lambda: _StubRoom(programs_error=err))
    rc_prog = oc_posture.main(["--json", "--db", str(db)])
    assert rc_prog == 2
    payload_prog = json.loads(capsys.readouterr().out)
    assert payload_prog["ok"] is False
    assert payload_prog["error"]["code"] == "unknown_coverage"
    assert "engine store locked" in payload_prog["error"]["message"]


def test_usage_db_opened_read_only_never_writable(tmp_path, monkeypatch, capsys):
    """usage.sqlite is always opened ?mode=ro with uri=True and never reopened writable on OperationalError."""
    bad_db = _make_usage_db(tmp_path / "bad-usage.sqlite", include_calls_table=False)
    bad_db.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

    real_connect = sqlite3.connect
    connect_calls: list[tuple[str, dict]] = []

    def spy_connect(dsn, *args, **kwargs):
        connect_calls.append((str(dsn), dict(kwargs)))
        return real_connect(dsn, *args, **kwargs)

    monkeypatch.setattr(oc_posture.sqlite3, "connect", spy_connect)
    try:
        with oc_posture.open_usage_db_ro(bad_db) as conn:
            with pytest.raises(sqlite3.OperationalError):
                oc_posture.read_spend(conn, 0.0, 100.0)
        assert len(connect_calls) == 1
        dsn, kwargs = connect_calls[0]
        assert "?mode=ro" in dsn
        assert kwargs.get("uri") is True

        monkeypatch.setattr(oc_posture, "_open_room", lambda: _StubRoom())
        monkeypatch.setattr(oc_posture, "read_provider_meters", lambda **kwargs: [])
        connect_calls.clear()
        rc = oc_posture.main(["--json", "--db", str(bad_db)])
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "unknown_coverage"
        assert len(connect_calls) == 1
        assert "?mode=ro" in connect_calls[0][0]
        assert connect_calls[0][1].get("uri") is True
    finally:
        bad_db.chmod(stat.S_IRUSR | stat.S_IWUSR)


def test_posture_judges_no_hold_release_or_met(tmp_path):
    """Posture exposes stored hold rows (owner_seat, created_by, blockers + lifecycle) without judging release."""
    now = 1_797_300_000.0
    db = _make_usage_db(tmp_path / "usage.sqlite")
    room = _StubRoom(
        queue_rows=[
            {"queue_key": "[ap:H1]", "program": "[ap:H1]", "words": "SealedBlockers", "class": "important", "care": "strict"},
            {"queue_key": "[ap:H2]", "program": "[ap:H2]", "words": "PastAt", "class": "important", "care": "strict"},
        ],
        hold_rows=[
            {
                "program": "[ap:H1]", "state": "active", "reason_text": "waiting on blockers",
                "release_kind": "sealed", "release_at": None, "held_at": now - 7200,
                "owner_seat": "role:primary", "created_by": "cc-mgr-1",
                "blockers": ["[ap:BLK1]", "[ap:BLK2]"],
            },
            {
                "program": "[ap:H2]", "state": "active", "reason_text": "timed hold",
                "release_kind": "at", "release_at": now - 600, "held_at": now - 7200,
                "owner_seat": "role:allocator", "created_by": "cc-alloc-1",
                "blockers": [],
            },
        ],
        program_rows=[
            {"id": "[ap:H1]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "full", "title": "SealedBlockers"},
            {"id": "[ap:H2]", "lifecycle": "open", "paused_until": None, "shows": "running", "kind": "full", "title": "PastAt"},
            {"id": "[ap:BLK1]", "lifecycle": "sealed", "paused_until": None, "shows": "sealed", "kind": "full", "title": "BlockerOne"},
        ],
    )
    with oc_posture.open_usage_db_ro(db) as conn:
        report = oc_posture.build_posture(conn, now=now, room=room, provider_readings=[])

    by_id = {p["program"]: p for p in report["programs"]}
    h1 = by_id["[ap:H1]"]["hold"]
    assert h1 == {
        "state": "active",
        "release_kind": "sealed",
        "release_at": None,
        "owner_seat": "role:primary",
        "created_by": "cc-mgr-1",
        "reason": "waiting on blockers",
        "held_at": now - 7200,
        "blockers": [
            {"program": "[ap:BLK1]", "lifecycle": "sealed"},
            {"program": "[ap:BLK2]", "lifecycle": "not_found"},
        ],
    }
    h2 = by_id["[ap:H2]"]["hold"]
    assert h2["release_kind"] == "at"
    assert h2["owner_seat"] == "role:allocator"
    assert h2["created_by"] == "cc-alloc-1"

    dumped = json.dumps(report)
    for forbidden in ("hold_released", "release_status", "released_holds", "RELEASE MET", "Released hold:", "held but running", "owner_kind"):
        assert forbidden not in dumped


def test_statements_program_reads_room_seat_and_session_with_requested_model():
    """oc_allocator_statements._program and read use Room only and show requested_model/_ladder/_rung beside model (LOCK 4(d))."""
    for forbidden in (
        "_tenure_row", "_room_tenures", "all_tenures", "room.policy", "allocator_loop_state",
        "openrouter_dollars_a_day", "cash_routes", "observe_running", "import oc_registry",
        "program_interface", "extract_yaml_block", "def _required",
    ):
        assert forbidden not in STATEMENTS_SRC

    import oc_allocator_statements as stmts
    from engine.alloc.store import Allocator
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store

    store = Store.memory()
    try:
        state_schema.ensure(store)
        from engine.purge import ensure as ensure_purge
        ensure_purge(store)
        alloc = Allocator(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, paused_until) VALUES (?, ?, ?, ?, ?)",
                ("[ap:PROG01]", "full", "Program One", "open", None),
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, paused_until) VALUES (?, ?, ?, ?, ?)",
                ("[ap:PROG02]", "full", "Program Two", "open", "forever"),
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, paused_until) VALUES (?, ?, ?, ?, ?)",
                ("[ap:PROG03]", "quick", "Program Three", "open", None),
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, model, requested_model, requested_ladder, requested_rung,
                    seat, holds_seat, covered_seq, close_on_done
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "cc-cond-1", "claude", "[ap:PROG01]", "conductor",
                    "anthropic/claude-opus-4-6", "anthropic/claude-opus-4-6", "conductor", "preferred:0",
                    "program:[ap:PROG01]", 1, 0, 0,
                ),
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, model, requested_model, requested_ladder, requested_rung,
                    seat, holds_seat, covered_seq, close_on_done
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "cc-cond-2", "opencode", "[ap:PROG02]", "conductor",
                    None, "openai/gpt-5", "conductor", "acceptable:1",
                    "program:[ap:PROG02]", 1, 0, 0,
                ),
            )
            tx.execute(
                "INSERT INTO sessions "
                "(id, engine, program, role, seat, holds_seat, covered_seq, close_requested_at, close_on_done) "
                "VALUES ('ses_primary', 'opencode', NULL, 'manager', 'role:primary', 1, 0, NULL, 0)"
            )

        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "critical", "care": "strict"},
            caller="ses_primary",
            env={},
        )
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG02]", "program": "[ap:PROG02]", "class": "important", "care": "flexible"},
            caller="ses_primary",
            env={},
        )
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG03]", "program": "[ap:PROG03]", "class": "background", "care": "open"},
            caller="ses_primary",
            env={},
        )

        room = Room.over(store)
        p1 = stmts._program("[ap:PROG01]", room=room)
        assert p1["conductor_session"] == "cc-cond-1"
        assert p1["conductor_model"] == "anthropic/claude-opus-4-6"
        assert p1["conductor_request"] == {
            "requested_model": "anthropic/claude-opus-4-6",
            "requested_ladder": "conductor",
            "requested_rung": "preferred:0",
        }
        assert p1["conductor_request_basis"] == "our act's request"

        # Missing engine-reported model stays 'not known' while requested_* displays beside it (never substituted).
        p2 = stmts._program("[ap:PROG02]", room=room)
        assert p2["conductor_session"] == "cc-cond-2"
        assert p2["conductor_model"] == "not known"
        assert p2["conductor_request"] == {
            "requested_model": "openai/gpt-5",
            "requested_ladder": "conductor",
            "requested_rung": "acceptable:1",
        }

        p3 = stmts._program("[ap:PROG03]", room=room)
        assert p3["seat_status"] == "no_holder"
        assert p3["conductor_session"] is None
        assert p3["conductor_model"] == "not known"
        assert p3["conductor_request"] is None

        # Full statements read touches zero Workflowy and produces 2-arg ladder block.
        payload = asyncio.run(stmts.read(room=room, now=1_797_300_000.0))
        assert payload["schema"] == "allocator-statements/1"
        assert set(payload["programs"].keys()) == {"[ap:PROG01]", "[ap:PROG02]", "[ap:PROG03]"}
        assert "rules" not in payload["ladders"]["block"]
        assert "pools" not in payload["ladders"]["block"]
    finally:
        store.close()


def test_allocator_queue_check_and_steer_scraping_deleted(monkeypatch, capsys):
    """oc_allocator_queue.check and cited_session are deleted; _show exits 2 on raised Room error."""
    tree = ast.parse(QUEUE_SRC)
    func_names = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert "check" not in func_names
    assert "cited_session" not in func_names
    assert 'add_parser("check")' not in QUEUE_SRC
    assert "oc-allocator-queue@check" not in QUEUE_SRC
    assert "Dan rules:" not in QUEUE_SRC

    import oc_allocator_queue as qmod

    assert not hasattr(qmod, "check")
    assert not hasattr(qmod, "cited_session")
    with pytest.raises(SystemExit):
        qmod.parser().parse_args(["check"])

    def raise_room_error(*, room=None):
        raise RuntimeError("allocator queue unreadable: store closed")

    monkeypatch.setattr(oc_posture, "read_queue_from_room", raise_room_error)
    rc = qmod._show(argparse.Namespace(program=None, json=False, verbose=False))
    assert rc == 2
    assert "store closed" in capsys.readouterr().err


def test_render_missing_hold_state_and_non_bool_paused_not_guessed():
    """render() never defaults missing hold state to 'active' or non-boolean paused to 'unpaused'."""
    report = {
        "schema": "oc-posture/1",
        "at": "2026-12-15T00:00:00Z",
        "replay": False,
        "providers": [],
        "selected": {"claude": "not known", "chatgpt": "not known"},
        "spikes": [],
        "programs": [
            {
                "program": "[ap:H_NONE]",
                "rank": 1,
                "words": "HoldNoneState",
                "listed": True,
                "class": "important",
                "care": "strict",
                "unlined": False,
                "lifecycle": "open",
                "shows": "idle",
                "paused": None,
                "held": True,
                "hold": {
                    "state": None,
                    "reason": "waiting",
                    "release_kind": "manual",
                    "owner_seat": "role:primary",
                    "created_by": "cc-1",
                    "blockers": [],
                },
                "spend": None,
            },
            {
                "program": "[ap:H_MISS]",
                "rank": 2,
                "words": "HoldMissingState",
                "listed": True,
                "class": "important",
                "care": "strict",
                "unlined": False,
                "lifecycle": "open",
                "shows": "idle",
                "paused": "corrupt",
                "held": True,
                "hold": {
                    "reason": "still waiting",
                    "release_kind": "manual",
                    "owner_seat": "role:primary",
                    "created_by": "cc-1",
                    "blockers": [],
                },
                "spend": None,
            },
            {
                "program": "[ap:P_TRUE]",
                "rank": 3,
                "words": "PausedTrue",
                "listed": True,
                "class": "important",
                "care": "strict",
                "unlined": False,
                "lifecycle": "open",
                "shows": "paused",
                "paused": True,
                "held": False,
                "hold": None,
                "spend": None,
            },
            {
                "program": "[ap:P_FALSE]",
                "rank": 4,
                "words": "PausedFalse",
                "listed": True,
                "class": "important",
                "care": "strict",
                "unlined": False,
                "lifecycle": "open",
                "shows": "running",
                "paused": False,
                "held": False,
                "hold": None,
                "spend": None,
            },
        ],
        "holds": [],
        "outside_programs": {},
        "usd_by_family_h6": {},
        "drift": [],
        "queue": {"source": "engine.sqlite3", "entries": 4},
        "warnings": [],
    }
    text = oc_posture.render(report, show_all=True)
    lines = text.splitlines()
    h_none = next(line for line in lines if "[ap:H_NONE]" in line)
    h_miss = next(line for line in lines if "[ap:H_MISS]" in line)
    p_true = next(line for line in lines if "[ap:P_TRUE]" in line)
    p_false = next(line for line in lines if "[ap:P_FALSE]" in line)

    assert "held (not recorded): waiting" in h_none
    assert "held (active)" not in h_none
    assert "pause unknown" in h_none
    assert "unpaused" not in h_none

    assert "held (not recorded): still waiting" in h_miss
    assert "held (active)" not in h_miss
    assert "pause unknown" in h_miss
    assert "unpaused" not in h_miss

    assert " · paused · " in p_true
    assert "unpaused" not in p_true
    assert "pause unknown" not in p_true

    assert " · unpaused · " in p_false
    assert " · paused · " not in p_false
    assert "pause unknown" not in p_false


def test_wo12_live_claude_readings_selected_logins_and_replay(tmp_path, monkeypatch):
    """WO-12: posture reads real F1 Claude accounts, Room.login_selection(), and live ChatGPT active; replay stays not known with zero live calls."""
    import oc_usage_api
    from engine.alloc import schema as alloc_schema
    from engine.login import schema as login_schema
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store

    now = 1_797_300_000.0
    db = _make_usage_db(tmp_path / "usage.sqlite")

    # Set up real enrolled Claude account folder + credentials + registry on tmp_path.
    claude_dir = tmp_path / "claude-home"
    claude_dir.mkdir()
    (claude_dir / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "tok_test_home"}}),
        encoding="utf-8",
    )
    home_email = "home@example.com"
    home_ident = claude_accounts.email_identity(home_email)
    claude_reg = tmp_path / "claude-accounts.json"
    claude_reg.write_text(
        json.dumps({
            "emails": {"home": home_email},
            "directories": [str(claude_dir)],
            "scopes": {"home": "acc-1/org-1"},
            "folders": {"home": str(claude_dir)},
        }),
        encoding="utf-8",
    )

    def fake_auth_runner(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({
                "loggedIn": True,
                "authMethod": "claude.ai",
                "apiProvider": "firstParty",
                "subscriptionType": "max_20x",
                "email": home_email,
            }),
            stderr="",
        )

    def fake_claude_fetch(url: str, headers):
        assert headers["Authorization"] == "Bearer tok_test_home"
        if "profile" in url:
            return 200, {"account": {"uuid": "acc-1", "email": home_email}, "organization": {"uuid": "org-1"}}
        return 200, {
            "five_hour": {"utilization": 18.0, "resets_at": "2026-12-16T10:00:00Z"},
            "seven_day": {"utilization": 42.5, "resets_at": "2026-12-22T00:00:00Z"},
        }

    # Set up real ChatGPT account registry and stubbed public /api/integration reader.
    cg_reg = tmp_path / "chatgpt-accounts.json"
    cg_reg.write_text(
        json.dumps({
            "work": {"codex_home": str(tmp_path / "codex-work"), "opencode_credential_id": "cred_work"},
            "personal": {"codex_home": str(tmp_path / "codex-personal"), "opencode_credential_id": "cred_personal"},
        }),
        encoding="utf-8",
    )

    def fake_cg_get(route: str):
        assert route == "/api/integration"
        return [{
            "id": "openai",
            "connections": [
                {"type": "credential", "id": "cred_work", "label": "Work", "method": "oauth"},
                {"type": "credential", "id": "cred_personal", "label": "Personal", "method": "oauth"},
            ],
        }]

    # Real Store.memory() + Room.over(store) with real login_selection row.
    store = Store.memory()
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    login_schema.ensure(store)
    from engine.purge import ensure as ensure_purge
    ensure_purge(store)
    with store.write("login") as tx:
        tx.execute(
            "INSERT INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', 'home', ?, ?, 'acc-1/org-1', 1, '2026-12-16T00:00:00Z')",
            (str(claude_dir), home_ident),
        )

    monkeypatch.setattr(oc_usage_api, "active_providers", lambda: [])
    try:
        room = Room.over(store)
        with oc_posture.open_usage_db_ro(db) as conn:
            report = oc_posture.build_posture(
                conn,
                now=now,
                replay=False,
                room=room,
                claude_registry_path=claude_reg,
                claude_fetch=fake_claude_fetch,
                claude_auth_runner=fake_auth_runner,
                chatgpt_registry_path=cg_reg,
                chatgpt_get=fake_cg_get,
            )

        assert len(report["providers"]) == 1
        claude_row = report["providers"][0]
        assert claude_row["provider"] == "claude"
        assert claude_row["ok"] is True and claude_row["status"] == "ok"
        assert claude_row["account"]["label"] == "home"
        assert claude_row["account"]["active"] is True
        win_by_label = {w["label"]: w["percent_used"] for w in claude_row["windows"]}
        assert win_by_label["five-hour"] == 18.0
        assert win_by_label["weekly"] == 42.5

        assert report["selected"]["claude"] == f"home ({home_ident})"
        assert report["selected"]["chatgpt"] == "work (cred_work)"

        rendered = oc_posture.render(report)
        assert "claude:home · ok" in rendered
        assert "18.0% used" in rendered and "42.5% used" in rendered
        assert f"claude: home ({home_ident})" in rendered
        assert "chatgpt: work (cred_work)" in rendered
        assert "pending F1" not in rendered

        # Unmapped live OpenAI credential reports credential id with (unmapped) rather than guessing a label.
        unmapped_sel = oc_posture.read_selected_logins(
            room=room,
            chatgpt_registry_path=cg_reg,
            chatgpt_get=lambda route: [{
                "id": "openai",
                "connections": [{"type": "credential", "id": "cred_unlisted", "label": "Other", "method": "oauth"}],
            }],
        )
        assert unmapped_sel["chatgpt"] == "cred_unlisted (unmapped)"

        # Room error on login_selection reports honest not known naming the error.
        err_room = _StubRoom(
            login_selection_error={"ok": False, "error": {"code": "unknown_coverage", "message": "login table absent"}}
        )
        err_sel = oc_posture.read_selected_logins(room=err_room, chatgpt_registry_path=cg_reg, chatgpt_get=fake_cg_get)
        assert err_sel["claude"] == "not known (login table absent)"

        # replay=True makes ZERO live calls to Room.login_selection, chatgpt_accounts.opencode_active, or oc_usage.
        replay_room = _StubRoom()
        with oc_posture.open_usage_db_ro(db) as conn:
            replay_report = oc_posture.build_posture(
                conn,
                now=now,
                replay=True,
                room=replay_room,
                claude_registry_path=claude_reg,
                claude_fetch=lambda *a, **k: pytest.fail("replay must not fetch Claude usage"),
                claude_auth_runner=lambda *a, **k: pytest.fail("replay must not run Claude auth"),
                chatgpt_registry_path=cg_reg,
                chatgpt_get=lambda *a, **k: pytest.fail("replay must not read live OpenCode integration"),
            )
        assert replay_report["providers"] == []
        assert replay_report["selected"] == {"claude": "not known", "chatgpt": "not known"}
        assert "login_selection" not in replay_room.calls
    finally:
        store.close()
