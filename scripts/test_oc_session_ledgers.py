"""Targeted Destination 2 tests for scripts/oc_session.py `ledgers` subcommand (U9-P1).

Verifies:
- Programs and their Ledger handles come strictly from Room.programs() / Room.program(P).get('ledger').
- Unrecorded ledger prints `not recorded` naming `oc.sh room program-meta set [ap:P] --ledger [ap:L]`.
- `curate` and `bundle` refuse loudly with `ledger_not_recorded` naming that declaring act.
- Recorded ledger curates and bundles cleanly with zero `record_kind` in point.capture.
"""
from __future__ import annotations

import argparse
import asyncio
import json

import oc_session as sess


class FakeRoom:
    def __init__(self, programs):
        self._programs = {p["id"]: p for p in programs}

    def program(self, handle, *, live=True):
        if handle not in self._programs:
            return {"ok": False, "error": {"code": "not_found", "message": f"missing {handle}"}}
        return {"ok": True, "data": dict(self._programs[handle])}

    def programs(self, *, include_sealed=False, live=True, limit=100, cursor=None):
        return {"ok": True, "items": list(self._programs.values()), "has_more": False, "next_cursor": None}

    def seat(self, seat):
        if seat == "role:primary":
            return {"ok": True, "data": {"seat": seat, "status": "held", "holder": "cc-mgr", "seat_number": 408}}
        return {"ok": True, "data": {"seat": seat, "status": "no_holder", "holder": None}}


class FakeWF:
    def __init__(self, notes):
        self.notes = dict(notes)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if family == "node" and verb == "scry":
            h = params["root_handle"]
            name, note = self.notes[h]
            return json.dumps({"success": True, "root": {"id": h, "name": name, "note": note}})
        if family == "anchor" and verb == "point.capture":
            assert "record_kind" not in params
            return json.dumps({"success": True, "detail": {"uuid": "u-new", "ap_id": "[ap:NEW001]"}})
        if family == "node" and verb == "append_note":
            return json.dumps({"success": True, "detail": {"appended": True}})
        raise AssertionError(f"unexpected Workflowy call: {family}.{verb} {params}")


SAMPLE_LEDGER = """# Ledger

| ID | Kind | Summary | Status |
|---|---|---|---|
| CF-01 | finding | Example open finding | open |

## Curation
"""


def _ctx():
    ns = argparse.Namespace(
        root=sess.MANAGER_SESSIONS_DOCK,
        primary_family=sess.PRIMARY_FAMILY,
        sub_family=sess.SUB_FAMILY,
        group=None,
        container=None,
    )
    return sess.Ctx(ns)


def test_ledgers_lists_not_recorded_programs_with_declaring_act(capsys):
    room = FakeRoom([{"id": "[ap:P00001]", "title": "Alpha Program", "ledger": None}])
    args = argparse.Namespace(action=None, program=None, full=False, groups=None, ids=None, closed=False, unfated=False)
    rc = asyncio.run(sess.cmd_ledgers(_ctx(), args, room=room))
    assert rc == 0
    out = capsys.readouterr().out
    assert "[ap:P00001]" in out
    assert "not recorded" in out
    assert "oc.sh room program-meta set [ap:P00001] --ledger [ap:L]" in out


def test_curate_refuses_loudly_when_ledger_not_recorded(capsys):
    room = FakeRoom([{"id": "[ap:P00001]", "title": "Alpha Program"}])
    args = argparse.Namespace(
        action="curate",
        program=["[ap:P00001]"],
        groups=None,
        ids=["CF-01"],
        closed=False,
        fate="forgotten · done",
        set_group=None,
        session="408",
    )
    rc = asyncio.run(sess.ledgers_write(args, room=room))
    assert rc == 1
    err = capsys.readouterr().err
    assert "ledger_not_recorded" in err
    assert "oc.sh room program-meta set [ap:P00001] --ledger [ap:L]" in err


def test_bundle_writes_without_record_kind_when_ledger_recorded(monkeypatch, capsys):
    room = FakeRoom([{"id": "[ap:P00001]", "title": "Alpha Program", "ledger": "[ap:LED001]"}])
    wf = FakeWF({"[ap:LED001]": ("Ledger · Alpha", SAMPLE_LEDGER)})
    monkeypatch.setattr(sess, "_open_wf_http", lambda: wf)
    args = argparse.Namespace(
        action="bundle",
        program=["[ap:P00001]"],
        groups=None,
        ids=["CF-01"],
        closed=False,
        parent="[ap:DOCK01]",
        name="Follow-up bundle",
        session=None,
    )
    rc = asyncio.run(sess.ledgers_write(args, room=room))
    assert rc == 0
    out = capsys.readouterr().out
    assert "[ap:NEW001]" in out
    capture_calls = [c for c in wf.calls if c[:2] == ("anchor", "point.capture")]
    assert len(capture_calls) == 1
    assert "record_kind" not in capture_calls[0][2]
    append_calls = [c for c in wf.calls if c[:2] == ("node", "append_note")]
    assert len(append_calls) == 1
    assert "Manager-Session-408" in append_calls[0][2]["text"]
