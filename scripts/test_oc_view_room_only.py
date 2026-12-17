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
            return {"ok": False, "error": {"code": "not_found", "message": f"missing {handle}"}}
        return {"ok": True, "data": dict(row)}

    def program_kind(self, handle: str) -> dict:
        row = self._programs.get(handle)
        if row is None:
            return {"ok": False, "error": {"code": "no_program", "message": handle}}
        if row.get("kind") is None:
            return {"ok": False, "error": {"code": "not_recorded", "message": handle}}
        return {"ok": True, "data": {"program": handle, "kind": row["kind"]}}

    def programs(self, *, include_sealed: bool = False, running: bool = False, limit: int = 200, cursor=None) -> dict:
        del limit, cursor
        items = []
        for row in self._programs.values():
            if not include_sealed and row.get("lifecycle") == "sealed":
                continue
            if running and row.get("shows") != "running":
                continue
            items.append(dict(row))
        return {"ok": True, "items": items, "has_more": False}

    def open_sessions(self, *, engine=None, role=None, program=None, socket=None) -> dict:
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

    def sessions_born(self, since: float, until: float, *, limit: int = 500, cursor=None) -> dict:
        del since, until, limit, cursor
        return {"ok": True, "items": [dict(s) for s in self._sessions.values()], "has_more": False}

    def session(self, sid: str, *, live: bool = True) -> dict:
        del live
        row = self._sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": sid}}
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

    def reports(self, *, program=None, home_program=None, limit: int = 20) -> dict:
        del limit
        target = home_program or program
        return {"ok": True, "items": [dict(r) for r in self._reports.get(target or "", [])]}

    def card(self, handle: str) -> dict:
        row = self._cards.get(handle)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": handle}}
        return {"ok": True, "data": dict(row)}

    def marks(self, *, kind=None, limit: int = 200, cursor=None) -> dict:
        del limit, cursor
        items = [dict(m) for m in self._marks if kind is None or m.get("kind") == kind]
        return {"ok": True, "items": items, "has_more": False}


def test_program_rows_from_room() -> None:
    import oc_view_now

    room = _FakeRoom(
        programs={
            "[ap:AAA111]": {
                "id": "[ap:AAA111]",
                "title": "Alpha Program",
                "kind": "full",
                "lifecycle": "open",
                "shows": "running",
                "lead": "ses_cond1",
                "started_at": 1_700_000_000.0,
            }
        },
        sessions=[
            {
                "id": "ses_cond1",
                "engine": "opencode",
                "role": "conductor",
                "program": "[ap:AAA111]",
                "seat": "program:[ap:AAA111]",
                "seat_number": 7,
                "shows": "running",
                "label": "Alpha Conductor",
                "started_at": 1_700_000_100.0,
            }
        ],
        seats={
            "program:[ap:AAA111]": {
                "seat": "program:[ap:AAA111]",
                "status": "held",
                "holder": "ses_cond1",
                "seat_number": 7,
                "engine": "opencode",
            }
        },
    )
    win = oc_view_now.window_inventory(0.0, room=room)
    rows = oc_view_now.program_rows(win, room=room)
    prog_rows = [r for r in rows if r.kind == "program"]
    assert len(prog_rows) == 1
    assert prog_rows[0].handle == "[ap:AAA111]"
    assert prog_rows[0].title == "Alpha Program"
    assert prog_rows[0].group == "running"
    assert prog_rows[0].program_kind == "full"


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
