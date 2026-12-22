"""Targeted contract tests for Destination 2 Unit 9 9b (Room-only views, records, cut ledger, window catalog)."""
from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import sys
import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


class _FakeRoom:
    """In-memory Room double over tmp_path / explicit test dicts (zero live store I/O)."""

    def __init__(
        self,
        *,
        programs: dict[str, dict] | None = None,
        sessions: list[dict] | None = None,
        seats: dict[str, dict] | None = None,
        reports: dict[str, list[dict]] | None = None,
        cards: dict[str, dict] | None = None,
        marks: list[dict] | None = None,
    ) -> None:
        self._programs = programs or {}
        self._sessions = {s["id"]: s for s in (sessions or [])}
        self._seats = seats or {}
        self._reports = reports or {}
        self._cards = cards or {}
        self._marks = marks or []
        self.store = self

    def close(self) -> None:
        return None

    def program(self, handle: str, *, live: bool = True) -> dict:
        del live
        row = self._programs.get(handle)
        if row is None:
            return {"ok": False, "code": "not_found", "message": f"missing {handle}",
                    "error": {"code": "not_found", "message": f"missing {handle}"}}
        return {"ok": True, "data": dict(row)}

    def program_kind(self, handle: str) -> dict:
        row = self._programs.get(handle)
        if row is None:
            return {"ok": False, "code": "no_program", "message": handle,
                    "error": {"code": "no_program", "message": handle}}
        if row.get("kind") is None:
            return {"ok": False, "code": "not_recorded", "message": handle,
                    "error": {"code": "not_recorded", "message": handle}}
        return {"ok": True, "data": {"program": handle, "kind": row["kind"]}}

    def programs(self, *, include_sealed: bool = False, running: bool = False, text=None, limit: int = 200, cursor=None) -> dict:
        del limit, cursor
        items = []
        for row in self._programs.values():
            if text is not None and not any(text.strip().casefold() in str(row.get(key) or "").casefold()
                                            for key in ("title", "id")):
                continue
            if not include_sealed and row.get("lifecycle") == "sealed":
                continue
            if running and row.get("shows") != "running":
                continue
            items.append(dict(row))
        return {"ok": True, "items": items, "has_more": False}

    def running_sessions(self, *, engine=None, role=None, program=None, socket=None) -> dict:
        items = []
        for s in self._sessions.values():
            if engine and s.get("engine") != engine:
                continue
            if role and s.get("role") != role:
                continue
            if program and s.get("program") != program:
                continue
            if socket and s.get("socket") != socket:
                continue
            items.append(dict(s))
        return {"ok": True, "items": items, "has_more": False}

    def sessions_born(self, since: float, until: float, *, role=None, engine=None, limit: int = 500, cursor=None) -> dict:
        del since, until, limit, cursor
        return {"ok": True, "items": [dict(s) for s in self._sessions.values()
                                     if (role is None or s.get("role") == role)
                                     and (engine is None or s.get("engine") == engine)], "has_more": False}

    def session(self, sid: str, *, live: bool = True) -> dict:
        del live
        row = self._sessions.get(sid)
        if row is None:
            return {"ok": False, "code": "not_found", "message": sid,
                    "error": {"code": "not_found", "message": sid}}
        return {"ok": True, "data": dict(row)}

    def seat(self, name: str) -> dict:
        row = self._seats.get(name)
        if row is None:
            return {"ok": True, "data": {"seat": name, "status": "no_holder", "holder": None}}
        return {"ok": True, "data": dict(row)}

    def seat_holders(self, *, prefix=None) -> dict:
        items = [
            dict(v)
            for k, v in self._seats.items()
            if v.get("status") == "held" and (prefix is None or k.startswith(prefix))
        ]
        return {"ok": True, "items": items}

    def reports(self, *, program=None, home_program=None, include_also: bool = False,
                include_briefs: bool = False, limit: int = 20) -> dict:
        del include_also, include_briefs, limit
        target = home_program or program
        return {"ok": True, "items": [dict(r) for r in self._reports.get(target or "", [])]}

    def owed(self, *, program=None, state=None, actor=None, limit: int = 20) -> dict:
        del program, state, actor, limit
        return {"ok": True, "items": []}

    def card(self, handle: str) -> dict:
        row = self._cards.get(handle)
        if row is None:
            return {"ok": False, "code": "not_found", "message": handle,
                    "error": {"code": "not_found", "message": handle}}
        return {"ok": True, "data": dict(row)}

    def marks(self, *, kind=None, subject_prefix=None, limit: int = 200, cursor=None) -> dict:
        del limit, cursor
        items = [dict(m) for m in self._marks
                 if (kind is None or m.get("kind") == kind)
                 and (subject_prefix is None or m["subject"].startswith(subject_prefix))]
        return {"ok": True, "items": items, "has_more": False}


def test_program_rows_from_room() -> None:
    import oc_view_now

    store, room, now, ids = _seed_card_owner_world()
    try:
        win = oc_view_now.window_inventory(0.0, room=room)
        rows = {row.handle: row for row in oc_view_now.program_rows(win, room=room) if row.kind == "program"}
        assert set(rows) == {ids["p1"], ids["p2"], ids["p3"]}
        for handle, row in rows.items():
            assert row.title == room.program(handle, live=False)["data"]["title"]
            assert row.program_kind == room.program(handle, live=False)["data"]["kind"]
        assert rows[ids["p1"]].group == "needs_you"
        assert rows[ids["p2"]].group == "finished"
    finally:
        store.close()


def test_running_list_matches_design_2_3() -> None:
    import oc_running

    sessions = [
        {"id": "s_run", "engine": "claude", "role": "worker", "program": "[ap:AAA111]", "shows": "running", "label": "Worker A"},
        {"id": "s_open", "engine": "antigravity", "role": "conductor", "program": "[ap:AAA111]", "shows": "prompt open", "label": "Cond B"},
        {"id": "s_wait", "engine": "opencode", "role": "helper", "program": "[ap:AAA111]", "shows": "waiting (requires action)", "label": "Helper C"},
    ]
    rendered = oc_running.render_running(sessions)
    assert "RUNNING · 1 running · 2 prompt-open/waiting" in rendered
    assert "prompt open" in rendered
    assert "waiting (requires action)" in rendered


def test_no_host_store_read() -> None:
    c3_files = [
        "oc_view.py",
        "oc_view_now.py",
        "oc_view_sources.py",
        "oc_view_summary.py",
        "oc_view_reports.py",
        "oc_view_usage.py",
        "oc_view_cache.py",
        "oc_view_story.py",
        "oc_view_answer.py",
        "oc_view_find.py",
        "oc_view_research.py",
        "oc_view_run.py",
    ]
    forbidden = ("host.sqlite3", "opencode.db", "session_card", "seat_turn", "oc_meta", "oc_binding", "oc_seal_ledger")
    for name in c3_files:
        text = (SCRIPTS / name).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{name} must not reference {token}"


def test_program_records_ignores_interface_sessions() -> None:
    import oc_view

    stale_note = """```yaml
program_interface:
  seed:
    skyview: "[ap:STALE1]"
  sessions:
    - number: 99
      briefs: ["[ap:STALE2]"]
quick_state:
  state: stale_running
```"""
    room = _FakeRoom(
        programs={
            "[ap:BBB222]": {
                "id": "[ap:BBB222]",
                "kind": "full",
                "lifecycle": "open",
                "shows": "running",
                "skyview": "[ap:LIVE01]",
                "brief": "[ap:LIVE02]",
            }
        }
    )
    line = oc_view.program_records(stale_note, program="[ap:BBB222]", room=room)
    assert "SkyView [ap:LIVE01]" in line
    assert "Brief [ap:LIVE02]" in line
    assert "STALE1" not in line
    assert "STALE2" not in line
    assert "stale_running" not in line


def test_records_skyview_from_room_program() -> None:
    import oc_view

    room = _FakeRoom(
        programs={
            "[ap:CCC333]": {
                "id": "[ap:CCC333]",
                "kind": "quick",
                "lifecycle": "open",
                "shows": "idle",
                "skyview": None,
                "brief": None,
            }
        }
    )
    line = oc_view.program_records(program="[ap:CCC333]", room=room)
    assert "SkyView not recorded" in line
    assert "Brief not recorded" in line


def test_oc_human_and_view_find_no_prog_root_scan() -> None:
    import oc_human
    import oc_view_find

    assert not hasattr(oc_human, "programs_from_preview")
    assert not hasattr(oc_view_find, "parse_roots")
    assert not hasattr(oc_view_find, "read_roots")
    assert not hasattr(oc_view_find, "cached_roots")
    assert not hasattr(oc_view_find, "parse_results")
    assert not hasattr(oc_view_find, "read_results")
    assert not hasattr(oc_view_find, "cached_results")

    room = _FakeRoom(
        programs={
            "[ap:DDD444]": {
                "id": "[ap:DDD444]",
                "title": "Delta Program",
                "kind": "full",
                "lifecycle": "open",
                "shows": "idle",
                "started_at": 1_700_000_000.0,
            }
        }
    )
    progs, cards, starred = oc_view_find.room_programs(room=room)
    assert "DDD444" in progs
    assert progs["DDD444"]["title"] == "Delta Program"
    assert cards == {}
    assert starred == set()


def test_view_story_earlier_records_from_cut_ledger(monkeypatch) -> None:
    import asyncio
    import json
    import oc_archive_cut
    import oc_view_story

    assert not hasattr(oc_view_story, "_typed_root_earlier_records")
    assert not hasattr(oc_view_story, "_legacy_root_note_earlier_handles")
    assert not hasattr(oc_view_story, "_legacy_sibling_matches_earlier")

    root_row = {"id": "00000000-0000-4000-8000-000000000001", "ap_id": "[ap:EEE555]"}

    class _FakeWF:
        async def call(self, family, verb, params):
            assert (family, verb) == ("node", "scry")
            assert params["root_handle"] == "[ap:CUT001]"
            return json.dumps({
                "root": {
                    "id": "00000000-0000-4000-8000-000000000900",
                    "name": "[ap:CUT001] 📦 Earlier record · Wave 1",
                    "note": "Cut archive.",
                    "parent_id": None,
                },
                "children": [],
                "node_count": 1,
                "export_root_children_status": "complete",
                "archive_warning": "⚠️ ARCHIVED NODE",
            })

    fake_events = [
        {"event": "cut", "program": "[ap:EEE555]", "root": root_row["id"], "dock": "[ap:CUT001]", "label": "Wave 1"},
        {"event": "repair", "program": "[ap:EEE555]", "dock": "[ap:CUT001]", "detail": "repaired dock link"},
        {"event": "delete", "program": "[ap:EEE555]", "dock": "[ap:CUT001]", "archive": "cut-1.json"},
    ]
    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda path=None: fake_events)
    rows, records, notes, missing = asyncio.run(
        oc_view_story._cut_ledger_earlier_records(_FakeWF(), root_row)
    )
    assert len(rows) == 1
    assert len(records) == 1
    assert records[0]["handle"] == "[ap:CUT001]"
    assert records[0]["archiveFile"] == "cut-1.json"
    assert any("repair" in n for n in notes)
    assert missing == []

    # Torn-tail or malformed ledger surfaces visibly as a note without silently dropping cuts.
    def _boom(path=None):
        raise oc_archive_cut.LedgerMalformedError("ledger_malformed", "bad json")

    monkeypatch.setattr(oc_archive_cut, "ledger_read", _boom)
    rows2, records2, notes2, missing2 = asyncio.run(
        oc_view_story._cut_ledger_earlier_records(_FakeWF(), root_row)
    )
    assert rows2 == [] and records2 == []
    assert any("ledger_malformed" in n for n in notes2)
    assert any("ledger_malformed" in m["reason"] for m in missing2)


def test_answer_window_from_catalog_no_1m(monkeypatch) -> None:
    import allocator_providers
    import oc_view_answer
    import oc_view_cache

    assert not hasattr(oc_view_cache, "ANSWER_WINDOW_TOKENS")
    assert not hasattr(oc_view_answer, "agent_window")

    monkeypatch.setattr(
        allocator_providers,
        "model_entry",
        lambda model_id, path=None: {"window": 400_000} if model_id == "claude-opus-5-5" else None,
    )
    assert oc_view_answer.model_window("claude-opus-5-5") == 400_000
    assert oc_view_answer.seat_target(400_000, 150_000) == pytest.approx(300_000 / 400_000)

    with pytest.raises(oc_view_answer.AnswerError) as exc:
        oc_view_answer.model_window("undeclared-model-x")
    assert exc.value.code == "model_window_not_declared"

    with pytest.raises(oc_view_answer.AnswerError) as exc2:
        oc_view_answer.seat_target(None, 150_000)  # type: ignore[arg-type]
    assert exc2.value.code == "model_window_not_declared"


def test_one_workflowy_endpoint_reader(monkeypatch, tmp_path: Path) -> None:
    import oc_view

    src = (SCRIPTS / "oc_view.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    func_names = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for retired in ("_token_candidates", "_token", "_dial_host", "_mcp_url"):
        assert retired not in func_names
    assert "WORKFLOWY_BROKER_TOKEN" not in src
    assert "WORKFLOWY_MCP_URL" not in src
    assert "WORKFLOWY_MCP_HTTP_DIAL_HOST" not in src

    seen_paths: list[object] = []

    def fake_endpoint(config_path=None):
        seen_paths.append(config_path)
        return ("http://127.0.0.1:9999/mcp", "tok-test")

    monkeypatch.setattr(oc_view, "_workflowy_endpoint", fake_endpoint)
    cfg = tmp_path / "opencode.json"
    client = oc_view.WorkflowyHTTP(config_path=cfg)
    assert client._config_path == cfg
    assert oc_view._workflowy_endpoint(cfg) == ("http://127.0.0.1:9999/mcp", "tok-test")
    assert seen_paths == [cfg]


def test_prune_runs_by_finished_at_and_cancelled_find(tmp_path: Path, capsys) -> None:
    import oc_view_find

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir(parents=True)
    # 3 dated finished runs + 1 undated finished run + 1 active searching run
    (runs_dir / "find-000001.json").write_text(
        json.dumps({"runId": "find-000001", "state": "ready", "finishedAt": 100.0}),
        encoding="utf-8",
    )
    (runs_dir / "find-000002.json").write_text(
        json.dumps({"runId": "find-000002", "state": "failed", "finishedAt": 200.0}),
        encoding="utf-8",
    )
    (runs_dir / "find-000003.json").write_text(
        json.dumps({"runId": "find-000003", "state": "cancelled", "finishedAt": 300.0}),
        encoding="utf-8",
    )
    (runs_dir / "find-000004.json").write_text(
        json.dumps({"runId": "find-000004", "state": "ready", "finishedAt": None}),
        encoding="utf-8",
    )
    (runs_dir / "find-000005.json").write_text(
        json.dumps({"runId": "find-000005", "state": "searching", "finishedAt": None}),
        encoding="utf-8",
    )
    out = oc_view_find.prune_runs(state_dir=tmp_path, keep=2)
    assert out["removed"] == ["find-000001"]
    assert out["unrecorded"] == ["find-000004"]
    assert not (runs_dir / "find-000001.json").exists()
    assert (runs_dir / "find-000002.json").exists()
    assert (runs_dir / "find-000003.json").exists()
    assert (runs_dir / "find-000004.json").exists()  # unrecorded finishedAt never removed
    assert (runs_dir / "find-000005.json").exists()  # non-terminal never removed

    rc = oc_view_find.finish({"runId": "find-000003", "question": "q", "state": "cancelled", "error": "user_cancelled"})
    assert rc == 1
    assert "cancelled: user_cancelled" in capsys.readouterr().out


# ------------------------------------------------------------------ SN94ZF Stage 2: real Room card-owner contracts


def _seed_card_owner_world():
    """Seed a real in-memory engine Store + Room with CardsStore, ReportsStore, and MarkStore (zero _FakeRoom)."""
    from engine.mark.schema import ensure as mark_schema_ensure
    from engine.mark.store import MarkStore
    from engine.prog.cards import CardsStore
    from engine.prog.reports import ReportsStore
    from engine.purge.schema import ensure as purge_schema_ensure
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store

    now = 1_800_000_000.0
    p1, p2, p3 = "[ap:HALT01]", "[ap:DONE02]", "[ap:STAR03]"
    r1, r2, r3 = "[ap:RPT001]", "[ap:RPT002]", "[ap:RPT003]"
    s1, s2, s3 = "ses_cond_halt01", "ses_cond_done02", "ses_cond_star03"

    store = Store.memory()
    state_schema.ensure(store)
    purge_schema_ensure(store)
    cards = CardsStore(store, clock=lambda: now)
    reports = ReportsStore(store, clock=lambda: now)
    mark_schema_ensure(store)
    marks = MarkStore(store, clock=lambda: now)

    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle) VALUES (?, 'full', ?, ?, 'open')",
            (p1, "Card Owner Repair", now - 7200),
        )
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle) VALUES (?, 'quick', ?, ?, 'open')",
            (p2, "Completed Report Program", now - 9000),
        )
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle) VALUES (?, 'full', ?, ?, 'open')",
            (p3, "Starred Beyond Program", now - 200_000),
        )
        tx.execute(
            "INSERT INTO sessions(id, engine, program, role, seat, seat_number, holds_seat, covered_seq, "
            "stop_kind, stopped_at, started_at, close_on_done, label) "
            "VALUES (?, 'opencode', ?, 'conductor', ?, 1, 1, 0, 'halted', ?, ?, 0, 'Conductor -001')",
            (s1, p1, f"program:{p1}", now - 100, now - 3600),
        )
        tx.execute(
            "INSERT INTO sessions(id, engine, program, role, seat, seat_number, holds_seat, covered_seq, "
            "stop_kind, stopped_at, started_at, close_on_done, label) "
            "VALUES (?, 'opencode', ?, 'conductor', ?, 2, 1, 0, 'done', ?, ?, 0, 'Conductor -002')",
            (s2, p2, f"program:{p2}", now - 500, now - 8000),
        )
        tx.execute(
            "INSERT INTO sessions(id, engine, program, role, seat, seat_number, holds_seat, covered_seq, "
            "stop_kind, stopped_at, started_at, close_on_done, label) "
            "VALUES (?, 'opencode', ?, 'conductor', ?, 3, 1, 0, 'halted', ?, ?, 0, 'Conductor -003')",
            (s3, p3, f"program:{p3}", now - 190_000, now - 199_000),
        )
        tx.execute("UPDATE sessions SET live_state='running', last_activity_at=COALESCE(stopped_at, started_at)")

    reports.open_report(
        r1,
        caller=s1,
        title="Card Owner Report",
        home_program=p1,
        state="writing",
        report_kind="program",
        repository="nexus-data",
        artifact_path="programs/2026/12/18--HALT01--card-owner-repair/artifacts/RPT001/index.html",
        now=now - 1500,
    )
    reports.land_report(
        r1,
        caller=s1,
        artifact_path="programs/2026/12/18--HALT01--card-owner-repair/artifacts/RPT001/index.html",
        html_sha256="a" * 64,
        now=now - 1200,
    )
    cards.commit_card(
        p1,
        caller=s1,
        purpose_text="Use ProgramCards as the one card owner.",
        purpose_at=now - 5000,
        purpose_by="Manager-Session-442",
        purpose_rev=2,
        purpose_why="steered",
        progress_text="Stage 2 ready for implementation.",
        progress_at=now - 2000,
        progress_by="Conductor -001",
        result_state="halted",
        result_text="Waiting on Dan's decision.",
        result_at=now - 1000,
        result_by="Conductor -001",
        owed_puts=[
            {
                "owed_id": "o-open",
                "action_kind": "decision",
                "text": "Approve single owner",
                "owners": ["dan"],
                "state": "open",
                "urgency": "immediate",
            },
            {
                "owed_id": "o-done",
                "action_kind": "review",
                "text": "Already completed review",
                "owners": ["manager"],
                "state": "done",
                "urgency": "batch",
            },
            {
                "owed_id": "o-withdrawn",
                "action_kind": "decision",
                "text": "Retired withdrawn question",
                "owners": ["dan", "manager"],
                "state": "withdrawn",
                "urgency": "batch",
            },
        ],
        updated_at=now - 1000,
    )

    reports.open_report(
        r2,
        caller=s2,
        title="Shipped Quick Report",
        home_program=p2,
        state="writing",
        report_kind="program",
        repository="nexus-data",
        artifact_path="programs/2026/12/quick/18--DONE02--completed/artifacts/RPT002/index.html",
        now=now - 900,
    )
    reports.land_report(
        r2,
        caller=s2,
        artifact_path="programs/2026/12/quick/18--DONE02--completed/artifacts/RPT002/index.html",
        html_sha256="b" * 64,
        now=now - 700,
    )
    reports.open_report(
        r3,
        caller=s2,
        title="Follow-up Draft Report",
        home_program=p2,
        state="writing",
        report_kind="program",
        repository="nexus-data",
        artifact_path="reports/programs/DONE02--completed/202612/RPT003/index.html",
        brief_text="Drafting follow-up notes.",
        now=now - 650,
    )
    cards.commit_card(
        p2,
        caller=s2,
        purpose_text="Ship the verified quick change.",
        purpose_at=now - 8500,
        purpose_by="Manager-Session-442",
        purpose_rev=1,
        purpose_why="initial",
        progress_text="100% · done — All checks green.",
        progress_at=now - 600,
        progress_by="Conductor -002",
        result_state="done",
        result_text="All checks green.",
        result_report_ap=r2,
        result_at=now - 600,
        result_by="Conductor -002",
        owed_puts=[
            {
                "owed_id": "o-mgr",
                "action_kind": "action",
                "text": "Restart Manager App",
                "owners": ["manager"],
                "state": "open",
                "urgency": "immediate",
            },
            {
                "owed_id": "o-closed",
                "action_kind": "review",
                "text": "Old withdrawn item",
                "owners": ["dan"],
                "state": "withdrawn",
                "urgency": "batch",
            },
        ],
        updated_at=now - 600,
    )

    cards.commit_card(
        p3,
        caller=s3,
        purpose_text="Starred program outside the window.",
        purpose_at=now - 198_000,
        purpose_by="Manager-Session-440",
        purpose_rev=1,
        purpose_why="initial",
        result_state="halted",
        result_text="Needs Dan's reply.",
        result_at=now - 190_000,
        result_by="Conductor -003",
        owed_puts=[
            {
                "owed_id": "o-star-open",
                "action_kind": "decision",
                "text": "Reply to starred halt",
                "owners": ["dan"],
                "state": "open",
                "urgency": "immediate",
            },
            {
                "owed_id": "o-star-done",
                "action_kind": "review",
                "text": "Closed starred review",
                "owners": ["manager"],
                "state": "done",
                "urgency": "batch",
            },
        ],
        updated_at=now - 190_000,
    )
    marks.set_mark(f"program:{p3}", "star", value="1")

    room = Room.over(store, clock=lambda: now)
    return store, room, now, {"p1": p1, "p2": p2, "p3": p3, "r1": r1, "r2": r2, "r3": r3, "s1": s1, "s2": s2, "s3": s3}


def _window_for_real_room(room, now, handles):
    import oc_view_now

    sessions = [
        {
            "id": sid,
            "engine": "opencode",
            "role": "conductor",
            "program": prog,
            "time": {"created": (now - 3600) * 1000, "updated": (now - 100) * 1000},
            "metadata": {"program": prog, "role": "conductor"},
        }
        for prog, sid in handles
    ]
    return oc_view_now.Window(
        sessions=sessions,
        status={sid: "idle" for _, sid in handles},
        status_ok=True,
        room={"room": room, "active": set()},
    )


def test_card_owner_program_block_renders_via_program_cards_without_list_crash() -> None:
    import oc_view_now
    import phone_links_server
    import program_cards

    store, room, now, ids = _seed_card_owner_world()
    try:
        win = _window_for_real_room(room, now, [(ids["p1"], ids["s1"]), (ids["p2"], ids["s2"])])
        rows = oc_view_now.program_rows(win, now_ms=now * 1000, room=room)
        by_handle = {r.handle: r for r in rows if r.kind == "program"}
        empty_detail = oc_view_now.ProgramDetail(None, [], [], 0, None)

        p1_block = "\n".join(oc_view_now.program_block(by_handle[ids["p1"]], win, now_ms=now * 1000, detail=empty_detail))
        expected_p1_note = program_cards.render_note(program_cards.ProgramCards(clock=lambda: now).load(ids["p1"], room=room))
        assert expected_p1_note in p1_block
        assert phone_links_server.address("RPT001") in p1_block
        assert "- Dan: Approve single owner" in p1_block
        assert "Already completed review" not in p1_block
        assert "Retired withdrawn question" not in p1_block
        assert "owed_id" not in p1_block

        p2_block = "\n".join(oc_view_now.program_block(by_handle[ids["p2"]], win, now_ms=now * 1000, detail=empty_detail))
        expected_p2_note = program_cards.render_note(program_cards.ProgramCards(clock=lambda: now).load(ids["p2"], room=room))
        assert expected_p2_note in p2_block
        assert "HTML report → Shipped Quick Report · [ap:RPT002]" in p2_block
        assert "Follow-up Draft Report · [ap:RPT003] · being written since" in p2_block
        assert "- Manager: Restart Manager App" in p2_block
        assert "Old withdrawn item" not in p2_block

        p1_compact = "\n".join(
            oc_view_now.program_block(by_handle[ids["p1"]], win, now_ms=now * 1000, detail=empty_detail, compact=True)
        )
        assert "📇 Purpose: Use ProgramCards as the one card owner." in p1_compact
        assert "📇 Progress (" in p1_compact and "Stage 2 ready for implementation." in p1_compact
        assert "📇 Result · halted: Waiting on Dan's decision." in p1_compact
        assert "📇 Owed: Dan: Approve single owner" in p1_compact
        assert "Already completed review" not in p1_compact
        assert "Retired withdrawn question" not in p1_compact
    finally:
        store.close()


def test_card_owner_card_wire_classification_and_row_line() -> None:
    import oc_view_now

    store, room, now, ids = _seed_card_owner_world()
    try:
        win = _window_for_real_room(room, now, [(ids["p1"], ids["s1"]), (ids["p2"], ids["s2"])])
        rows = oc_view_now.program_rows(win, now_ms=now * 1000, room=room)
        by_handle = {r.handle: r for r in rows if r.kind == "program"}

        row1 = by_handle[ids["p1"]]
        row2 = by_handle[ids["p2"]]
        wire1 = oc_view_now.card_wire(row1.card)
        assert wire1 is not None
        assert wire1["purpose"]["text"] == "Use ProgramCards as the one card owner."
        assert wire1["progress"]["text"] == "Stage 2 ready for implementation."
        assert wire1["result"]["text"] == "Waiting on Dan's decision."
        assert wire1["result"]["state"] == "halted"
        assert wire1["resumedAt"] is None
        assert [i["owed_id"] for i in wire1["owed"]["items"]] == ["o-open"]

        assert row1.group == "needs_you"
        assert row1.reason == "halted"
        assert [i["owed_id"] for i in row1.owed] == ["o-open"]

        assert row2.group == "finished"
        assert [i["owed_id"] for i in row2.owed] == ["o-mgr"]

        line1 = oc_view_now.row_line(row1, win.status, now * 1000)
        assert "Dan: Approve single owner" in line1
        assert "(+2)" not in line1

        line2 = oc_view_now.row_line(row2, win.status, now * 1000)
        assert " · done · " in line2
        assert "owed: Manager: Restart Manager App" in line2
        assert "Old withdrawn item" not in line2
        assert "(+1)" not in line2
    finally:
        store.close()


def test_card_owner_find_room_programs_index_and_line() -> None:
    import oc_view_find

    store, room, _now, _ids = _seed_card_owner_world()
    try:
        progs, cards, starred = oc_view_find.room_programs(room=room)
        assert "HALT01" in progs and "HALT01" in cards
        assert "STAR03" in starred
        entries = oc_view_find.program_index({}, cards, {}, progs, starred=starred)
        by_core = {e["core"]: e for e in entries}

        e1 = by_core["HALT01"]
        assert e1["card"] is True
        assert e1["purpose"] == "Use ProgramCards as the one card owner."
        assert e1["result"] == "Waiting on Dan's decision."
        assert "halted" in e1["state"]
        assert [i["owed_id"] for i in e1["owed"]] == ["o-open"]

        line1 = oc_view_find.index_line(e1)
        assert "‖ Purpose: Use ProgramCards as the one card owner." in line1
        assert "‖ Result: Waiting on Dan's decision." in line1
        assert "‖ Owed: Dan: Approve single owner" in line1
        assert "Already completed review" not in line1
        assert "Retired withdrawn question" not in line1
        assert "(+2)" not in line1
    finally:
        store.close()


def test_card_owner_story_card_frame_and_run_purpose_hash() -> None:
    import hashlib
    import oc_view_now
    import oc_view_run
    import oc_view_story

    store, room, now, ids = _seed_card_owner_world()
    try:
        win = _window_for_real_room(room, now, [(ids["p1"], ids["s1"])])
        rows = oc_view_now.program_rows(win, now_ms=now * 1000, room=room)
        row1 = next(r for r in rows if r.handle == ids["p1"])

        frame = oc_view_story.card_frame(row1.card)
        assert "### Card Purpose" in frame
        assert "Use ProgramCards as the one card owner." in frame
        assert "### Card Result/Owed (dated snapshot)" in frame
        assert "Waiting on Dan's decision." in frame
        assert "- Dan: Approve single owner" in frame
        assert "owed_id" not in frame
        assert "Already completed review" not in frame
        assert "Retired withdrawn question" not in frame

        expected_hash = hashlib.sha256("Use ProgramCards as the one card owner.".encode("utf-8")).hexdigest()
        assert oc_view_run._purpose(row1.card) == expected_hash

        # When all Owed items are closed/withdrawn, card_frame renders `none` under Owed.
        closed_only = {
            **row1.card,
            "owed": {
                "at": now,
                "by": None,
                "items": [i for i in row1.card["owed"]["items"] if i["state"] != "open"],
            },
        }
        closed_frame = oc_view_story.card_frame(closed_only, ("owed",))
        assert "\nnone" in closed_frame
        assert "Already completed review" not in closed_frame
        assert "Retired withdrawn question" not in closed_frame
    finally:
        store.close()


def test_card_owner_other_view_sites_and_deletion_contract(monkeypatch) -> None:
    import inspect
    import oc_view_find
    import oc_view_now

    store, room, now, ids = _seed_card_owner_world()
    try:
        win = _window_for_real_room(room, now, [(ids["p1"], ids["s1"])])
        rows = oc_view_now.program_rows(win, now_ms=now * 1000, room=room)

        # starred_beyond classifies P3 via ProgramCards().load() -> needs_you.
        beyond = oc_view_now.starred_beyond(rows, room=room)
        assert ids["p3"] in beyond

        # _named_row loads canonical card and open-only Owed for a program outside the window.
        named = oc_view_now._named_row(ids["p3"], room=room)
        assert named.group == "needs_you"
        assert named.card is not None and named.card["purpose"]["text"] == "Starred program outside the window."
        assert [i["owed_id"] for i in named.owed] == ["o-star-open"]

        # history_rows loads canonical card and open-only Owed for a trimmed History program.
        fake_history = {
            "STAR03": {
                "title": "Starred Beyond Program",
                "first": (now - 1000) * 1000,
                "last": (now - 50) * 1000,
                "conversations": 2,
                "trimmed": 2,
            }
        }
        monkeypatch.setattr(oc_view_find, "read_history", lambda: (fake_history, None))
        with_hist = oc_view_now.history_rows(rows, (now - 500) * 1000, win, room=room)
        hist_row = next(r for r in with_hist if r.handle == ids["p3"])
        assert hist_row.group == "needs_you"
        assert hist_row.card is not None and hist_row.card["purpose"]["text"] == "Starred program outside the window."
        assert [i["owed_id"] for i in hist_row.owed] == ["o-star-open"]

        # Deletion test: private raw card reader, duplicate renderers, unused cards= scaffolding, retired resumed_at.
        assert not hasattr(oc_view_now, "_room_card")
        assert not hasattr(oc_view_now, "_report_line")
        assert not hasattr(oc_view_now, "_owed_line")
        assert not hasattr(oc_view_find, "_owed_line")
        for fn in (
            oc_view_now.program_rows,
            oc_view_now.complete_rows,
            oc_view_now.starred_beyond,
            oc_view_now._named_row,
            oc_view_now.history_rows,
        ):
            assert "cards" not in inspect.signature(fn).parameters
        now_src = (SCRIPTS / "oc_view_now.py").read_text(encoding="utf-8")
        assert "resumed_at" not in now_src
        assert "stale_result" not in now_src
    finally:
        store.close()


def test_historical_cards_without_program_rows_across_view_routes_over_real_room(monkeypatch, tmp_path: Path) -> None:
    """Real Store/Room regressions for bare view (starred_beyond), named view + fill_kinds, program_rows, and history_rows."""
    import inspect
    import oc_view_find
    import oc_view_now
    import program_cards
    from engine.mark.schema import ensure as ensure_mark_schema
    from engine.mark.store import MarkStore
    from engine.prog.cards import CardsStore
    from engine.prog.reports import ensure as ensure_reports_schema
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store

    now = 1_800_000_000.0
    store = Store.open(tmp_path / "view_orphans.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.purge import ensure as ensure_purge
    ensure_purge(store)
    ensure_mark_schema(store)
    cards = CardsStore(store, clock=lambda: now)
    ensure_reports_schema(store)
    marks = MarkStore(store, clock=lambda: now)

    live_p = "[ap:LIVE01]"
    nokind_p = "[ap:NOKIND]"
    done_orph = "[ap:H2RING]"
    halt_orph = "[ap:ORPHLT]"
    null_orph = "[ap:2PBCVN]"

    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, title, lifecycle, paused_until, pause_why, pause_ref, started_at) "
                "VALUES (?, 'full', 'Live Paused Program', 'open', 'forever', 'Dan asked', '[ap:WORD01]', ?)",
                (live_p, now - 5000),
            )
            tx.execute(
                "INSERT INTO programs(id, kind, title, lifecycle, started_at) "
                "VALUES (?, NULL, 'Unrecorded Kind Program', NULL, ?)",
                (nokind_p, now - 4000),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, program, role, seat, seat_number, holds_seat, covered_seq, "
                "started_at, close_on_done, label) "
                "VALUES ('ses_live01', 'opencode', ?, 'conductor', ?, 1, 1, 0, ?, 0, 'Conductor -001')",
                (live_p, f"program:{live_p}", now - 4500),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, seat, seat_number, holds_seat, covered_seq, started_at, close_on_done) "
                "VALUES ('ses_view_prim', 'opencode', 'manager', 'role:primary', 1, 1, 0, ?, 0)",
                (now - 5000,),
            )

        prim_env = {"OPENCODE_SESSION_ID": "ses_view_prim"}
        cards.upsert_card(
            live_p,
            caller="ses_view_prim",
            env=prim_env,
            purpose_text="Current live program.",
            purpose_at=now - 4500,
            purpose_by="Manager-Session-442",
            purpose_rev=1,
            purpose_why="initial",
            progress_text="50% · running",
            progress_at=now - 1000,
            progress_by="Conductor -001",
            updated_at=now - 1000,
        )
        cards.upsert_card(
            nokind_p,
            caller="ses_view_prim",
            env=prim_env,
            purpose_text="Program with kind not recorded.",
            purpose_at=now - 3500,
            purpose_by="Manager-Session-442",
            purpose_rev=1,
            purpose_why="initial",
            result_state="done",
            result_text="Done without kind.",
            result_at=now - 3000,
            result_by="Conductor -001",
            updated_at=now - 3000,
        )
        cards.upsert_card(
            done_orph,
            caller="ses_view_prim",
            env=prim_env,
            purpose_text="Historical done card.",
            purpose_at=now - 200_000,
            purpose_by="Manager-Session-300",
            purpose_rev=1,
            purpose_why="initial",
            result_state="done",
            result_text="Historical done result.",
            result_at=now - 190_000,
            result_by="Conductor -001",
            updated_at=now - 190_000,
        )
        cards.upsert_card(
            halt_orph,
            caller="ses_view_prim",
            env=prim_env,
            purpose_text="Historical halted card.",
            purpose_at=now - 200_000,
            purpose_by="Manager-Session-301",
            purpose_rev=1,
            purpose_why="initial",
            result_state="halted",
            result_text="Historical halt needs Dan.",
            result_at=now - 180_000,
            result_by="Conductor -002",
            updated_at=now - 180_000,
        )
        cards.upsert_card(
            null_orph,
            caller="ses_view_prim",
            env=prim_env,
            purpose_text="Historical null-result card.",
            purpose_at=now - 210_000,
            purpose_by="Manager-Session-302",
            purpose_rev=1,
            purpose_why="initial",
            result_state=None,
            updated_at=now - 210_000,
        )
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_owed VALUES (?, 'migrated-h2', 'action', 'Check historical result', 'open', 'batch', NULL, 1, ?, ?)",
                (done_orph, now - 190_000, now - 190_000),
            )
            tx.execute("INSERT INTO prog_owed_owners VALUES (?, 'migrated-h2', 'dan')", (done_orph,))
            tx.execute(
                "INSERT INTO prog_owed VALUES (?, 'migrated-hl', 'decision', 'Answer historical halt', 'open', 'immediate', NULL, 1, ?, ?)",
                (halt_orph, now - 180_000, now - 180_000),
            )
            tx.execute("INSERT INTO prog_owed_owners VALUES (?, 'migrated-hl', 'dan')", (halt_orph,))

        marks.set_mark(f"program:{done_orph}", "star", value="1")
        marks.set_mark(f"program:{halt_orph}", "star", value="1")
        marks.set_mark(f"program:{null_orph}", "star", value="1")

        room = Room.over(store, clock=lambda: now)

        # 1. Bare view starred_beyond succeeds over all orphan stars; includes only halted orphan.
        beyond = oc_view_now.starred_beyond([], room=room)
        assert beyond == [halt_orph]

        # 2. Named view + fill_kinds over orphan done, orphan null-result, and unrecorded-kind live program.
        row_done = oc_view_now._named_row(done_orph, room=room)
        oc_view_now.fill_kinds([row_done], room=room)
        assert row_done.program_kind is None
        assert row_done.group == "finished"
        assert row_done.reason == "done · no session observed"
        assert row_done.sealed is False
        assert row_done.card is not None
        assert row_done.card["program_row_present"] is False
        assert row_done.card["shows"] is None
        assert row_done.card["title"] is None
        assert row_done.card["pause_line"] is None
        assert [i["owed_id"] for i in row_done.owed] == ["migrated-h2"]

        row_null = oc_view_now._named_row(null_orph, room=room)
        oc_view_now.fill_kinds([row_null], room=room)
        assert row_null.program_kind is None
        assert row_null.group == "finished"
        assert row_null.reason == "no program row · no session observed"
        assert "idle" not in row_null.reason
        assert row_null.sealed is False
        assert row_null.card is not None and row_null.card["program_row_present"] is False

        row_nokind = oc_view_now._named_row(nokind_p, room=room)
        oc_view_now.fill_kinds([row_nokind], room=room)
        assert row_nokind.program_kind is None
        assert row_nokind.card is not None and row_nokind.card["program_row_present"] is True

        # 3. program_rows reuses verified program row and handles an orphan session handle cleanly.
        win = _window_for_real_room(room, now, [(live_p, "ses_live01"), (null_orph, "ses_orph01")])
        prog_rows = oc_view_now.program_rows(win, now_ms=now * 1000, room=room)
        by_h = {r.handle: r for r in prog_rows if r.kind == "program"}
        assert by_h[live_p].card["program_row_present"] is True
        assert by_h[live_p].card["shows"] == "paused"
        assert by_h[live_p].card["pause_line"].startswith("Paused · until forever")
        assert by_h[null_orph].card["program_row_present"] is False
        assert by_h[null_orph].group == "finished"
        assert by_h[null_orph].reason == "no program row"

        # 4. history_rows uses roots.get(core) (None when absent) and leaves load's program=_UNSET.
        fake_history = {
            "H2RING": {"title": "Historical H2", "first": (now - 200_000) * 1000, "last": (now - 100) * 1000, "conversations": 1, "trimmed": 1},
            "2PBCVN": {"title": "Historical Null", "first": (now - 210_000) * 1000, "last": (now - 90) * 1000, "conversations": 1, "trimmed": 1},
            "LIVE01": {"title": "Live Paused", "first": (now - 5000) * 1000, "last": (now - 80) * 1000, "conversations": 1, "trimmed": 1},
        }
        monkeypatch.setattr(oc_view_find, "read_history", lambda: (fake_history, None))
        empty_win = oc_view_now.Window(sessions=[], status={}, status_ok=True, room={"room": room, "active": set()})
        hist_rows = oc_view_now.history_rows([], (now - 500) * 1000, empty_win, room=room)
        h_by_handle = {r.handle: r for r in hist_rows}
        assert h_by_handle[done_orph].card["program_row_present"] is False
        assert h_by_handle[done_orph].group == "finished" and h_by_handle[done_orph].reason == "done"
        assert [i["owed_id"] for i in h_by_handle[done_orph].owed] == ["migrated-h2"]
        assert h_by_handle[null_orph].card["program_row_present"] is False
        assert h_by_handle[null_orph].group == "finished" and h_by_handle[null_orph].reason == "no program row"
        assert h_by_handle[live_p].card["program_row_present"] is True
        assert h_by_handle[live_p].card["shows"] == "paused"
        assert h_by_handle[live_p].card["pause_line"].startswith("Paused · until forever")

        # 5. Strict malformed-envelope boundaries on fill_kinds, starred_beyond, and _named_row.
        class _MalformedBoundaryRoom:
            def __init__(self, real_room, *, program_ans=None, kind_ans=None):
                self._real = real_room
                self._program_ans = program_ans
                self._kind_ans = kind_ans
                self.store = real_room.store

            def marks(self, **kwargs):
                return self._real.marks(**kwargs)

            def program(self, handle, **kwargs):
                return self._program_ans

            def program_kind(self, handle):
                return self._kind_ans

        bad_data_room = _MalformedBoundaryRoom(room, program_ans={"ok": True, "data": None})
        with pytest.raises(RuntimeError, match="Room.program"):
            oc_view_now.starred_beyond([], room=bad_data_room)
        with pytest.raises(RuntimeError, match="Room.program"):
            oc_view_now._named_row(done_orph, room=bad_data_room)

        for stale_kind_ans in (
            {"ok": False, "code": "not_found", "error": {"code": "not_found", "message": "old code"}},
            {"ok": False, "error": {}},
            {"ok": True, "data": None},
        ):
            bad_kind_room = _MalformedBoundaryRoom(room, kind_ans=stale_kind_ans)
            fresh_row = oc_view_now.Row(
                ("program", done_orph), "program", done_orph, "T", "finished", "done", 0, [],
                None, None, None, None, [], False, program_kind=None,
            )
            with pytest.raises(RuntimeError, match="Room.program_kind"):
                oc_view_now.fill_kinds([fresh_row], room=bad_kind_room)

        # 6. Real reader-floor error on fill_kinds / starred_beyond / _named_row propagates visibly.
        import sqlite3

        with sqlite3.connect(store.path) as raw_conn:
            raw_conn.execute("UPDATE engine_schema SET min_reader_version = 999 WHERE name = 'state'")
            raw_conn.commit()
        stale_room = Room.over(store, clock=lambda: now)
        fresh_row2 = oc_view_now.Row(
            ("program", done_orph), "program", done_orph, "T", "finished", "done", 0, [],
            None, None, None, None, [], False, program_kind=None,
        )
        with pytest.raises(RuntimeError, match="unknown_coverage"):
            oc_view_now.fill_kinds([fresh_row2], room=stale_room)
        with pytest.raises(RuntimeError, match="unknown_coverage"):
            oc_view_now._named_row(done_orph, room=stale_room)

        # Deletion check: dead strict=False parameter removed from ProgramCards.load.
        assert "strict" not in inspect.signature(program_cards.ProgramCards.load).parameters
    finally:
        store.close()

