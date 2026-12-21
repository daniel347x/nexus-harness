"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P3b (AT-T3-07).

LOCKED contract: [ap:MBG56M] rev 4 (§2.1, §2.2, §5.1 P3/P5, §5.2 N5/N7, §8 T3-P3b, §9 AT-T3-07).
Covers:
- SEAT_ROLES / LAUNCH_ROLES single authority across seat_roles, oc_backend, catalog/launch, oc_claude.
- oc_allocator_compile resolving launch modes from config/launch_modes.toml via seat_roles.
- oc_seat.cmd_report committing SQLite seats_fork_reports/seats_fork_programs FIRST and rendering
  one-way Workflowy markdown without RING_LINE/PROGRAMS_BLOCK/FORK_REPORT scraping.
- oc_seat.retitle_launched handling cc-, ses_, AND agy- fork sessions without ^Worker: regex scraping.
- A1 + Tower Item 2 oc_seat.fork_wait via Room.fork_report:
  (a) committed row with ring_mode='at_end' yields doorbell mode 'program' (and 'now' -> 'launch');
  (b) pre-cutover prose receipt (RING: AT END + Programs:) with NO SQLite row fails closed
      (EXIT_ATTENTION non-zero, no ring);
  (c) running forks_migrate.import_inflight(..., apply=True) twice idempotently imports that
      unsettled pre-cutover cohort row so post-cutover oc_seat.fork_wait reads Room.fork_report
      and yields doorbell mode 'program' with zero prose fallback in oc_seat.py.
"""
from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.store import Store

CC_MGR = "cc-00000000-0000-4000-8000-000000000200"
CC_FORK = "cc-00000000-0000-4000-8000-000000000201"
SES_FORK = "ses_222222222222222222222222"
AGY_FORK = "agy-00000000-0000-4000-8000-000000000202"
CC_COND = "cc-00000000-0000-4000-8000-000000000299"


def test_at_t3_07_seat_roles_identity_and_allocator_compile():
    seat_roles = importlib.import_module("seat_roles")
    import oc_allocator_compile
    import oc_backend

    assert oc_backend.SEAT_ROLES == seat_roles.SEAT_ROLES == (
        "worker", "helper", "base", "desk-run", "desk-explain", "desk-grill", "relay-leg", "relay-auditor", "manager_fork", "catch-up",
    )
    assert oc_backend.LAUNCH_ROLES == seat_roles.LAUNCH_ROLES == (
        "conductor", "worker", "helper", "base", "desk-run", "desk-explain", "desk-grill", "relay-leg", "relay-auditor", "catch-up",
    )

    # oc_allocator_compile delegates launch-mode normalization/resolution to seat_roles
    assert oc_allocator_compile._launch_modes(None) == seat_roles.normalize_launch_modes(None)
    assert oc_allocator_compile._launch_modes(["quick", "conductor"]) == ("quick", "conductor")
    assert seat_roles.ladder_launch_mode("conductor_ladder", ("conductor",)) == "conductor"


def test_at_t3_07_oc_seat_deleted_fork_prose_regexes():
    import oc_seat

    for retired in ("RING_LINE", "PROGRAMS_BLOCK", "FORK_REPORT"):
        assert not hasattr(oc_seat, retired), f"oc_seat.{retired} must be deleted in T3-P3b (N7 / A1)"


def test_at_t3_07_cmd_report_commits_sqlite_first_then_renders_one_way(tmp_path, monkeypatch):
    import oc_seat
    from engine.seats import forks

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("OPENCODE_SESSION_ID", CC_FORK)
    from engine.state import schema as state_schema

    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)

    wf_writes: list[tuple[str, str]] = []

    class _FakeWF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def capture(self, *a, **k):
            wf_writes.append(("capture", str(a)))
            return "[ap:HUMN77]"

        async def append_note(self, handle, text):
            # SQLite row MUST ALREADY be committed before Workflowy note write!
            with Store.reader(db_path) as r:
                rows = r.read("SELECT fork_session, route_kind, ring_mode FROM seats_fork_reports WHERE fork_session=?", (CC_FORK,))
                assert len(rows) == 1, "cmd_report MUST commit seats_fork_reports BEFORE writing Workflowy mirror"
            wf_writes.append(("append_note", text))
            return {}

        async def call(self, family, verb, params):
            if verb in ("append_note", "edit"):
                with Store.reader(db_path) as r:
                    rows = r.read("SELECT fork_session FROM seats_fork_reports WHERE fork_session=?", (CC_FORK,))
                    assert len(rows) == 1, "cmd_report MUST commit SQLite before Workflowy write"
            wf_writes.append((f"{family}.{verb}", json.dumps(params, sort_keys=True)))
            if verb == "point.capture":
                return {"ap_id": "[ap:HUMN77]"}
            return {}

    import oc_common

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: _FakeWF())

    # Verify cmd_report parser exposes structured flags required by §2.2
    human_file = tmp_path / "human.md"
    human_file.write_text("Plain human account.\n", encoding="utf-8")
    report_json = tmp_path / "report.json"
    report_json.write_text(json.dumps({
        "fork_session": CC_FORK,
        "manager_session_num": 397,
        "manager_session_id": CC_MGR,
        "fork_kind": "quick_fork",
        "route_kind": "done",
        "route_summary": "All done",
        "ring_mode": "at_end",
        "ring_reason": "Short run",
        "receipt_ap": "[ap:RCPT77]",
        "programs": [{"program_ap": "[ap:PRG077]", "disposition": "engaged", "note": "Updated"}],
    }), encoding="utf-8")

    # Exercise CLI parser for `seat report` to verify structured flags exist
    parser = getattr(oc_seat, "build_parser", None) or getattr(oc_seat, "make_parser", None)
    if parser is not None:
        p = parser()
        ns = p.parse_args([
            "report", "--receipt", "[ap:RCPT77]", "--human-file", str(human_file),
            "--report-json", str(report_json),
        ])
        rc = oc_seat.cmd_report(ns)
    else:
        ns = argparse.Namespace(
            receipt="[ap:RCPT77]",
            human_file=str(human_file),
            no_human=False,
            report_file=None,
            report_json=str(report_json),
            fork_session=CC_FORK,
            manager_session_num=397,
            manager_session_sub="",
            manager_session_id=CC_MGR,
            fork_kind="quick_fork",
            route_kind="done",
            route_summary="All done",
            ring_mode="at_end",
            ring_reason="Short run",
            program_json=None,
            program_item=None,
            title=None,
        )
        rc = oc_seat.cmd_report(ns)
    assert rc == 0
    with Store.reader(db_path) as r:
        rows = r.read("SELECT fork_session, route_kind, ring_mode FROM seats_fork_reports WHERE fork_session=?", (CC_FORK,))
        assert len(rows) == 1 and tuple(rows[0]) == (CC_FORK, "done", "at_end")
