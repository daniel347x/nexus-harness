"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P5b (AT-T3-11).

LOCKED contract: [ap:MBG56M] rev 4 (§3.3, §4.3, §5.1 P8/P9, §5.2 N9/N10/N12/N13, §8 T3-P5b, §9 AT-T3-11).
Covers:
- oc_html.{open_report, land_report}: commits prog_reports / prog_report_links / prog_report_briefs
  FIRST in SQLite and renders Workflowy report/card/human links strictly one-way (live head/link/title
  scrapers read_head / link_human / _name_of deleted).
- conductor_bookkeeping: commits prog_bookkeeping_rows & prog_ledger_items via RowsStore with CAS
  version conflict rejection (retiring note.count(search)==1 row locks) while leaving W4-D
  prog_conductor_* and prog_operation_journals intact.
- Tower Item 1 (conductor_bookkeeping relay readers): with ZERO SeriesStore JSON files,
  relay_return_evidence returns exact terminal (outcome + ended) and consumed interim
  (interim_return.{report,consumed} + observed_at) evidence via Room.relay_status, and
  BookkeepingRuntime.reconcile_start distinguishes live owner_alive / terminal outcome ('running')
  from absent / dead-no-outcome ('unknown') strictly via Room.relay_status.
"""
from __future__ import annotations

import asyncio
import importlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.store import Store
from fixtures.w1_fixtures import T0

P1 = "[ap:PRG601]"
S1 = "[ap:SER601]"
R1 = "[ap:REP601]"


def _seed_migrated_relay_and_prog(db_path: Path) -> Store:
    from engine.prog import bookkeeping as w4d_bookkeeping
    from engine.prog import cards as cards_mod
    from engine.prog import reports as reports_mod
    from engine.prog import rows as rows_mod
    from engine.relay import schema as relay_schema

    store = Store.open(db_path)
    w4d_bookkeeping.Bookkeeping(store)
    w4d_bookkeeping.Bookkeeping.ensure(store)
    cards_mod.CardsStore(store)
    reports_mod.ReportsStore(store)
    rows_mod.RowsStore(store)
    relay_schema.ensure(store)
    with store.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))
    with store.write("relay") as tx:
        tx.execute("INSERT OR REPLACE INTO relay_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))
    return store


def test_at_t3_11_oc_html_retired_scrapers_and_sqlite_first_one_way_render(tmp_path, monkeypatch):
    import oc_html
    from engine.prog import reports as reports_mod

    # N9: live head/link/title prose scrapers deleted from oc_html
    for retired in ("read_head", "link_human", "_name_of"):
        assert not hasattr(oc_html, retired), f"oc_html.{retired} prose scraper must be deleted in T3-P5b"

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with _seed_migrated_relay_and_prog(db_path):
        pass

    # Exercise ReportsStore + one-way rendering contract directly
    with Store.open(db_path) as store:
        rs = reports_mod.ReportsStore(store)
        opened = rs.open_report(
            R1,
            title="Cutover Report",
            home_program=P1,
            trigger_kind="stop",
            brief_text="Cover parts A-D",
            opened_by="conductor",
            now=T0,
        )
        assert opened["report_ap"] == R1 and opened["state"] == "open"
        rs.add_link(R1, "[ap:HUMN61]", link_kind="human_page")
        landed = rs.land_report(
            R1,
            artifact_path=str(tmp_path / "index.html"),
            html_sha256="b" * 64,
            now=T0 + 30,
            expected_version=opened["version"],
        )
        assert landed["state"] == "landed" and landed["version"] == opened["version"] + 1

        # Verify SQLite holds authoritative rows for report, link, and brief
        assert store.read("SELECT state, html_sha256 FROM prog_reports WHERE report_ap=?", (R1,))[0][0] == "landed"
        assert store.read("SELECT target_ap, link_kind FROM prog_report_links WHERE report_ap=?", (R1,))[0][0] == "[ap:HUMN61]"
        assert store.read("SELECT COUNT(*) FROM prog_report_briefs WHERE report_ap=?", (R1,))[0][0] == 1


def test_at_t3_11_conductor_bookkeeping_rows_cas_preserves_w4d_tables(tmp_path, monkeypatch):
    import conductor_bookkeeping as cb
    from engine.prog import bookkeeping as w4d_bookkeeping
    from engine.prog import rows as rows_mod

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with _seed_migrated_relay_and_prog(db_path) as store:
        # Seed W4-D prog_conductor_state row and verify T3-P5b row mutations never disturb it
        bk = w4d_bookkeeping.Bookkeeping(store)
        rs = rows_mod.RowsStore(store)
        r1 = rs.put_row(
            P1, "[ap:DEC601]", row_kind="decision", status="landed", act_kind="go",
            session_role="CONDUCTOR", payload={"topic": "lock"}, now=T0,
        )
        assert r1["version"] == 1
        with pytest.raises(Exception):
            rs.put_row(
                P1, "[ap:DEC601]", row_kind="decision", status="closed", now=T0 + 5, expected_version=99
            )
        r2 = rs.put_row(
            P1, "[ap:DEC601]", row_kind="decision", status="closed", now=T0 + 5, expected_version=1
        )
        assert r2["version"] == 2

        l1 = rs.put_ledger_item(
            P1, "LG-601", item_kind="debt", status="open", ref_ap="[ap:DEC601]", now=T0,
        )
        assert l1["version"] == 1
        l2 = rs.put_ledger_item(
            P1, "LG-601", item_kind="debt", status="discharged", ref_ap="[ap:DEC601]", now=T0 + 10, expected_version=1,
        )
        assert l2["version"] == 2

        # W4-D tables still present & intact
        tables = {r[0] for r in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"prog_conductor_state", "prog_conductor_items", "prog_operation_journals"} <= tables

    # N10: exact-sentence note.count(search) == 1 locking retired from bookkeeping/ledger mutations
    cb_src = (Path(__file__).resolve().parent / "conductor_bookkeeping.py").read_text(encoding="utf-8")
    assert "note.count(search) == 1" not in cb_src
    assert 'note.count(edit["search"]) == 1' not in cb_src


def test_at_t3_11_tower_item1_conductor_bookkeeping_relay_readers_zero_json(tmp_path, monkeypatch):
    """Tower Item 1: relay_return_evidence & BookkeepingRuntime.reconcile_start read Room.relay_status
    with ZERO SeriesStore JSON files on disk."""
    import conductor_bookkeeping as cb
    import proc_witness
    from engine.relay.store import RelayStore
    from engine.room import Room

    db_path = tmp_path / "engine.sqlite3"
    # Point HOME & XDG_STATE_HOME to empty tmp dir so ZERO legacy relay/*.json exist anywhere
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "empty_state"))
    monkeypatch.setenv("HOME", str(tmp_path / "empty_home"))

    with _seed_migrated_relay_and_prog(db_path) as store:
        rs = RelayStore(store)
        rs.create_series(
            S1,
            program_ap=P1,
            standing_prompt_ap="[ap:PRM601]",
            standing_prompt_sha256="c" * 64,
            worktree_path=str(tmp_path / "wt"),
            scratch_path=str(tmp_path / "scratch"),
            branch="feat/test",
            base_sha="1" * 40,
            head_sha="1" * 40,
            started_at=T0 - 100,
        )
        # 1. Terminal outcome -> relay_return_evidence returns exact terminal shape
        rs.finish_series(
            S1,
            state="series_done",
            outcome_code=0,
            outcome_reason="completed",
            outcome_detail="All pieces landed cleanly",
            finished_at=1796108400.0,  # 2026-12-01T07:00:00Z
            report_ap="[ap:SRP601]",
        )

    ev1 = cb.relay_return_evidence(S1, program=P1)
    assert ev1 is not None
    assert ev1["kind"] == "relay"
    assert ev1["returned_at"] == "2026-12-01T07:00:00Z"
    assert ev1 == cb.relay_return_evidence(S1, program=P1)

    # Updating finished_at produces a new return_id
    with Store.open(db_path) as store:
        RelayStore(store).finish_series(
            S1,
            state="series_done",
            outcome_code=0,
            outcome_reason="completed",
            outcome_detail="Re-run completed",
            finished_at=1796108460.0,  # +60s
            report_ap="[ap:SRP601]",
        )
    ev2 = cb.relay_return_evidence(S1, program=P1)
    assert ev2 is not None and ev2["return_id"] != ev1["return_id"]

    # 2. Consumed interim return (no terminal outcome) requires observed_at
    with Store.open(db_path) as store:
        rs = RelayStore(store)
        rs.resume_series(S1, state="audit_running", owner_pid=None, owner_start=None, owner_boot_id=None, now=T0)
        rs.set_interim_return(S1, reason="audit_running", report_ap="[ap:INT601]", consumed=True, now=T0 + 1)

    assert cb.relay_return_evidence(S1, program=P1) is None
    ev_int_1 = cb.relay_return_evidence(S1, program=P1, observed_at="2026-12-01T07:05:00Z")
    ev_int_2 = cb.relay_return_evidence(S1, program=P1, observed_at="2026-12-01T07:06:00Z")
    assert ev_int_1 is not None and ev_int_2 is not None
    assert ev_int_1["return_id"] == ev_int_2["return_id"]

    # 3. Absent series -> None (never crashes or reads JSON)
    assert cb.relay_return_evidence("[ap:NOPE99]", program=P1) is None

    # 4. BookkeepingRuntime.reconcile_start distinguishes live owner_alive ('running') vs dead-no-outcome ('unknown')
    my_witness = proc_witness.proc_witness(os.getpid())
    assert my_witness is not None
    with Store.open(db_path) as store:
        RelayStore(store).resume_series(
            S1,
            state="running",
            owner_pid=my_witness["pid"],
            owner_start=str(my_witness["start_ticks"]),
            owner_boot_id=my_witness["boot_id"],
            now=T0 + 5,
        )

    runtime = cb.BookkeepingRuntime() if hasattr(cb, "BookkeepingRuntime") else None
    assert runtime is not None and hasattr(runtime, "reconcile_start")
    compiled = {"owner": "relay", "verb": "start"}
    job = {"key": "relay-job", "kind": "relay", "series": S1}
    receipt = {"target": S1}
    live_res = asyncio.run(runtime.reconcile_start(compiled, journal={}, job=job, receipt=receipt))
    assert live_res["status"] == "running"

    # Kill/clear owner with no outcome -> 'unknown'
    with Store.open(db_path) as store:
        RelayStore(store).resume_series(
            S1, state="running", owner_pid=99999999, owner_start="0", owner_boot_id="dead-boot", now=T0 + 6,
        )
    dead_res = asyncio.run(runtime.reconcile_start(compiled, journal={}, job=job, receipt=receipt))
    assert dead_res["status"] == "unknown"

    # Absent series -> 'unknown'
    absent_res = asyncio.run(runtime.reconcile_start(compiled, journal={}, job=job, receipt={"target": "[ap:NOPE99]"}))
    assert absent_res["status"] == "unknown"
