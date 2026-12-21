"""Targeted Destination 2 tests for scripts/oc_human.py (U9-P1).

Verifies Room-only program lookup, Room + labelled History fork-page lookup, zero #prog-root scan,
zero cached_results(), visible failure on Room/Workflowy errors, and zero timeout=.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3

import pytest

import oc_human as human


class FakeRoom:
    def __init__(self, programs=(), open_forks=(), born_forks=(), reports=(), error=None):
        self._programs = list(programs)
        self._open_forks = list(open_forks)
        self._born_forks = list(born_forks)
        self._reports = list(reports)
        self._error = error

    def program(self, handle, *, live=True):
        if self._error:
            return {"ok": False, "error": self._error}
        for p in self._programs:
            if p["id"] == handle:
                return {"ok": True, "data": dict(p)}
        return {"ok": False, "error": {"code": "not_found", "message": f"missing {handle}"}}

    def programs(self, *, include_sealed=False, text=None, live=True, limit=100, cursor=None):
        if self._error:
            return {"ok": False, "error": self._error}
        needle = text.strip().casefold() if text is not None else ""
        return {"ok": True, "items": [row for row in self._programs
                                     if needle in str(row.get("title") or "").casefold()
                                     or needle in str(row.get("id") or "").casefold()],
                "has_more": False, "next_cursor": None}

    def resolve_boom_program(self, handle):
        return {"ok": False, "error": {"code": "not_found", "message": "not in boom"}}

    # Lifecycle [ap:40QKKD] rev 5 §2.2: Room.running_sessions replaces the deleted open_sessions.
    def running_sessions(self, *, role=None, live=True):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": list(self._open_forks)}

    def sessions_born(self, since, until, *, role=None, engine=None, limit=200, cursor=None):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": [row for row in self._born_forks
                                     if (role is None or row.get("role") == role)
                                     and (engine is None or row.get("engine") == engine)],
                "has_more": False, "next_cursor": None}

    def reports(self, *, include_briefs=False, limit=200):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": list(self._reports)}


class FakeWF:
    def __init__(self, notes=None, uuids=None, read_error=None):
        self.notes = notes or {}
        self.uuids = uuids or {}
        self.read_error = read_error
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if family == "node" and verb == "resolve":
            h = params["handle"]
            return json.dumps({"success": True, "uuid": self.uuids[h]})
        raise AssertionError(f"unexpected Workflowy call: {family}.{verb} {params}")

    async def read_note(self, handle):
        if self.read_error:
            raise self.read_error
        return self.notes[handle]


def test_lookup_programs_from_room_only_no_prog_root_scan():
    src = Path(human.__file__).read_text(encoding="utf-8")
    for forbidden in ("programs_from_preview", "cached_results", "prog-root", "timeout="):
        assert forbidden not in src

    room = FakeRoom(
        programs=[
            {"id": "[ap:T9Z3NQ]", "title": "Destination 2", "started_by": "cc-1"},
            {"id": "[ap:ABC123]", "title": "Other Program", "started_by": "cc-2"},
        ]
    )
    by_ap = human.lookup_programs(room, "[ap:T9Z3NQ]")
    assert len(by_ap) == 1 and by_ap[0].handle == "[ap:T9Z3NQ]"

    by_frag = human.lookup_programs(room, "destination")
    assert len(by_frag) == 1 and by_frag[0].title == "Destination 2"


def test_result_lookup_reads_room_and_labelled_history_and_never_swallows_read_error(tmp_path):
    db = tmp_path / "archive.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (id TEXT, title TEXT, socket TEXT, kind TEXT, role TEXT)")
    con.execute(
        "INSERT INTO sessions VALUES ('cc-old', 'Archived Fork Report', '[ap:HIST01]', 'fork', 'manager_fork')"
    )
    con.commit()
    con.close()

    room = FakeRoom(
        open_forks=[{"id": "cc-live", "label": "Live Fork Report", "socket": "[ap:LIVE01]", "role": "manager_fork"}]
    )
    wf = FakeWF()
    found_live = asyncio.run(human.result_lookup(wf, "Live Fork", room=room, history_db=db))
    assert len(found_live) == 1 and found_live[0].handle == "[ap:LIVE01]" and found_live[0].source == "room"

    found_hist = asyncio.run(human.result_lookup(wf, "Archived Fork", room=room, history_db=db))
    assert len(found_hist) == 1 and found_hist[0].handle == "[ap:HIST01]" and found_hist[0].source == "historical"

    # Workflowy read failure on an unrecorded handle MUST fail visibly, never swallow to None.
    wf_fail = FakeWF(read_error=RuntimeError("workflowy_down"))
    with pytest.raises(RuntimeError, match="workflowy_down"):
        asyncio.run(human.result_lookup(wf_fail, "[ap:UNSEEN]", room=room, history_db=db))


def test_run_prints_parcel_for_room_program(monkeypatch, capsys, tmp_path):
    room = FakeRoom(programs=[{"id": "[ap:T9Z3NQ]", "title": "Destination 2", "started_by": "cc-1"}])
    wf = FakeWF(uuids={"[ap:T9Z3NQ]": "11111111-2222-3333-4444-555555555555"})
    monkeypatch.setattr(human, "_open_wf", lambda: wf)

    args = human.parser().parse_args(["[ap:T9Z3NQ]", "--no-view"])
    rc = asyncio.run(human.run(args, room=room, history_db=tmp_path / "missing.sqlite3"))
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["root_uuid"] == "11111111-2222-3333-4444-555555555555"
    assert wf.calls == [("node", "resolve", {"handle": "[ap:T9Z3NQ]"})]
