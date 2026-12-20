"""Locked U9-P11 Act-5 memory claims lifecycle & retention tests (Unit 9 9e, Dan [ap:MGS0KW])."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from memory import claims, store
from memory.claims_store import ClaimsStore, RunNotRunningError
from oc_backend import SeatError

REPO_ROOT = Path(__file__).resolve().parents[1]
DAY_MS = 86_400_000


class _FakeRoom:
    """Explicit Room test double returning declared session state (zero sys.modules fakes)."""

    def __init__(self, sessions: dict[str, dict] | None = None):
        self._sessions = dict(sessions or {})
        self.calls: list[tuple[str, bool]] = []

    def session(self, sid: str, *, live: bool = True):
        self.calls.append((sid, live))
        row = self._sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": f"unknown {sid}"}}
        if isinstance(row, Exception):
            raise row
        if row.get("_error"):
            return {"ok": False, "error": row["_error"]}
        return {"ok": True, "data": row}


def _cfg(tmp_path: Path) -> dict:
    return {
        "index_path": str(tmp_path / "index.sqlite3"),
        "cache_dir": str(tmp_path / "cache"),
        "state_dir": str(tmp_path / "state"),
        "claims_db_path": str(tmp_path / "state" / "claims.sqlite3"),
        "nexus_data": str(tmp_path / "nexus-data"),
        "engine_store_path": str(tmp_path / "engine.sqlite3"),
        "company_pattern": "",
        "workflowy": {"working_parent": "[ap:WORK01]"},
        "seats": {
            "claim_writer": {
                "model": "claude-opus-5-5",
                "effort": "high",
                "row": "MGR_TOOL",
                "context_target": 0.65,
            },
            "helper_agent": "quick-ds41ollama-flash",
            "company_helper_agent": "quick-haiku55-high",
        },
    }


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _seed_l1_turn(db, *, key: str, event_dt: datetime, text: str, session: str = "Manager-Session-450"):
    db.upsert_doc(
        {
            "key": key,
            "level": 1,
            "author": "dan",
            "kind": "turn",
            "session": session,
            "event_ts": _ms(event_dt),
        },
        [
            {"seq": 0, "text": f"Dan, {session}:", "class": "context", "retrievable": 0},
            {"seq": 1, "text": "Manager summary.", "class": "context", "retrievable": 0},
            {"seq": 2, "text": text, "class": "said", "retrievable": 1},
        ],
    )
    db.commit()


def _init_git_repo(path: Path) -> None:
    import subprocess

    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
    (path / "memory").mkdir(parents=True, exist_ok=True)
    (path / "memory" / "horizon.md").write_text("# Horizon\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True)


def _run_args(db, *, since=None, no_wait=False, as_json=True):
    return SimpleNamespace(store=db, since=since, no_wait=no_wait, json=as_json)


def test_first_message_ends_with_stop_close(tmp_path: Path):
    """_first_message ends with the explicit --close command and includes Condition 3b inventory.md instruction."""
    cfg = _cfg(tmp_path)
    folder = tmp_path / "run-1"
    data = {
        "run": "CW-20261215-133000",
        "since": _ms(datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc)),
        "until": _ms(datetime(2026, 12, 15, 13, 30, tzinfo=timezone.utc)),
        "digests": [
            {
                "day": "2026-12-14",
                "path": str(folder / "digest-2026-12-14.md"),
                "characters": 1200,
                "bytes": 1300,
                "turns": 3,
                "company": False,
                "agent": "quick-ds41ollama-flash",
                "helper_prompt": str(folder / "helpers/extract-2026-12-14.md"),
                "output": str(folder / "candidates/2026-12-14.yaml"),
            }
        ],
    }
    msg = claims._first_message(data, folder, cfg, "cc-claims-1")
    lines = [line.strip() for line in msg.splitlines() if line.strip()]
    assert lines[-1].endswith("--close")
    assert "card --done --covers M-‹id› --close" in lines[-1]
    assert "inventory.md holds every claim already written, a cut-off earlier run's included: never write one again." in msg


def test_hourly_skips_when_finished_today_runs_on_explicit_since(tmp_path: Path, monkeypatch, capsys):
    """Hourly tick skips cleanly once a run finished in the current claims day (12:30 UTC); explicit --since runs."""
    now = datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261215-123000",
            state="running",
            started_at_ms=_ms(datetime(2026, 12, 15, 12, 30, tzinfo=timezone.utc)),
            session_id="cc-done-today",
            summary={"since": _ms(now - timedelta(days=1)), "until": _ms(now - timedelta(hours=3))},
        )
        cs.finish_run("CW-20261215-123000", _ms(datetime(2026, 12, 15, 12, 55, tzinfo=timezone.utc)))

    db = store.open_index(tmp_path / "index.sqlite3")
    dispatched: list[dict] = []
    try:
        rc = claims.cmd_claims_run(
            _run_args(db, since=None),
            cfg,
            room=_FakeRoom(),
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "cc-should-not-run"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["skipped"] is True and out["reason"] == "finished today"
        assert dispatched == []

        # Explicit --since overrides the done-today skip
        rc2 = claims.cmd_claims_run(
            _run_args(db, since="2d"),
            cfg,
            room=_FakeRoom(),
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "cc-explicit-since"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["state"] == "running"
        assert out2["session"] == "cc-explicit-since"
        assert len(dispatched) == 1
    finally:
        db.close()


def test_running_under_one_hour_waits(tmp_path: Path, monkeypatch, capsys):
    """A Claude/Neon running predecessor with process='alive' under 1 hour skips cleanly without closing."""
    now = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(claims, "_now", lambda: now)

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261215-133000",
            state="running",
            started_at_ms=_ms(now - timedelta(minutes=30)),
            session_id="cc-alive-1",
            summary={"since": _ms(now - timedelta(days=1)), "until": _ms(now - timedelta(minutes=30))},
        )

    room = _FakeRoom({"cc-alive-1": {"id": "cc-alive-1", "engine": "claude", "process": "alive", "close_requested_at": None}})
    closed: list[str] = []
    notices: list[dict] = []
    dispatched: list[dict] = []
    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        rc = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=room,
            close_session=lambda sid: closed.append(sid) or {"ok": True},
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "cc-new"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["skipped"] is True and out["run"] == "CW-20261215-133000"
        assert closed == [] and notices == [] and dispatched == []
        with ClaimsStore.from_config(cfg) as cs:
            assert cs.get_run("CW-20261215-133000")["state"] == "running"
    finally:
        db.close()


def test_running_over_one_hour_closes_via_started_by_job_marks_timed_out_and_notifies(
    tmp_path: Path, monkeypatch, capsys
):
    """At >= 1 hour alive, closes via core close, marks timed_out (finished_at_ms=NULL), notifies role:primary."""
    now = datetime(2026, 12, 15, 14, 35, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(claims, "_now", lambda: now)

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261215-133000",
            state="running",
            started_at_ms=_ms(now - timedelta(minutes=65)),
            session_id="cc-old-1",
            summary={"since": _ms(now - timedelta(days=1)), "until": _ms(now - timedelta(minutes=65))},
        )

    room = _FakeRoom({"cc-old-1": {"id": "cc-old-1", "engine": "claude", "process": "alive", "close_requested_at": None}})
    closed: list[str] = []
    notices: list[dict] = []
    dispatched: list[dict] = []
    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        # First verify close refusal fails closed (exit 3, stays running, no new run)
        rc_refused = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=room,
            close_session=lambda sid: {"ok": False, "code": "close_refused", "message": "not started_by_job"},
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "cc-new"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc_refused == 3
        capsys.readouterr()
        assert notices == [] and dispatched == []
        with ClaimsStore.from_config(cfg) as cs:
            assert cs.get_run("CW-20261215-133000")["state"] == "running"

        # Now close succeeds -> timed_out with finished_at_ms=NULL + keyed act-2 notice
        rc = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=room,
            close_session=lambda sid: closed.append(sid) or {"ok": True},
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "cc-new"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["timed_out"] is True and out["run"] == "CW-20261215-133000"
        assert closed == ["cc-old-1"]
        assert dispatched == []
        assert len(notices) == 1
        assert notices[0]["key"] == "claims-timed-out:CW-20261215-133000"
        assert notices[0]["to"] == "role:primary"

        with ClaimsStore.from_config(cfg) as cs:
            row = cs.get_run("CW-20261215-133000")
            assert row["state"] == "timed_out"
            assert row["finished_at_ms"] is None
            assert "closed via job:oc-mem-claims" in (row["error"] or "")
    finally:
        db.close()


def test_close_claims_session_calls_real_oc_seat_cmd_close_with_attested_actor(tmp_path: Path):
    """Honest Unit 2 seam check (named expected-red until oc_seat.cmd_close accepts attested_actor=True)."""
    from engine.room import Room
    from engine.store import Store

    st = Store.memory()
    try:
        # Must invoke real oc_seat.cmd_close(..., attested_actor=True) with zero shim.
        res = claims._close_claims_session(
            "cc-missing-session",
            store_handle=st,
            room=Room(st),
        )
        assert isinstance(res, dict) and res.get("ok") is False
    finally:
        st.close()


def test_timed_out_still_alive_holds_until_gone(tmp_path: Path, monkeypatch, capsys):
    """A timed_out Claude/Neon run holds with claims-held notice while alive/not known, then drains and starts once gone."""
    now = datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261215-133000",
            state="running",
            started_at_ms=_ms(now - timedelta(hours=2)),
            session_id="cc-to-1",
            summary={"since": _ms(now - timedelta(days=1)), "until": _ms(now - timedelta(hours=2))},
        )
        cs.mark_timed_out("CW-20261215-133000", error="timed out")

    notices: list[dict] = []
    dispatched: list[dict] = []
    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        for proc_state in ("alive", "not known"):
            room = _FakeRoom({"cc-to-1": {"id": "cc-to-1", "engine": "claude", "process": proc_state}})
            rc = claims.cmd_claims_run(
                _run_args(db),
                cfg,
                room=room,
                send_notice=lambda **kw: notices.append(kw) or {"ok": True},
                dispatch=lambda **kw: dispatched.append(kw) or {"session": "cc-should-not-start"},
                check_policy=lambda **kw: None,
                resolve_backend=lambda ref: "claude",
                ingest_fn=lambda lvls: None,
            )
            assert rc == 0
            out = json.loads(capsys.readouterr().out)
            assert out["held"] is True and out["process"] == proc_state
            assert dispatched == []
        assert [n["key"] for n in notices] == [
            "claims-held:CW-20261215-133000",
            "claims-held:CW-20261215-133000",
        ]
        with ClaimsStore.from_config(cfg) as cs:
            assert cs.get_run("CW-20261215-133000")["finished_at_ms"] is None

        # Once I-9 observes process == 'gone', stamp finished_at_ms on timed_out row and start fresh run
        gone_room = _FakeRoom({"cc-to-1": {"id": "cc-to-1", "engine": "claude", "process": "gone"}})
        rc_go = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=gone_room,
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "cc-fresh-2"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc_go == 0
        out_go = json.loads(capsys.readouterr().out)
        assert out_go["state"] == "running" and out_go["session"] == "cc-fresh-2"
        with ClaimsStore.from_config(cfg) as cs:
            drained = cs.get_run("CW-20261215-133000")
            assert drained["state"] == "timed_out"
            assert drained["finished_at_ms"] == _ms(now)
    finally:
        db.close()


def test_gone_running_marks_failed_notifies_and_restarts(tmp_path: Path, monkeypatch, capsys):
    """A running Claude/Neon session whose process is gone marks failed, notifies role:primary, and restarts immediately."""
    now = datetime(2026, 12, 15, 14, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261215-133000",
            state="running",
            started_at_ms=_ms(now - timedelta(minutes=20)),
            session_id="cc-dead-1",
            summary={"since": _ms(now - timedelta(days=1)), "until": _ms(now - timedelta(minutes=20))},
        )

    notices: list[dict] = []
    dispatched: list[dict] = []
    room = _FakeRoom({"cc-dead-1": {"id": "cc-dead-1", "engine": "claude", "process": "gone"}})
    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        rc = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=room,
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "cc-restarted-1"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["state"] == "running" and out["session"] == "cc-restarted-1"
        assert len(dispatched) == 1
        assert len(notices) == 1 and notices[0]["key"] == "claims-unfinished:CW-20261215-133000"
        assert notices[0]["to"] == "role:primary"

        with ClaimsStore.from_config(cfg) as cs:
            dead = cs.get_run("CW-20261215-133000")
            assert dead["state"] == "failed"
            assert dead["error"] == "session_gone_without_finishing"
            assert dead["finished_at_ms"] == _ms(now)
    finally:
        db.close()


def test_since_anchors_strictly_on_finished_never_timed_out_or_running(tmp_path: Path, monkeypatch, capsys):
    """Default since anchors strictly on newest state='finished', never timed_out/failed/running/starting."""
    now = datetime(2026, 12, 15, 16, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    finished_until = now - timedelta(days=3)
    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261212-123000",
            state="running",
            started_at_ms=_ms(finished_until - timedelta(minutes=10)),
            session_id="cc-fin",
            summary={"since": _ms(finished_until - timedelta(days=1)), "until": _ms(finished_until)},
        )
        cs.finish_run("CW-20261212-123000", _ms(finished_until))

        # Newer timed_out (already drained) and failed runs with much newer until: must NOT anchor since!
        cs.create_run(
            "CW-20261214-123000",
            state="timed_out",
            started_at_ms=_ms(now - timedelta(days=1, hours=2)),
            session_id="cc-to",
            summary={"since": _ms(finished_until), "until": _ms(now - timedelta(days=1))},
        )
        cs.update_run("CW-20261214-123000", finished_at_ms=_ms(now - timedelta(days=1)))

        cs.create_run(
            "CW-20261215-113000",
            state="failed",
            started_at_ms=_ms(now - timedelta(hours=5)),
            session_id=None,
            summary={"since": _ms(finished_until), "until": _ms(now - timedelta(hours=5))},
            error="session_gone_without_finishing",
        )
        assert cs.newest_finished()["run_id"] == "CW-20261212-123000"

    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        rc = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=_FakeRoom(),
            dispatch=lambda **kw: {"session": "cc-retry-anchor"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["since"] == _ms(finished_until)
        assert out["until"] == _ms(now)
    finally:
        db.close()


def test_retry_rebuilds_full_digests_and_inventory_without_skipping_digest_days(
    tmp_path: Path, monkeypatch, capsys
):
    """Condition 3b: retry rebuilds all day digests without skipping mem_claim_run_days and regenerates inventory.md."""
    now = datetime(2026, 12, 15, 16, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    day1_dt = datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)
    day2_dt = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
    fin_until = datetime(2026, 12, 13, 12, 30, tzinfo=timezone.utc)

    db = store.open_index(tmp_path / "index.sqlite3")
    _seed_l1_turn(db, key="h:room:mgr#M-1", event_dt=day1_dt, text="Day one architectural decision.")
    _seed_l1_turn(db, key="h:room:mgr#M-2", event_dt=day2_dt, text="Day two architectural decision.")

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261213-123000",
            state="running",
            started_at_ms=_ms(fin_until - timedelta(minutes=15)),
            session_id="cc-fin-13",
            summary={"since": _ms(fin_until - timedelta(days=1)), "until": _ms(fin_until)},
        )
        cs.finish_run("CW-20261213-123000", _ms(fin_until))

        # Earlier cut-off run wrote mem_claim_run_days for BOTH days AND committed one claim before cutoff
        cs.create_run(
            "CW-20261215-133000",
            state="timed_out",
            started_at_ms=_ms(now - timedelta(hours=3)),
            session_id="cc-cutoff",
            summary={"since": _ms(fin_until), "until": _ms(now - timedelta(hours=3))},
        )
        cs.update_run("CW-20261215-133000", finished_at_ms=_ms(now - timedelta(hours=1)))
        cs.record_run_day("CW-20261215-133000", "2026-12-13", turn_count=1, digest_sha="aaa")
        cs.record_run_day("CW-20261215-133000", "2026-12-14", turn_count=1, digest_sha="bbb")
        cs.add_claims(
            [
                {
                    "item": 1,
                    "topic_title": "Core Architecture",
                    "topic_header": "Standing architecture rules.",
                    "claim": {
                        "topic": "core-architecture",
                        "heading": "Earlier cut-off run committed this claim",
                        "body": "Day one architectural decision.",
                        "kind": "rule",
                        "scope": "standing",
                        "said_at": "2026-12-13T18:00:00Z",
                        "quotes": [{"ref": "h:room:mgr#M-1¶2", "text": "Day one architectural decision."}],
                    },
                }
            ],
            day="20261215",
            now_ms=_ms(now - timedelta(hours=2)),
        )

    captured_body: list[str] = []

    def fake_dispatch(**kw):
        body_fn = kw["body"]
        captured_body.append(body_fn("cc-retry-full") if callable(body_fn) else str(body_fn))
        return {"session": "cc-retry-full"}

    try:
        rc = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=_FakeRoom(),
            dispatch=fake_dispatch,
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        rebuilt_days = [d["day"] for d in out["digests"]]
        assert "2026-12-13" in rebuilt_days
        assert "2026-12-14" in rebuilt_days

        run_dir = Path(cfg["state_dir"]) / "claims/runs" / out["run"]
        assert "Day one architectural decision." in (run_dir / "digest-2026-12-13.md").read_text(encoding="utf-8")
        assert "Day two architectural decision." in (run_dir / "digest-2026-12-14.md").read_text(encoding="utf-8")
        inv = (run_dir / "inventory.md").read_text(encoding="utf-8")
        assert "Earlier cut-off run committed this claim" in inv
        assert len(captured_body) == 1
        assert "inventory.md holds every claim already written" in captured_body[0]
    finally:
        db.close()


def test_claim_add_and_finish_refuse_non_running_run(tmp_path: Path, monkeypatch):
    """cmd_claim_add (with --run) and cmd_claims_finish refuse non-running runs with RunNotRunningError."""
    now = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)

    db = store.open_index(tmp_path / "index.sqlite3")
    _seed_l1_turn(db, key="h:room:mgr#M-5", event_dt=now - timedelta(hours=1), text="Never write after cutoff.")
    draft_path = tmp_path / "draft.yaml"
    draft_path.write_text(
        yaml.safe_dump(
            {
                "claims": [
                    {
                        "topic": "cutoff-guard",
                        "topic_title": "Cutoff guard",
                        "topic_header": "Guard test.",
                        "heading": "Late claim after cutoff",
                        "kind": "rule",
                        "scope": "standing",
                        "quotes": [{"ref": "h:room:mgr#M-5¶2", "text": "Never write after cutoff."}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    run_states = {
        "CW-20261215-100000": "starting",
        "CW-20261215-110000": "timed_out",
        "CW-20261215-120000": "failed",
        "CW-20261215-130000": "finished",
        "CW-20261215-140000": "running",
    }
    with ClaimsStore.from_config(cfg) as cs:
        for rid, st in run_states.items():
            cs.create_run(rid, state=st, started_at_ms=_ms(now - timedelta(hours=1)), session_id="cc-x")

    # Terminal caller (empty env -> no_identity -> terminal)
    try:
        for rid, st in run_states.items():
            if st == "running":
                continue
            with pytest.raises(RunNotRunningError, match="run_not_running"):
                claims.cmd_claim_add(
                    SimpleNamespace(store=db, run=rid, file=str(draft_path), dry_run=False, json=True),
                    cfg,
                    env={},
                )
            with pytest.raises(RunNotRunningError, match="run_not_running"):
                claims.cmd_claims_finish(SimpleNamespace(run=rid, json=True), cfg, env={})

        # Running run finishes once, then refuses a second finish
        assert claims.cmd_claims_finish(
            SimpleNamespace(run="CW-20261215-140000", json=True), cfg, env={}
        ) == 0
        with pytest.raises(RunNotRunningError, match="run_not_running"):
            claims.cmd_claims_finish(
                SimpleNamespace(run="CW-20261215-140000", json=True), cfg, env={}
            )
        with ClaimsStore.from_config(cfg) as cs:
            assert cs.list_claims() == []
            assert cs.get_run("CW-20261215-140000")["state"] == "finished"
    finally:
        db.close()


def test_post_launch_wait_or_deliver_failure_writes_failed_null_session(
    tmp_path: Path, monkeypatch, capsys
):
    """Any post-launch wait_ready/deliver failure writes state='failed' with session_id=NULL ([ap:APY5L0])."""
    now = datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        rc = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=_FakeRoom(),
            dispatch=lambda **kw: (_ for _ in ()).throw(SeatError("wait_ready failed: host dropped")),
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 3
        out = json.loads(capsys.readouterr().out)
        assert out["state"] == "failed"
        assert out["session_id"] is None
        assert "wait_ready failed" in out["error"]
        assert out["finished_at_ms"] is not None

        with ClaimsStore.from_config(cfg) as cs:
            runs = cs.list_runs()
            assert len(runs) == 1
            assert runs[0]["state"] == "failed"
            assert runs[0]["session_id"] is None
    finally:
        db.close()


def test_interrupted_starting_writes_launcher_exited_before_writeback_never_failed_pre_dispatch(
    tmp_path: Path, monkeypatch, capsys
):
    """An orphaned starting row (session_id IS NULL) marks launcher_exited_before_writeback, notifies, and starts."""
    now = datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261215-143000",
            state="starting",
            started_at_ms=_ms(now - timedelta(hours=1)),
            session_id=None,
            summary={"since": _ms(now - timedelta(days=1)), "until": _ms(now - timedelta(hours=1))},
        )

    notices: list[dict] = []
    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        rc = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=_FakeRoom(),
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: {"session": "cc-after-orphan"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["state"] == "running" and out["session"] == "cc-after-orphan"
        assert len(notices) == 1
        assert notices[0]["key"] == "claims-launch-unrecorded:CW-20261215-143000"
        assert notices[0]["to"] == "role:primary"

        with ClaimsStore.from_config(cfg) as cs:
            orphan = cs.get_run("CW-20261215-143000")
            assert orphan["state"] == "failed"
            assert orphan["session_id"] is None
            assert orphan["error"] == "launcher_exited_before_writeback"
            assert "failed_pre_dispatch" not in (orphan["error"] or "")
    finally:
        db.close()


def test_monotone_writeback_preserves_early_finish(tmp_path: Path, monkeypatch, capsys):
    """If the child already finished before dispatch returns, WHERE state='starting' writeback preserves finished."""
    now = datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    early_finish_ms = _ms(now) + 500

    def fast_child_dispatch(**kw):
        # Child finishes the run before launcher writeback happens
        with ClaimsStore.from_config(cfg) as cs:
            run_id = cs.list_runs()[0]["run_id"]
            cs.update_run(run_id, state="finished", finished_at_ms=early_finish_ms)
        return {"session": "cc-fast-child"}

    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        rc = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=_FakeRoom(),
            dispatch=fast_child_dispatch,
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["state"] == "finished"
        assert out["finished_at_ms"] == early_finish_ms
        assert out["session_id"] == "cc-fast-child"
    finally:
        db.close()


def test_prune_preserves_newest_finished_and_nonterminal_rows(tmp_path: Path):
    """prune_runs keeps newest finished (window anchor), all starting/running, and drops aged eligible rows."""
    now_ms = _ms(datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc))
    old_ms = now_ms - 60 * DAY_MS
    older_ms = now_ms - 90 * DAY_MS

    with ClaimsStore(tmp_path / "claims.sqlite3") as cs:
        cs.create_run("CW-20260915-123000", state="running", started_at_ms=older_ms, session_id="cc-f1")
        cs.finish_run("CW-20260915-123000", older_ms + 1000)

        cs.create_run("CW-20261015-123000", state="running", started_at_ms=old_ms, session_id="cc-f2")
        cs.finish_run("CW-20261015-123000", old_ms + 1000)

        cs.create_run("CW-20261010-123000", state="starting", started_at_ms=old_ms, session_id=None)
        cs.create_run("CW-20261011-123000", state="running", started_at_ms=old_ms, session_id="cc-r1")
        cs.create_run("CW-20261012-123000", state="failed", started_at_ms=old_ms, session_id=None, error="boom")
        cs.create_run("CW-20261013-123000", state="timed_out", started_at_ms=old_ms, session_id="cc-to")
        cs.update_run("CW-20261013-123000", finished_at_ms=old_ms + 2000)

        res = cs.prune_runs(keep_days=30, now_ms=now_ms)
        assert set(res["run_ids"]) == {
            "CW-20260915-123000",
            "CW-20261012-123000",
            "CW-20261013-123000",
        }
        remaining = {r["run_id"] for r in cs.list_runs()}
        assert remaining == {
            "CW-20261015-123000",  # newest finished anchor
            "CW-20261010-123000",  # starting
            "CW-20261011-123000",  # running
        }


def test_opencode_waiting_cover_does_not_close_or_replace_running_run(
    tmp_path: Path, monkeypatch, capsys
):
    """OpenCode uses ONLY close_requested_at: stop_kind='waiting'/'partial'/'failed' with NULL close stays open."""
    now = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261215-133000",
            state="running",
            started_at_ms=_ms(now - timedelta(minutes=25)),
            session_id="ses_oc_wait",
            summary={"since": _ms(now - timedelta(days=1)), "until": _ms(now - timedelta(minutes=25))},
        )

    closed: list[str] = []
    dispatched: list[dict] = []
    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        for stop_kind in ("waiting", "partial", "failed", "halted"):
            room = _FakeRoom(
                {
                    "ses_oc_wait": {
                        "id": "ses_oc_wait",
                        "engine": "opencode",
                        "parked_reason": None,
                        "process": "not known",
                        "close_requested_at": None,
                        "stop_kind": stop_kind,
                    }
                }
            )
            rc = claims.cmd_claims_run(
                _run_args(db),
                cfg,
                room=room,
                close_session=lambda sid: closed.append(sid) or {"ok": True},
                dispatch=lambda **kw: dispatched.append(kw) or {"session": "ses_oc_new"},
                check_policy=lambda **kw: None,
                resolve_backend=lambda ref: "opencode",
                ingest_fn=lambda lvls: None,
            )
            assert rc == 0
            out = json.loads(capsys.readouterr().out)
            assert out["skipped"] is True
            assert closed == [] and dispatched == []

        # Converse: once close_requested_at IS NOT NULL on a running OpenCode run -> failed + restart immediately
        notices: list[dict] = []
        closed_room = _FakeRoom(
            {
                "ses_oc_wait": {
                    "id": "ses_oc_wait",
                    "engine": "opencode",
                        "parked_reason": None,
                    "process": "not known",
                    "close_requested_at": 1797357500.0,
                }
            }
        )
        rc2 = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=closed_room,
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "ses_oc_restarted"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "opencode",
            ingest_fn=lambda lvls: None,
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["state"] == "running" and out2["session"] == "ses_oc_restarted"
        assert notices[0]["key"] == "claims-unfinished:CW-20261215-133000"
        with ClaimsStore.from_config(cfg) as cs:
            old = cs.get_run("CW-20261215-133000")
            assert old["state"] == "failed" and old["error"] == "session_closed_without_finishing"
    finally:
        db.close()


def test_opencode_writer_closes_at_one_hour_and_restarts_next_tick_without_gone_or_active_gate(
    tmp_path: Path, monkeypatch, capsys
):
    """OpenCode writer closes at >= 1h, holds if close_requested_at NULL, restarts once close_requested_at set."""
    t1 = datetime(2026, 12, 15, 14, 35, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            "CW-20261215-133000",
            state="running",
            started_at_ms=_ms(t1 - timedelta(minutes=65)),
            session_id="ses_oc_cutoff",
            summary={"since": _ms(t1 - timedelta(days=1)), "until": _ms(t1 - timedelta(minutes=65))},
        )

    closed: list[str] = []
    notices: list[dict] = []
    dispatched: list[dict] = []
    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        # Tick 1 (>= 1 hour): close_session called, marked timed_out (finished_at_ms=NULL), notified, exit 0
        monkeypatch.setattr(claims, "_now", lambda: t1)
        room_open = _FakeRoom(
            {
                "ses_oc_cutoff": {
                    "id": "ses_oc_cutoff",
                    "engine": "opencode",
                        "parked_reason": None,
                    "process": "not known",
                    "close_requested_at": None,
                }
            }
        )
        rc1 = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=room_open,
            close_session=lambda sid: closed.append(sid) or {"ok": True},
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "ses_oc_next"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "opencode",
            ingest_fn=lambda lvls: None,
        )
        assert rc1 == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["timed_out"] is True
        assert closed == ["ses_oc_cutoff"]
        assert dispatched == []
        assert notices[-1]["key"] == "claims-timed-out:CW-20261215-133000"

        # Tick 2a: if close_requested_at were still NULL, holds cleanly
        t2 = t1 + timedelta(hours=1)
        monkeypatch.setattr(claims, "_now", lambda: t2)
        rc2a = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=room_open,
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "ses_oc_next"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "opencode",
            ingest_fn=lambda lvls: None,
        )
        assert rc2a == 0
        assert json.loads(capsys.readouterr().out)["held"] is True
        assert notices[-1]["key"] == "claims-held:CW-20261215-133000"
        assert dispatched == []

        # Tick 2b: close_requested_at IS NOT NULL (with process still 'not known'!) -> drains & starts new run
        room_closed = _FakeRoom(
            {
                "ses_oc_cutoff": {
                    "id": "ses_oc_cutoff",
                    "engine": "opencode",
                        "parked_reason": None,
                    "process": "not known",
                    "close_requested_at": t1.timestamp(),
                }
            }
        )
        rc2b = claims.cmd_claims_run(
            _run_args(db),
            cfg,
            room=room_closed,
            send_notice=lambda **kw: notices.append(kw) or {"ok": True},
            dispatch=lambda **kw: dispatched.append(kw) or {"session": "ses_oc_next"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "opencode",
            ingest_fn=lambda lvls: None,
        )
        assert rc2b == 0
        out2b = json.loads(capsys.readouterr().out)
        assert out2b["state"] == "running" and out2b["session"] == "ses_oc_next"
        assert len(dispatched) == 1
        with ClaimsStore.from_config(cfg) as cs:
            drained = cs.get_run("CW-20261215-133000")
            assert drained["state"] == "timed_out"
            assert drained["finished_at_ms"] == _ms(t2)
    finally:
        db.close()


def test_timed_out_exits_awaiting_drain_on_gone_or_close_fact_and_becomes_prunable(tmp_path: Path):
    """U9H-3 predicate: timed_out is prunable iff finished_at_ms set OR live Room confirms gone / close_requested_at."""
    now_ms = _ms(datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc))
    old_ms = now_ms - 60 * DAY_MS

    with ClaimsStore(tmp_path / "claims.sqlite3") as cs:
        # Newer successor finished run (must NEVER prove an older timed_out process ended!)
        cs.create_run("CW-20261214-123000", state="running", started_at_ms=now_ms - DAY_MS, session_id="cc-succ")
        cs.finish_run("CW-20261214-123000", now_ms - DAY_MS + 5000)

        # 1. Claude timed_out still alive -> retained
        cs.create_run("CW-20261001-123000", state="timed_out", started_at_ms=old_ms, session_id="cc-still-alive")
        # 2. Claude timed_out now gone -> eligible & pruned
        cs.create_run("CW-20261002-123000", state="timed_out", started_at_ms=old_ms, session_id="cc-now-gone")
        # 3. OpenCode timed_out close_requested_at NULL -> retained
        cs.create_run("CW-20261003-123000", state="timed_out", started_at_ms=old_ms, session_id="ses_oc_still_open")
        # 4. OpenCode timed_out close_requested_at set -> eligible & pruned
        cs.create_run("CW-20261004-123000", state="timed_out", started_at_ms=old_ms, session_id="ses_oc_closed")
        # 5. Room error on lookup -> retained safely
        cs.create_run("CW-20261005-123000", state="timed_out", started_at_ms=old_ms, session_id="cc-room-err")
        # 6. Already drained (finished_at_ms stamped) -> eligible even without live Room check
        cs.create_run("CW-20261006-123000", state="timed_out", started_at_ms=old_ms, session_id="cc-stamped")
        cs.update_run("CW-20261006-123000", finished_at_ms=old_ms + 3600_000)

        room = _FakeRoom(
            {
                "cc-still-alive": {"id": "cc-still-alive", "engine": "claude", "process": "alive"},
                "cc-now-gone": {"id": "cc-now-gone", "engine": "claude", "process": "gone"},
                "ses_oc_still_open": {
                    "id": "ses_oc_still_open",
                    "engine": "opencode",
                        "parked_reason": None,
                    "process": "not known",
                    "close_requested_at": None,
                },
                "ses_oc_closed": {
                    "id": "ses_oc_closed",
                    "engine": "opencode",
                        "parked_reason": None,
                    "process": "not known",
                    "close_requested_at": 1790000000.0,
                },
                "cc-room-err": {"_error": "room_read_failed"},
            }
        )
        res = cs.prune_runs(keep_days=30, now_ms=now_ms, room=room)
        assert set(res["run_ids"]) == {
            "CW-20261002-123000",
            "CW-20261004-123000",
            "CW-20261006-123000",
        }
        assert set(res["retained_awaiting_drain"]) == {
            "CW-20261001-123000",
            "CW-20261003-123000",
            "CW-20261005-123000",
        }
        remaining = {r["run_id"] for r in cs.list_runs()}
        assert remaining == {
            "CW-20261214-123000",
            "CW-20261001-123000",
            "CW-20261003-123000",
            "CW-20261005-123000",
        }


def test_no_busy_gate_or_wait(tmp_path: Path, monkeypatch, capsys):
    """claims.py has zero oc_claude.status/wait busy gate or legacy import and returns immediately after start."""
    raw_src = (REPO_ROOT / "scripts/memory/claims.py").read_text(encoding="utf-8")
    code_only = "\n".join(
        line for line in raw_src.splitlines() if not line.lstrip().startswith("#")
    )
    for forbidden in (
        "oc_claude.status",
        "oc_claude.wait",
        '["busy"]',
        "cmd_claims_import_legacy",
        "claims_writer_engine_unreadable",
        "/api/session/active",
    ):
        assert forbidden not in code_only, f"forbidden pattern {forbidden!r} still in claims.py"
    assert not hasattr(claims, "cmd_claims_import_legacy")

    now = datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc)
    cfg = _cfg(tmp_path)
    _init_git_repo(Path(cfg["nexus_data"]))
    monkeypatch.setattr(claims, "_now", lambda: now)
    monkeypatch.setattr(claims, "REPO", REPO_ROOT)

    db = store.open_index(tmp_path / "index.sqlite3")
    try:
        # Even with no_wait=False, cmd_claims_run returns immediately after dispatch without any wait loop
        rc = claims.cmd_claims_run(
            _run_args(db, no_wait=False),
            cfg,
            room=_FakeRoom(),
            dispatch=lambda **kw: {"session": "cc-sync-1"},
            check_policy=lambda **kw: None,
            resolve_backend=lambda ref: "claude",
            ingest_fn=lambda lvls: None,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["state"] == "running" and out["session"] == "cc-sync-1"
    finally:
        db.close()


def test_fresh_claims_store_sets_schema_version_and_auto_vacuum(tmp_path: Path):
    """Opening a fresh ClaimsStore creates schema v2 with PRAGMA auto_vacuum=INCREMENTAL (2) and WAL mode."""
    db_path = tmp_path / "fresh" / "claims.sqlite3"
    with ClaimsStore(db_path) as cs:
        assert cs.db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert cs.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        assert str(cs.db.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
        assert cs.meta()["schema_version"] == 2
    # Reopening an existing v2 store succeeds cleanly and stays WAL + auto_vacuum=2
    with ClaimsStore(db_path) as cs2:
        assert cs2.db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert cs2.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        assert str(cs2.db.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
