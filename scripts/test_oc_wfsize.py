"""Targeted Destination 2 tests for scripts/oc_wfsize.py and scripts/systemd/oc-wfsize.{service,timer}.

Runs strictly on tmp_path and in-memory Room/Mail doubles; touches zero live stores or daemons.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import oc_wfsize as size

NOW = datetime(2026, 12, 15, 19, 15, 0, tzinfo=timezone.utc)
REPO_ROOT = Path(__file__).resolve().parent.parent


class FakeRoom:
    def __init__(self, programs, *, error=None):
        self._programs = programs
        self._error = error

    def programs(self, *, include_sealed=False, live=True, limit=100, cursor=None):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": list(self._programs), "has_more": False, "next_cursor": None}

    def program_kind(self, handle):
        for p in self._programs:
            if p["id"] == handle:
                if p.get("kind") is None:
                    return {"ok": False, "error": {"code": "not_recorded", "message": "kind not recorded"}}
                return {"ok": True, "data": {"program": handle, "kind": p["kind"]}}
        return {"ok": False, "error": {"code": "no_program", "message": "missing"}}


def _nodes():
    return [
        {"id": "root-ms", "name": "Manager Sessions", "note": "", "parent_id": None},
        # Tagged #prog-root in title, NOT in Room: MUST NOT be classified as a program!
        {"id": "fake-tag", "name": "[ap:FAKE01] Untagged in Room #prog-root", "note": "x" * 500, "parent_id": "root-ms"},
        # Registered in Room WITHOUT any #prog-root tag in title: MUST be classified as a program!
        {"id": "prog-a", "name": "[ap:PROGA1] Real Program A", "note": "a" * 100, "parent_id": "root-ms"},
        {"id": "child-a", "name": "Child of A", "note": "b" * 200, "parent_id": "prog-a"},
        # Nested Room program inside A: counted once under B, not double-counted under A.
        {"id": "prog-b", "name": "[ap:PROGB2] Nested Program B", "note": "c" * 300, "parent_id": "prog-a"},
    ]


def test_measure_records_uses_room_programs_only_no_prog_root_scrape():
    room = FakeRoom(
        [
            {"id": "[ap:PROGA1]", "kind": "full", "lifecycle": "open", "paused_until": None, "shows": "running"},
            {"id": "[ap:PROGB2]", "kind": None, "lifecycle": "sealed", "paused_until": None, "shows": "sealed"},
        ]
    )
    measured = size.measure_records(_nodes(), room=room)
    assert set(measured["programs"].keys()) == {"prog-a", "prog-b"}
    assert "fake-tag" not in measured["programs"]
    assert measured["programs"]["prog-a"]["room_facts"]["kind"] == "full"
    assert measured["programs"]["prog-b"]["room_facts"]["kind"] == "not recorded"
    assert measured["programs"]["prog-b"]["room_facts"]["lifecycle"] == "sealed"
    # Nested program B is not double-counted inside A.
    assert measured["programs"]["prog-a"]["nodes"] == 2
    assert measured["programs"]["prog-b"]["nodes"] == 1
    assert measured["identities"]["fake-tag"]["program"] is None


def test_measure_records_raises_visibly_on_room_error():
    room = FakeRoom([], error={"code": "store_unreadable", "message": "db locked"})
    with pytest.raises(RuntimeError, match="Room.programs failed"):
        size.measure_records(_nodes(), room=room)


def test_prune_keeps_thirty_calendar_nights_by_filename(tmp_path):
    for ago in range(40):
        day = (NOW - timedelta(days=ago)).date().isoformat()
        size.write_json(tmp_path / "nights" / f"{day}.json.gz", {"nodes": {}})
        size.write_json(tmp_path / "reports" / f"{day}.json", {})
    removed = size.prune(tmp_path, NOW.date())
    assert len(removed) == 20
    assert len(list((tmp_path / "nights").glob("*"))) == 30
    assert len(list((tmp_path / "reports").glob("*"))) == 30


def test_status_absent_vs_corrupt_fails_visibly(tmp_path):
    absent = size.status(tmp_path, NOW)
    assert "not measured yet" in absent["line"]

    (tmp_path / "status.json").write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="wfsize_status_unreadable"):
        size.status(tmp_path, NOW)

    size.write_json(tmp_path / "status.json", {"line": "Workflowy: 10.0 MB", "checked_at": size.stamp(NOW)})
    ok = size.status(tmp_path, NOW)
    assert ok["line"] == "Workflowy: 10.0 MB"
    overdue = size.status(tmp_path, NOW + timedelta(days=3))
    assert "overdue" in overdue["line"]


def test_run_nightly_sends_act2_notice_and_returns_nonzero_on_failure(tmp_path, monkeypatch):
    sent = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"ok": True}

    room = FakeRoom([{"id": "[ap:PROGA1]", "kind": "full", "lifecycle": "open", "paused_until": None, "shows": "running"}])
    base = {
        **size.measure_records(_nodes(), room=room),
        "snapshot_timestamp": size.stamp(NOW),
        "epoch_number": 1,
        "snapshot_path": "/synthetic/snap1.json",
        "cache_file_bytes": 1000,
        "manifest_updated_at": size.stamp(NOW),
    }
    monkeypatch.setattr(size, "measure", lambda runtime=None, room=None: base)
    monkeypatch.setattr(size, "relay_artifact_lines", lambda: [])
    assert size.run_nightly(tmp_path, NOW, send_fn=fake_send) == 0
    assert sent == []

    # Second night with a >100 KiB new node triggers an act-2 notice to role:inbox.
    grown_nodes = _nodes() + [{"id": "big-1", "name": "Big Page", "note": "z" * 200_000, "parent_id": "prog-a"}]
    day2 = {
        **size.measure_records(grown_nodes, room=room),
        "snapshot_timestamp": size.stamp(NOW + timedelta(days=1)),
        "epoch_number": 2,
        "snapshot_path": "/synthetic/snap2.json",
        "cache_file_bytes": 205_000,
        "manifest_updated_at": size.stamp(NOW + timedelta(days=1)),
    }
    monkeypatch.setattr(size, "measure", lambda runtime=None, room=None: day2)
    assert size.run_nightly(tmp_path, NOW + timedelta(days=1), send_fn=fake_send) == 0
    assert len(sent) == 1
    assert sent[0]["kind"] == "notice"
    assert sent[0]["to"] == "role:inbox"
    assert sent[0]["attested_actor"] is True
    assert sent[0]["act"] == "notice"

    # Measurement failure records error, notifies once, and exits non-zero (1) so ExecStopPost= fires.
    def boom(*a, **kw):
        raise RuntimeError("cache unreadable")

    monkeypatch.setattr(size, "measure", boom)
    assert size.run_nightly(tmp_path, NOW + timedelta(days=2), send_fn=fake_send) == 1
    assert len(sent) == 2
    assert "cache unreadable" in size.status(tmp_path, NOW + timedelta(days=2))["line"]


def test_systemd_oc_wfsize_units_follow_hung_run_rule():
    svc = (REPO_ROOT / "scripts/systemd/oc-wfsize.service").read_text(encoding="utf-8")
    tmr = (REPO_ROOT / "scripts/systemd/oc-wfsize.timer").read_text(encoding="utf-8")
    assert "User=@USER@" in svc
    assert "Group=@USER@" in svc
    assert 'ExecStart=/bin/bash "@OC_SH@" wfsize --scheduled' in svc
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc
    assert "TimeoutStartSec=3600" in svc
    for bad in ("/usr/bin/timeout", "ExecStart=-", "|| true", "TimeoutStartSec=0", "RuntimeMaxSec="):
        assert bad not in svc
    assert "OnCalendar=" in tmr
    assert "WantedBy=timers.target" in tmr
