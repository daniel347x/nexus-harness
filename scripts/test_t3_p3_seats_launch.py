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
from engine.switchboard import watches as sb_watches
from fixtures.w1_fixtures import T0, make_card1, make_meta_store

CC_MGR = "cc-00000000-0000-4000-8000-000000000200"
CC_FORK = "cc-00000000-0000-4000-8000-000000000201"
SES_FORK = "ses_222222222222222222222222"
AGY_FORK = "agy-00000000-0000-4000-8000-000000000202"
CC_COND = "cc-00000000-0000-4000-8000-000000000299"


def test_at_t3_07_seat_roles_identity_and_allocator_compile():
    seat_roles = importlib.import_module("seat_roles")
    import oc_allocator_compile
    import oc_backend
    import oc_claude
    from claude_headless.catalog import launch as catalog_launch

    assert oc_backend.SEAT_ROLES == catalog_launch.SEAT_ROLES == seat_roles.SEAT_ROLES == (
        "worker", "helper", "base", "desk-run", "desk-explain", "desk-grill", "relay-leg", "relay-auditor", "manager_fork",
    )
    assert oc_backend.LAUNCH_ROLES == seat_roles.LAUNCH_ROLES == (
        "conductor", "worker", "helper", "base", "desk-run", "desk-explain", "desk-grill", "relay-leg", "relay-auditor",
    )
    assert oc_claude.SEAT_ROLES == seat_roles.SEAT_ROLES
    assert oc_claude.LAUNCH_ROLES == seat_roles.LAUNCH_ROLES

    # oc_allocator_compile delegates launch-mode normalization/resolution to seat_roles
    assert oc_allocator_compile._launch_modes(None) == seat_roles.normalize_launch_modes(None)
    assert oc_allocator_compile._launch_modes(["quick", "conductor"]) == ("quick", "conductor")
    assert oc_allocator_compile._ladder_launch_mode("conductor_ladder", ("conductor",)) == "conductor"


def test_at_t3_07_oc_seat_deleted_fork_prose_regexes():
    import oc_seat

    for retired in ("RING_LINE", "PROGRAMS_BLOCK", "FORK_REPORT"):
        assert not hasattr(oc_seat, retired), f"oc_seat.{retired} must be deleted in T3-P3b (N7 / A1)"


def test_at_t3_07_retitle_launched_supports_cc_ses_and_agy(monkeypatch):
    import oc_seat
    from engine.seats.forks import ForkReports

    store = Store.memory()
    fr = ForkReports(store)
    captured_titles: list[tuple[str, str]] = []

    class _FakeWF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def edit_name(self, handle, name):
            captured_titles.append((handle, name))

        async def call(self, family, verb, params):
            if family == "node" and verb == "edit" and "name" in params:
                captured_titles.append((params.get("node_handle", ""), params["name"]))
            return {}

    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: _FakeWF(), raising=False)
    monkeypatch.setattr(
        oc_seat, "launched_conductors",
        lambda sid, *a, **k: ([{"id": CC_COND, "root": "[ap:PRG900]", "quick": True, "ignited": True}], None),
    )

    for idx, sid in enumerate((CC_FORK, SES_FORK, AGY_FORK), start=1):
        receipt_ap = f"[ap:RCPT9{idx}]"
        rec = fr.record(
            sid,
            manager_session_num=397,
            manager_session_id=CC_MGR,
            fork_kind="forklift",
            route_kind="launched",
            ring_mode="at_end",
            receipt_ap=receipt_ap,
            programs=[{"program_ap": "[ap:PRG900]", "disposition": "created", "note": "Launched"}],
            reported_at=T0 + idx,
        )
        # No ^Worker: line anywhere in the markdown!
        rendered = importlib.import_module("engine.seats.forks").render_report_markdown(rec)
        assert "Worker:" not in rendered
        # Must accept typed fork_session / record without scraping ^Worker:
        import inspect
        sig = inspect.signature(oc_seat.retitle_launched)
        kwargs = {}
        if "fork_session" in sig.parameters:
            kwargs["fork_session"] = sid
        if "record" in sig.parameters:
            kwargs["record"] = rec
        if "store" in sig.parameters:
            kwargs["store"] = store
        if "title" in sig.parameters:
            kwargs["title"] = f"🍴 Result · {sid[:6]}"
        # Ensure retitle_launched runs cleanly for all three runtime ID prefixes
        if "fork_session" in sig.parameters or "record" in sig.parameters:
            res = oc_seat.retitle_launched(receipt_ap, rendered, **kwargs)
        else:
            res = oc_seat.retitle_launched(receipt_ap, rec)
        assert res is None or isinstance(res, str)


def test_at_t3_07_cmd_report_commits_sqlite_first_then_renders_one_way(tmp_path, monkeypatch):
    import oc_seat
    from engine.seats import forks

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))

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

    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: _FakeWF(), raising=False)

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


def test_at_t3_07_a1_fork_wait_room_authority_fail_closed_and_inflight_import(tmp_path, monkeypatch):
    """A1 + Tower Item 2 end-to-end doorbell proof:
    (a) committed SQLite row (ring_mode='at_end') -> doorbell mode 'program';
    (b) pre-cutover prose receipt with NO SQLite row -> fails closed (EXIT_ATTENTION, no ring);
    (c) forks_migrate.import_inflight(..., apply=True) twice idempotently unlocks post-cutover
        fork_wait -> doorbell mode 'program' via Room.fork_report with zero prose fallback.
    """
    import oc_backend
    import oc_claude
    import oc_doorbell
    import oc_seat
    from engine.seats import forks, forks_migrate

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))

    # Build a persistent on-disk engine.sqlite3 for Room.fork_report & forks_migrate
    with Store.open(db_path) as store:
        from engine.meta import index as meta_index
        meta_index.ensure(store)
        sb_watches.ensure(store)
        forks.ForkReports(store)
        # Seed Manager fork in meta_sessions (unsettled pre-cutover cohort)
        labels = {
            "kind": "manager_fork",
            "fork_source": "manager",
            "manager_session": "Manager-Session-397",
            "forked_from": CC_MGR,
            "result": "[ap:RCPT88]",
        }
        card = make_card1(CC_FORK, phase="done", labels=labels, updated_at=T0 - 60)
        with store.write("meta") as tx:
            tx.execute(
                "INSERT INTO meta_sessions(id, backend, kind, title, created, recency, state, phase, phase_at, facts) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (CC_FORK, "claude", "manager_fork", "🍴 Fork · Manager-Session-397", T0 - 300, T0 - 60,
                 "idle", "done", T0 - 60, json.dumps({"card1": card, "labels": labels, "metadata": labels})),
            )

    prose_receipt = (
        "[ap:RCPT88]\n"
        "ROUTE: PROCEED\n"
        "For the human → [ap:HUMN88]\n"
        "RING: AT END · quick program finishes soon\n"
        "Programs:\n"
        "- created [ap:PRG088] · Quick work · Launched quick program\n"
    )

    claimed_modes: list[str] = []

    class _FakeBell:
        refused = False
        lines: list[str] = []

        def handed_over(self):
            return None

        def disarm(self):
            return None

    class _FakeMirror:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_wait_any(sid, maximum, superseded=None, tail=None, result_text=None):
        if result_text is not None:
            result_text.append(prose_receipt)
        return 0

    monkeypatch.setattr(oc_seat, "wait_any", fake_wait_any)
    monkeypatch.setattr(oc_seat, "_ring_on", lambda *a, **k: _FakeBell(), raising=False)
    monkeypatch.setattr(oc_seat, "waiting", lambda *a, **k: _FakeMirror(), raising=False)
    monkeypatch.setattr(
        oc_seat, "launched_conductors",
        lambda sid, *a, **k: ([{"id": CC_COND, "root": "[ap:PRG088]", "quick": True, "ignited": True}], None),
    )
    monkeypatch.setattr(oc_seat, "inbox_watching", lambda cid: "inbox-watch-row", raising=False)
    monkeypatch.setattr(oc_seat, "claim_identity", lambda caller: (SimpleNamespace(conversation=CC_MGR, label="Manager"), None), raising=False)
    monkeypatch.setattr(
        oc_seat, "hand_to_inbox",
        lambda *a, **k: (claimed_modes.append("program"), oc_doorbell.Outcome(0, "handed to inbox"))[1],
        raising=False,
    )
    # Also spy on inbox claim if fork_wait hands to inbox via oc_inbox_agent.claim
    import oc_inbox_agent
    monkeypatch.setattr(
        oc_inbox_agent, "claim",
        lambda *a, **k: (claimed_modes.append("program"), SimpleNamespace(ok=True, message="claimed"))[1],
        raising=False,
    )
    monkeypatch.setattr(oc_seat, "live_manager_forks", lambda *a, **k: [])
    monkeypatch.setattr(oc_claude, "status", lambda sid, *a, **k: {"last_result": {"result": prose_receipt}})

    caller = SimpleNamespace(conversation=CC_MGR, label="Manager-Session-397", started=T0 - 1000)

    # (b) Absent SQLite row MUST fail closed (EXIT_ATTENTION non-zero, NO ring), even though prose has RING: AT END!
    code_absent = oc_seat.fork_wait(CC_FORK, doorbell="auto", max_s=60, caller=caller)
    assert int(code_absent) == oc_backend.EXIT_ATTENTION
    assert not isinstance(code_absent, oc_doorbell.Outcome)
    assert claimed_modes == []

    # (c) Running forks_migrate.import_inflight(..., apply=True) twice idempotently unlocks post-cutover fork_wait
    with Store.open(db_path) as store:
        first_imp = forks_migrate.import_inflight(store, since_hours=24, apply=True)
        second_imp = forks_migrate.import_inflight(store, since_hours=24, apply=True)
        assert not second_imp.get("imported")
        row = store.read("SELECT ring_mode, route_kind FROM seats_fork_reports WHERE fork_session=?", (CC_FORK,))
        assert len(row) == 1 and row[0][0] == "at_end"

    # (a) Now post-cutover fork_wait reads the committed row via Room.fork_report -> doorbell mode 'program'
    # Strip RING: AT END from prose to prove fork_wait does NOT read prose!
    def fake_wait_no_prose(sid, maximum, superseded=None, tail=None, result_text=None):
        if result_text is not None:
            result_text.append("plain text with no RING or ROUTE or Programs lines at all")
        return 0

    monkeypatch.setattr(oc_seat, "wait_any", fake_wait_no_prose)
    code_committed = oc_seat.fork_wait(CC_FORK, doorbell="auto", max_s=60, caller=caller)
    assert int(code_committed) == 0
    assert claimed_modes == ["program"], (
        f"Expected committed ring_mode='at_end' to choose doorbell mode 'program', got {claimed_modes!r}"
    )
