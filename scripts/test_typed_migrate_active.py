"""Which programs the typed migration treats as active: archived-out-of-Workflowy never, ended tenures never."""
from __future__ import annotations

from engine.meta import typed_migrate

BANNER = ("⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY. Served read-only from export file "
          "E:\\x\\program.json (exported 2026-11-10T00:00:00Z). Tell the human")


def _patch(monkeypatch, legs=(), tenures=()):
    monkeypatch.setattr(typed_migrate.index, "legs", lambda store, handle: list(legs))
    monkeypatch.setattr(typed_migrate.index, "tenures_for", lambda store, handle: list(tenures))


def test_an_archived_program_is_inactive_whatever_its_status_or_tenures(monkeypatch):
    _patch(monkeypatch, legs=[{"status": "running"}], tenures=[{"tenure_state": "open"}])
    for status in (None, "running", "halted", "done"):
        assert typed_migrate._active(None, {"handle": "[ap:0GCXH6]", "status": status, "name": BANNER}) is False


def test_an_ended_tenure_no_longer_keeps_a_done_program_active(monkeypatch):
    _patch(monkeypatch, tenures=[{"tenure_state": "ended"}])
    assert typed_migrate._active(None, {"handle": "[ap:AAAAAA]", "status": "done", "name": "A program"}) is False


def test_an_open_tenure_or_leg_still_keeps_a_done_program_active(monkeypatch):
    _patch(monkeypatch, tenures=[{"tenure_state": "ended"}, {"tenure_state": "open"}])
    assert typed_migrate._active(None, {"handle": "[ap:AAAAAA]", "status": "done", "name": "A program"}) is True
    _patch(monkeypatch, legs=[{"status": sorted(typed_migrate.OPEN_LEG_STATUSES)[0]}])
    assert typed_migrate._active(None, {"handle": "[ap:AAAAAA]", "status": "done", "name": "A program"}) is True


def test_a_live_running_program_and_sample_swarm_stay_active(monkeypatch):
    _patch(monkeypatch)
    assert typed_migrate._active(None, {"handle": "[ap:BBBBBB]", "status": "running", "name": "Live"}) is True
    assert typed_migrate._active(None, {"handle": typed_migrate.SAMPLE_SWARM_HANDLE, "status": "done",
                                        "name": BANNER}) is True


def test_a_banner_mentioned_mid_title_is_not_an_archive(monkeypatch):
    _patch(monkeypatch)
    row = {"handle": "[ap:CCCCCC]", "status": "running", "name": "Fix the ⚠️⚠️⚠️ ARCHIVED NODE banner"}
    assert typed_migrate._active(None, row) is True
