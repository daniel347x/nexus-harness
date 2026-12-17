"""oc.sh posture: read-only Room, direct provider meters, recorded spend, drift, render, and CLI.

Offline: every SQLite usage database is a temporary file built through `usage_db_store.connect` and
opened read-only (`?mode=ro`); every Room store is a private `Store.memory()` or `tmp_path` store.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_posture as posture  # noqa: E402
import oc_usage_api  # noqa: E402
import usage_db_store  # noqa: E402
from engine.alloc import Allocator, schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema  # noqa: E402
from engine.operations import schema as operations_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import programs as state_programs, schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402

M1 = 1_794_978_019.0  # 2026-11-18T05:00:19Z
HOUR = 3600.0


def _ensure_schemas(store: Store) -> None:
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    mark_schema.ensure(store)
    app_schema.ensure(store)
    desk_schema.ensure(store)
    neon_gate_schema.ensure(store)


def _open_store(path: Path | None = None) -> Store:
    store = Store.memory() if path is None else Store.open(path, create=True)
    _ensure_schemas(store)
    return store


def isolated_engine(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a private initialized engine.sqlite3 under `root` and point OC_ENGINE_DIR at it."""
    engine_dir = root / "engine"
    engine_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    db_path = engine_dir / "engine.sqlite3"
    with _open_store(db_path):
        pass
    return db_path


def queue_rows(*, quiet: bool = False) -> list[dict]:
    """Normalized queue shape matching `oc_posture.read_queue_from_room`."""
    rows = [
        {
            "program": "[ap:MDQ6N8]",
            "queue_key": "[ap:MDQ6N8]",
            "rank": 1,
            "words": "seat allocator",
            "class": "critical",
            "care": "flexible",
            "note": None,
            "unlined": False,
            "held": False,
            "hold_state": None,
            "hold": None,
            "held_at": None,
            "release_kind": None,
            "release_at": None,
            "owner_seat": None,
            "created_by": None,
            "blockers": [],
            "blocker_programs": [],
            "release": None,
        },
        {
            "program": "[ap:ZN65YR]",
            "queue_key": "[ap:ZN65YR]",
            "rank": 2,
            "words": "unified archiving",
            "class": "important",
            "care": "open",
            "note": None,
            "unlined": False,
            "held": True,
            "hold_state": "active",
            "hold": "halted for Claude quota by Dan's ruling in 301",
            "held_at": M1 - HOUR,
            "release_kind": "manual",
            "release_at": None,
            "owner_seat": "role:primary",
            "created_by": "ses_mgr",
            "blockers": [],
            "blocker_programs": [],
            "release": "dan",
        },
    ]
    if quiet:
        rows.append(
            {
                "program": "[ap:QUIET1]",
                "queue_key": "[ap:QUIET1]",
                "rank": 3,
                "words": "quiet one",
                "class": "important",
                "care": "flexible",
                "note": None,
                "unlined": False,
                "held": False,
                "hold_state": None,
                "hold": None,
                "held_at": None,
                "release_kind": None,
                "release_at": None,
                "owner_seat": None,
                "created_by": None,
                "blockers": [],
                "blocker_programs": [],
                "release": None,
            }
        )
    return rows


def overlay(spikes=(), **kwargs) -> dict:
    return {"entries": queue_rows(**kwargs), "spikes": list(spikes), "warnings": []}


def seed_meter(conn, provider, account, window, points, *, resets, unit="percent", limit=100.0):
    """Exported helper kept compatible for cross-file fixture callers."""
    for observed, percent in points:
        anchor = resets(observed) if callable(resets) else resets
        conn.execute(
            "INSERT INTO quota_readings (id, sampled_at, observed_at, provider, account, window, unit, used,"
            " limit_value, remaining, used_percent, resets_at, age_seconds, status, source, raw)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"{provider}:{account}:{window}:{observed}",
                observed,
                observed,
                provider,
                account,
                window,
                unit,
                percent / 100.0 * limit,
                limit,
                limit - percent / 100.0 * limit,
                percent,
                anchor,
                0,
                "ok",
                "test",
                "{}",
            ),
        )


def seed_session(conn, sid, root, *, role=None, agent=None, title=None, name=None, first=None):
    conn.execute(
        "INSERT INTO sessions (id, program_root, seat_role, agent, title, first_call) VALUES (?,?,?,?,?,?)",
        (sid, root, role, agent, title, first),
    )
    if name and root.startswith("[ap:"):
        conn.execute("INSERT OR IGNORE INTO programs (id, name) VALUES (?,?)", (root, name))


def seed_calls(conn, sid, provider, account, calls):
    for index, (stamp, usd) in enumerate(calls):
        conn.execute(
            "INSERT INTO calls (id, session_id, timestamp, provider, billing_account, api_proxy_usd)"
            " VALUES (?,?,?,?,?,?)",
            (f"{sid}:{stamp}:{index}", sid, stamp, provider, account, usd),
        )


def usage_fixture(path: Path) -> sqlite3.Connection:
    conn = usage_db_store.connect(path)
    six = M1 - 6 * HOUR
    seed_session(conn, "ses_astra", "[ap:MDQ6N8]", role="quick worker", agent="quick-astra-max", name="Seat allocator", first=six)
    seed_session(conn, "ses_sol", "[ap:MDQ6N8]", role="quick worker", agent="quick-sol61-fast-xhigh", first=six + HOUR)
    seed_session(conn, "cc-cond", "[ap:MDQ6N8]", role="Conductor", agent="conductor", first=six)
    seed_session(conn, "cc-mgr", "manager:cc-mgr", role="Manager", agent="manager", first=six - HOUR)
    seed_session(conn, "cc-fork", "job:manager:cc-mgr:cc-fork", role="fork", first=six)
    seed_session(conn, "ses_desk", "lane:desk", role="desk", first=six)
    seed_calls(conn, "ses_astra", "openai", "personal", [(six + 600, 101.0), (M1 + 600, 500.0)])
    seed_calls(conn, "ses_sol", "openai", "personal", [(six + HOUR, 52.0)])
    seed_calls(conn, "cc-cond", "anthropic", "third", [(six + 300, 40.0)])
    seed_calls(conn, "cc-mgr", "anthropic", "third", [(six + 300, 20.0)])
    seed_calls(conn, "cc-fork", "anthropic", "third", [(six + 400, 5.0)])
    seed_calls(conn, "ses_desk", "zai-coding-plan", "main", [(six + 500, 3.0)])
    conn.commit()
    return conn


def build(
    conn,
    queue=None,
    *,
    now: float = M1,
    replay: bool = True,
    room_programs: dict | None = None,
    session_roles: dict | None = None,
    provider_readings: list | None = None,
):
    """Exported helper wrapping `oc_posture.build_posture` with deterministic offline defaults."""
    return posture.build_posture(
        conn,
        now=now,
        replay=replay,
        queue=queue if queue is not None else overlay(),
        queue_source="test",
        room_programs={} if room_programs is None else room_programs,
        session_roles={} if session_roles is None else session_roles,
        provider_readings=provider_readings,
    )


def test_parse_moment_iso_and_hm():
    assert posture.iso(M1) == "2026-11-18T05:00:19Z"
    assert posture.parse_moment("2026-11-18T05:00:19Z") == M1
    assert posture.parse_moment("2026-11-18 05:00:19 UTC") == M1
    assert posture.parse_moment(None) is None
    assert posture.hm(None) == "—"
    with pytest.raises(ValueError):
        posture.parse_moment(True)


def test_read_queue_and_programs_from_real_room(tmp_path):
    store = _open_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, holds_seat, covered_seq, close_on_done, started_at)"
                " VALUES ('ses_mgr', 'opencode', 'manager', 'role:primary', 1, 0, 0, ?)",
                (M1 - 2 * HOUR,),
            )
            state_programs.birth(
                tx,
                id="[ap:MDQ6N8]",
                kind="full",
                title="Seat allocator",
                started_by="ses_mgr",
                excluded_families=[],
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
                now=M1 - HOUR,
            )
            state_programs.birth(
                tx,
                id="[ap:ZN65YR]",
                kind="full",
                title="Unified archiving",
                started_by="ses_mgr",
                excluded_families=[],
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
                now=M1 - HOUR,
            )
            state_programs.set_pause(
                tx,
                id="[ap:ZN65YR]",
                paused_until=posture.iso(M1 + 2 * HOUR),
                pause_why="waiting on window",
                caller="ses_mgr",
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
            )
        alloc = Allocator(store)
        actor = {"caller": "ses_mgr", "env": {"OPENCODE_SESSION_ID": "ses_mgr"}}
        alloc.create_queue_entry(
            queue_key="[ap:MDQ6N8]",
            program="[ap:MDQ6N8]",
            words="seat allocator",
            **{"class": "critical"},
            care="flexible",
            now=M1 - HOUR,
            **actor,
        )
        alloc.create_queue_entry(
            queue_key="[ap:ZN65YR]",
            program="[ap:ZN65YR]",
            words="unified archiving",
            **{"class": "important"},
            care="open",
            now=M1 - HOUR,
            **actor,
        )
        alloc.create_hold(
            hold_id="hold-1",
            program="[ap:ZN65YR]",
            queue_key="[ap:ZN65YR]",
            reason_text="halted by Dan",
            release_kind="manual",
            owner_seat="role:primary",
            created_by="ses_mgr",
            now=M1 - 600,
            **actor,
        )
        alloc.create_spike(
            spike_id="spk-1",
            label="planned sprint",
            state="pending",
            starts_at=M1 + 24 * HOUR,
            release_by=M1 + 48 * HOUR,
            pace=0.3,
            programs=["[ap:ZN65YR]"],
            families=["claude"],
            note="planned sprint",
            now=M1 - 300,
            **actor,
        )

        room = Room.over(store)
        queue, source, err = posture.read_queue_from_room(room=room)
        assert source == "engine.sqlite3" and err is None
        assert [e["program"] for e in queue["entries"]] == ["[ap:MDQ6N8]", "[ap:ZN65YR]"]
        assert queue["entries"][0]["held"] is False
        assert queue["entries"][1]["held"] is True
        assert queue["entries"][1]["hold"] == "halted by Dan"
        assert queue["entries"][1]["release"] == "dan"
        assert queue["spikes"][0]["spike_id"] == "spk-1"
        assert queue["spikes"][0]["families"] == ["claude"]

        progs = posture.read_programs_from_room(room=room)
        assert set(progs) == {"[ap:MDQ6N8]", "[ap:ZN65YR]"}
        assert progs["[ap:MDQ6N8]"]["title"] == "Seat allocator"
        assert posture._pause_state(progs["[ap:MDQ6N8]"], M1) is False
        assert posture._pause_state(progs["[ap:ZN65YR]"], M1) is True
    finally:
        store.close()


def test_read_queue_from_room_refuses_loudly_on_error():
    bad_room = SimpleNamespace(
        allocator_queue=lambda: {"ok": False, "error": {"code": "store_unavailable", "message": "locked"}},
        allocator_holds=lambda **k: {"ok": True, "items": []},
        allocator_spikes=lambda **k: {"ok": True, "items": []},
    )
    with pytest.raises(RuntimeError, match="allocator queue unreadable"):
        posture.read_queue_from_room(room=bad_room)


@pytest.mark.parametrize(
    "row, expected",
    [
        (None, "unknown"),
        ({}, "unknown"),
        ({"paused_until": None}, False),
        ({"paused_until": True}, "unknown"),
        ({"paused_until": ""}, "unknown"),
        ({"paused_until": "forever"}, True),
        ({"paused_until": M1 + 60}, True),
        ({"paused_until": M1 - 60}, False),
        ({"paused_until": "2026-11-18T06:00:00Z"}, True),
        ({"paused_until": "2026-11-18T04:00:00Z"}, False),
        ({"paused_until": "not-a-timestamp"}, "unknown"),
    ],
)
def test_pause_state_distinguishes_paused_unpaused_and_unknown(row, expected):
    assert posture._pause_state(row, M1) == expected


def test_read_spend_and_aggregate_spend_with_room_roles_and_outside_lanes(tmp_path):
    db_path = tmp_path / "usage.sqlite"
    usage_fixture(db_path).close()
    with posture.open_usage_db_ro(db_path) as conn:
        calls = posture.read_spend(conn, M1 - 6 * HOUR, M1)
    # Call after M1 (500.0 USD) is excluded by the [start, end) window.
    assert sum(c["api_proxy_usd"] for c in calls if c["session_id"] == "ses_astra") == pytest.approx(101.0)
    spend = posture.aggregate_spend(
        calls,
        session_roles={"ses_astra": "auditor", "ses_sol": "worker", "cc-cond": "conductor"},
    )
    prog = spend["programs"]["[ap:MDQ6N8]"]
    assert prog["families"]["chatgpt"]["usd"] == pytest.approx(153.0)
    assert prog["families"]["chatgpt"]["roles"]["auditor"]["usd"] == pytest.approx(101.0)
    assert prog["families"]["chatgpt"]["roles"]["worker"]["usd"] == pytest.approx(52.0)
    assert prog["families"]["claude"]["roles"]["conductor"]["usd"] == pytest.approx(40.0)
    assert spend["outside"]["claude"]["Managers"]["usd"] == pytest.approx(20.0)
    assert spend["outside"]["claude"]["forks"]["usd"] == pytest.approx(5.0)
    assert spend["outside"]["glm"]["desk"]["usd"] == pytest.approx(3.0)

    # Missing session role stays "not recorded", never guessed.
    unrecorded = posture.aggregate_spend(calls, session_roles={})
    assert "not recorded" in unrecorded["programs"]["[ap:MDQ6N8]"]["families"]["chatgpt"]["roles"]


def test_read_provider_meters_reports_claude_not_known_and_direct_readings(tmp_path, monkeypatch):
    registry = tmp_path / "claude-accounts.json"
    registry.write_text(json.dumps({
        "emails": {"offline": "offline@example.test"},
        "folders": {"offline": str(tmp_path / "claude-offline")},
        "scopes": {"offline": "offline-account/offline-org"},
    }), encoding="utf-8")

    def fake_claude_auth(*args, **kwargs):
        return SimpleNamespace(returncode=1, stdout="")

    def fake_claude_fetch(*args, **kwargs):
        pytest.fail("Claude OAuth fetch must not run after failed auth")

    def fake_read(name, *, now=None):
        if name == "ollama":
            return {
                "ok": True,
                "account": {"label": "main"},
                "source": "ollama/api",
                "observed_at": now,
                "windows": [{"id": "monthly", "percent_used": 12.5, "resets_at": M1 + 100 * HOUR}],
                "balances": [],
            }
        if name == "openrouter":
            raise RuntimeError("socket timeout")
        return {"ok": False, "error": "auth expired"}

    monkeypatch.setattr(oc_usage_api, "read_provider", fake_read)
    readings = posture.read_provider_meters(
        providers=["claude", "ollama", "openrouter", "kimi"],
        now=M1,
        room=SimpleNamespace(login_selection=lambda: {"ok": True, "data": None}),
        claude_registry_path=registry,
        claude_fetch=fake_claude_fetch,
        claude_auth_runner=fake_claude_auth,
    )
    by_prov = {r["provider"]: r for r in readings}
    assert by_prov["claude"]["status"] == "not_known"
    assert "pending F1" not in by_prov["claude"]["error"]
    assert "auth status" in by_prov["claude"]["error"]
    assert by_prov["ollama"]["status"] == "ok" and by_prov["ollama"]["windows"][0]["percent_used"] == 12.5
    assert by_prov["openrouter"]["status"] == "not_known" and "socket timeout" in by_prov["openrouter"]["error"]
    assert by_prov["kimi"]["status"] == "not_known" and "auth expired" in by_prov["kimi"]["error"]


def test_build_posture_drift_replay_vs_live_and_unlisted_programs(tmp_path, monkeypatch):
    db_path = tmp_path / "usage.sqlite"
    usage_fixture(db_path).close()
    monkeypatch.setattr(posture, "read_provider_meters", lambda **k: pytest.fail("replay must not read live meters"))
    queue = {
        "entries": [
            {**queue_rows()[0]},
            {**queue_rows()[1], "hold": ""},
        ],
        "spikes": [
            {
                "spike_id": "spk-exp",
                "state": "expired",
                "starts_at": M1 - 48 * HOUR,
                "release_by": M1 - HOUR,
                "pace": 0.3,
                "programs": ["[ap:ZN65YR]"],
                "families": ["claude"],
                "note": "never came",
            }
        ],
        "warnings": [],
    }
    room_programs = {
        "[ap:MDQ6N8]": {"id": "[ap:MDQ6N8]", "lifecycle": "sealed", "paused_until": None, "shows": "idle", "title": "Seat allocator"},
        "[ap:ZN65YR]": {"id": "[ap:ZN65YR]", "lifecycle": "open", "paused_until": None, "shows": "running", "title": "Unified archiving"},
        "[ap:UNLIST]": {"id": "[ap:UNLIST]", "lifecycle": "open", "paused_until": None, "shows": "running", "title": "Unlisted"},
    }
    with posture.open_usage_db_ro(db_path) as conn:
        report = build(conn, queue=queue, replay=True, room_programs=room_programs, session_roles={"cc-cond": "conductor"})

    assert report["schema"] == "oc-posture/1"
    assert report["providers"] == []
    assert report["selected"] == {"claude": "not known", "chatgpt": "not known"}
    assert any("sealed in Room while still listed" in d for d in report["drift"])
    assert any("active hold has no reason" in d for d in report["drift"])
    assert any("spk-exp: stored state is expired" in d for d in report["drift"])
    unlisted = next(p for p in report["programs"] if p["program"] == "[ap:UNLIST]")
    assert unlisted["listed"] is False and unlisted["queue_status"] == "not recorded"


def test_render_caps_unlisted_burners_and_show_all_expands():
    def prog(n, *, listed=False, held=False, shows="idle", pts=0.0, hold=None):
        spend = {"families": {"claude": {"usd": pts, "calls": 1, "roles": {"worker": {"usd": pts, "calls": 1, "sessions": 1}}}}} if pts else None
        return {
            "program": f"[ap:P{n:05d}]",
            "rank": n if listed else None,
            "words": f"Program {n}",
            "listed": listed,
            "queue_status": "recorded" if listed else "not recorded",
            "class": "important" if listed else None,
            "care": "flexible" if listed else None,
            "unlined": False if listed else None,
            "held": held,
            "hold": hold,
            "lifecycle": "open",
            "paused": False,
            "shows": shows,
            "spend": spend,
        }

    long_hold = "Dan, 361: " + ("very long hold explanation " * 8)
    programs = [
        prog(1, listed=True, held=True, hold={"state": "active", "reason": long_hold, "release_kind": "manual", "owner_seat": "role:primary", "created_by": "ses_m", "blockers": []}),
        prog(2, listed=False, shows="running", pts=0.0),
        *(prog(10 + i, pts=20.0 - i) for i in range(18)),
        *(prog(40 + i, pts=0.0) for i in range(5)),
    ]
    report = {
        "at": "2026-12-08T00:00:00Z",
        "replay": True,
        "providers": [],
        "selected": {"claude": "not known", "chatgpt": "not known"},
        "spikes": [],
        "programs": programs,
        "holds": [],
        "outside_programs": {},
        "drift": [],
        "warnings": [],
    }
    compact = posture.render(report)
    assert "[ap:P00001]" in compact and long_hold not in compact
    assert "[ap:P00002]" in compact  # Room-running always shown
    assert "[ap:P00010]" in compact and "[ap:P00024]" in compact  # top 15 burners
    assert "[ap:P00025]" not in compact  # 16th burner omitted
    assert "[ap:P00040]" not in compact  # zero-spend unlisted omitted
    assert "+8 more programs · --all" in compact

    full = posture.render(report, show_all=True)
    assert long_hold in full
    assert "[ap:P00025]" in full and "[ap:P00040]" in full
    assert "more programs · --all" not in full


def test_main_cli_replay_json_all_and_future_moment_refusal(tmp_path, capsys, monkeypatch):
    isolated_engine(tmp_path, monkeypatch)
    db_path = tmp_path / "usage.sqlite"
    conn = usage_fixture(db_path)
    for i in range(20):
        handle = f"[ap:DORM{i:02d}]"
        seed_session(conn, f"ses_d{i}", handle, role="quick worker", name=f"Dormant {i}", first=M1 - 2 * HOUR)
        seed_calls(conn, f"ses_d{i}", "openai", "personal", [(M1 - HOUR, 0.5 + i * 0.1)])
    conn.commit()
    conn.close()

    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps(overlay()), encoding="utf-8")
    base = ["--db", str(db_path), "--queue-file", str(queue), "--at", "2026-11-18T05:00:19Z"]

    assert posture.main(base) == 0
    default_out = capsys.readouterr().out
    assert "more programs · --all" in default_out

    assert posture.main([*base, "--all"]) == 0
    all_out = capsys.readouterr().out
    assert "more programs · --all" not in all_out and "[ap:DORM00]" in all_out

    assert posture.main([*base, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "oc-posture/1" and data["replay"] is True
    assert data["at"] == "2026-11-18T05:00:19Z"
    assert len(data["programs"]) >= 20

    assert posture.main(["--at", "2099-01-01T00:00:00Z", "--no-queue"]) == 2
    assert "past moment" in capsys.readouterr().err

    assert posture.main(["--db", str(tmp_path / "missing.sqlite"), "--no-queue"]) == 2
    assert "no usage database" in capsys.readouterr().err
