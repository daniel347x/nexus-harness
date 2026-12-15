"""Tests for Unit 9 9b C1: oc_search live display-only search over Room sessions with zero opencode.db reads."""
from __future__ import annotations

import json
from pathlib import Path
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_search


class _SearchRoom:
    def __init__(self, sessions: list[dict]):
        self._sessions = {s["id"]: s for s in sessions}

    def open_sessions(self, *, engine=None, program=None, live: bool = False) -> dict:
        del live
        items = [
            dict(s)
            for _, s in sorted(self._sessions.items())
            if (engine is None or s.get("engine") == engine)
            and (program is None or s.get("program") == program)
        ]
        return {"ok": True, "items": items}

    def sessions_overlapping(self, since, until, *, engine=None, program=None, limit=200, cursor=None) -> dict:
        del since, until, limit, cursor
        return {**self.open_sessions(engine=engine, program=program), "has_more": False, "next_cursor": None}

    def session(self, sid: str, *, live: bool = False) -> dict:
        del live
        row = self._sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": "not found"}}
        return {"ok": True, "data": dict(row)}


def test_body_search_over_room_sessions_no_opencode_db(tmp_path: Path, monkeypatch, capsys) -> None:
    claude_tp = tmp_path / "claude.jsonl"
    claude_tp.write_text(
        json.dumps(
            {
                "type": "assistant",
                "uuid": "a1",
                "timestamp": "2026-12-15T12:00:00Z",
                "message": {"id": "m1", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "needle-alpha claude"}]},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    neon_tp = tmp_path / "transcript_full.jsonl"
    neon_tp.write_text(
        json.dumps(
            {
                "step_index": 0,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "model": "gemini-4-neon-xhigh",
                "content": "needle-alpha neon",
                "created_at": "2026-12-15T12:01:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        oc_search,
        "oc_messages",
        lambda sid: [
            {
                "id": "om1",
                "type": "assistant",
                "time": {"created": 1765800000000},
                "content": [{"type": "text", "text": f"needle-alpha opencode {sid}"}],
            }
        ],
    )

    room = _SearchRoom(
        [
            {
                "id": "ses_oc1",
                "engine": "opencode",
                "role": "worker",
                "label": "OC Worker",
                "started_at": 1765800000.0,
            },
            {
                "id": "cc-11111111-2222-3333-4444-555555555555",
                "engine": "claude",
                "role": "conductor",
                "label": "Claude Conductor",
                "transcript_path": str(claude_tp),
                "started_at": 1765800010.0,
            },
            {
                "id": "agy-11111111-2222-3333-4444-555555555555",
                "engine": "antigravity",
                "role": "worker",
                "label": "Neon Worker",
                "transcript_path": str(neon_tp),
                "engine_session_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "run_dir": None,
                "started_at": 1765800020.0,
            },
        ]
    )

    rc = oc_search.main(["--grep", "needle-alpha", "--since", "1h"], room=room, include_history=False)
    assert rc == 0
    out = capsys.readouterr().out
    assert "ses_oc1" in out
    assert "cc-11111111-2222-3333-4444-555555555555" in out
    assert "agy-11111111-2222-3333-4444-555555555555" in out
    assert "3 hit(s) shown in 3 session(s)" in out
    assert "opencode.db" not in (SCRIPTS_DIR / "oc_search.py").read_text(encoding="utf-8")
