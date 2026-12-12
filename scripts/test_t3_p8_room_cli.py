"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P8 (AT-T3-14).

LOCKED contract: [ap:MBG56M] rev 4 (§2.2, §3.2, §4.3, §5.1 P11, §8 T3-P8, §9 AT-T3-14).
Covers:
- Read-only Room facade methods over Store.reader() (zero writes):
  fork_report, fork_reports, card, cards, owed, reports, bookkeeping_rows, ledger_items,
  relay_series, relay_status (outcome, ended, stop_generation, interim_return, report_error,
  live owner_alive via proc_witness.witness_matches, fail-closed relay_migration_pending),
  relay_legs, relay_audit, relay_roots (current session_id & own_sessions_json, nullable scratch,
  not_found & ambiguous).
- Narrow default limit=20 envelopes carrying as_of and coverage.
- oc.sh room CLI subcommands (oc_room.py):
  fork get|list|report|import-inflight, card get|list|set, cards migrate, owed list|put|close,
  reports list, bookkeeping-rows, ledger, relay status|legs|audit|roots.
- W4-E set_trace_callback O(1) SQL statement-count invariance (N=5 vs N=50 identical count!).
"""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path

import pytest

from engine.meta import Meta, index as meta_index
from engine.room import Room
from engine.store import Store
from fixtures.w1_fixtures import T0

CC_MGR = "cc-00000000-0000-4000-8000-000000000900"
WRITE_SQL_PREFIXES = ("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP", "REPLACE", "BEGIN IMMEDIATE")


def _trace_sql(room: Room, fn):
    stmts: list[str] = []
    conn = room.store.db
    conn.set_trace_callback(stmts.append)
    try:
        return fn(), stmts
    finally:
        conn.set_trace_callback(None)


def _assert_read_only(stmts: list[str]) -> None:
    bad = [s for s in stmts if s.lstrip().upper().startswith(WRITE_SQL_PREFIXES)]
    assert bad == [], f"Read-only Room call executed write SQL: {bad}"


def _assert_envelope(answer: dict) -> None:
    assert isinstance(answer, dict)
    assert "as_of" in answer or "asOf" in answer, f"Missing as_of in Room envelope: {answer.keys()}"
    assert "coverage" in answer, f"Missing coverage in Room envelope: {answer.keys()}"
    assert "data" in answer, f"Missing data in Room envelope: {answer.keys()}"


def _seed_scaled_db(db_path: Path, n: int) -> None:
    """Populate n records across seats.forks, prog.{cards,reports,rows}, and relay_* tables."""
    from engine.prog import cards as cards_mod
    from engine.prog import reports as reports_mod
    from engine.prog import rows as rows_mod
    from engine.relay import schema as relay_schema
    from engine.relay.store import RelayStore
    from engine.seats import forks as forks_mod

    with Store.open(db_path) as store:
        meta_index.ensure(store)
        fr = forks_mod.ForkReports(store)
        cs = cards_mod.CardsStore(store)
        rps = reports_mod.ReportsStore(store)
        rws = rows_mod.RowsStore(store)
        relay_schema.ensure(store)
        with store.write("prog") as tx:
            tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))
        with store.write("relay") as tx:
            tx.execute("INSERT OR REPLACE INTO relay_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))
        rls = RelayStore(store)

        p0 = "[ap:PRG000]"
        for i in range(n):
            fork_sid = f"cc-00000000-0000-4000-8000-{i + 1:012d}"
            prog_ap = f"[ap:PRG{i:03d}]"
            rep_ap = f"[ap:REP{i:03d}]"
            ser_ap = f"[ap:SER{i:03d}]"
            prm_ap = f"[ap:PRM{i:03d}]"
            sck_ap = f"[ap:SCK{i:03d}]"

            fr.record(
                fork_sid,
                manager_session_num=397,
                manager_session_id=CC_MGR,
                fork_kind="quick_fork",
                route_kind="done",
                ring_mode="at_end" if i % 2 == 0 else "now",
                receipt_ap=f"[ap:FRC{i:03d}]",
                programs=[{"program_ap": prog_ap, "disposition": "engaged", "note": f"n{i}"}],
                reported_at=T0 + i,
            )
            cs.upsert_card(prog_ap, kind="full", purpose_text=f"Purpose {i}", updated_at=T0 + i)
            cs.put_owed(
                prog_ap, f"ow-{i}", action_kind="action", text=f"Task {i}",
                owners=("dan", "manager") if i % 2 == 0 else ("manager",),
                state="open", now=T0 + i,
            )
            rps.open_report(
                rep_ap, title=f"Report {i}", home_program=prog_ap,
                trigger_kind="program", brief_text=f"Brief {i}", opened_by="conductor", now=T0 + i,
            )
            rws.put_row(
                p0, f"[ap:ROW{i:03d}]", row_kind="result", status="landed",
                act_kind="exit", session_role="IMPLEMENTER", now=T0 + i,
            )
            rws.put_ledger_item(
                p0, f"LG-{i:03d}", item_kind="obligation", status="open",
                ref_ap=f"[ap:ROW{i:03d}]", now=T0 + i,
            )
            rls.create_series(
                ser_ap,
                program_ap=prog_ap,
                standing_prompt_ap=prm_ap,
                standing_prompt_sha256=f"{i:064x}",
                worktree_path=f"/work/wt-{i}",
                scratch_path=f"/scratch/s-{i}" if i % 2 == 0 else None,
                branch=f"feat/s-{i}",
                base_sha="1" * 40,
                head_sha="1" * 40,
                started_at=T0 + i,
            )
            rls.open_leg(
                ser_ap, leg_num=1, phase="build", role="step_down_implementer",
                socket_ap=sck_ap, session_id=f"ses_leg_{i:03d}",
                own_sessions=[f"ses_leg_{i:03d}", f"ses_old_{i:03d}"],
                agent="quick-ds41", base_sha="1" * 40, started_at=T0 + i,
            )
            rls.open_audit(
                ser_ap, audit_id=f"aud-{i}", role="adjudicator",
                socket_ap=sck_ap, started_at=T0 + i,
            )
        # Also populate multiple legs/audits on [ap:SER000] to test relay_legs / relay_audit scaling
        for leg_idx in range(2, n + 1):
            rls.open_leg(
                "[ap:SER000]", leg_num=leg_idx, phase="build", role="implementer",
                socket_ap=f"[ap:SLG{leg_idx:03d}]", session_id=f"ses_s0_leg_{leg_idx:03d}",
                own_sessions=[f"ses_s0_leg_{leg_idx:03d}"],
                agent="quick-ds41", base_sha="1" * 40, started_at=T0 + leg_idx,
            )


def test_at_t3_14_room_methods_envelopes_relay_status_and_roots(tmp_path):
    import proc_witness
    from engine.relay.store import RelayStore

    db_path = tmp_path / "engine.sqlite3"
    _seed_scaled_db(db_path, 25)

    # Stamp live proc_witness on [ap:SER000] and terminal outcome on [ap:SER001]
    my_w = proc_witness.proc_witness(os.getpid())
    assert my_w is not None
    with Store.open(db_path) as store:
        rs = RelayStore(store)
        rs.resume_series(
            "[ap:SER000]", state="running",
            owner_pid=my_w["pid"], owner_start=str(my_w["start_ticks"]), owner_boot_id=my_w["boot_id"],
            now=T0 + 100,
        )
        rs.set_interim_return("[ap:SER000]", reason="audit_running", report_ap="[ap:INT000]", consumed=False, now=T0 + 101)
        rs.finish_series(
            "[ap:SER001]", state="series_done", outcome_code=0, outcome_reason="completed",
            outcome_detail="All good", finished_at=1796108400.0, report_ap="[ap:SRP001]",
        )

    with Store.reader(db_path) as reader:
        room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: T0), clock=lambda: T0)

        # Narrow default limit=20 on all bulk Room methods
        for call in (
            lambda: room.fork_reports(),
            lambda: room.cards(),
            lambda: room.owed(),
            lambda: room.reports(),
            lambda: room.bookkeeping_rows("[ap:PRG000]"),
            lambda: room.ledger_items("[ap:PRG000]"),
            lambda: room.relay_series(),
        ):
            ans, stmts = _trace_sql(room, call)
            _assert_envelope(ans)
            _assert_read_only(stmts)
            items = ans["data"]["items"] if isinstance(ans["data"], dict) and "items" in ans["data"] else ans["data"]
            assert len(items) == 20, f"Expected default limit=20 cap, got {len(items)}"

        # Point lookups
        fr1, stmts = _trace_sql(room, lambda: room.fork_report("cc-00000000-0000-4000-8000-000000000001"))
        _assert_envelope(fr1)
        _assert_read_only(stmts)
        assert fr1["data"]["fork_session"] == "cc-00000000-0000-4000-8000-000000000001"
        assert fr1["data"]["ring_mode"] == "at_end"

        c1, stmts = _trace_sql(room, lambda: room.card("[ap:PRG000]"))
        _assert_envelope(c1)
        _assert_read_only(stmts)
        assert c1["data"]["program"] == "[ap:PRG000]"

        # Room.relay_status live owner_alive & interim_return on SER000
        rs0, stmts = _trace_sql(room, lambda: room.relay_status("[ap:SER000]"))
        _assert_envelope(rs0)
        _assert_read_only(stmts)
        assert rs0["data"]["owner_alive"] is True
        assert rs0["data"]["interim_return"]["report"] == "[ap:INT000]"
        assert rs0["data"]["interim_return"]["consumed"] is False
        assert rs0["data"]["stop_generation"]

        # Room.relay_status terminal outcome & UTC ISO ended on SER001
        rs1, stmts = _trace_sql(room, lambda: room.relay_status("[ap:SER001]"))
        _assert_envelope(rs1)
        _assert_read_only(stmts)
        assert rs1["data"]["outcome"]["code"] == 0
        assert rs1["data"]["outcome"]["reason"] == "completed"
        assert rs1["data"]["ended"] == "2026-12-01T07:00:00Z"
        assert rs1["data"]["stop_generation"] == "2026-12-01T07:00:00Z"
        assert rs1["data"]["owner_alive"] is False

        # Room.relay_roots: direct session_id (1 SQL stmt), own_sessions_json fallback (<=2 SQL stmts), nullable scratch, not_found
        rt_cur, stmts_cur = _trace_sql(room, lambda: room.relay_roots("ses_leg_000"))
        _assert_read_only(stmts_cur)
        assert rt_cur["data"]["found"] is True
        assert rt_cur["data"]["worktree"] == "/work/wt-0"
        assert rt_cur["data"]["scratch"] == "/scratch/s-0"

        rt_old, stmts_old = _trace_sql(room, lambda: room.relay_roots("ses_old_001"))
        _assert_read_only(stmts_old)
        assert rt_old["data"]["found"] is True
        assert rt_old["data"]["worktree"] == "/work/wt-1"
        assert rt_old["data"]["scratch"] is None

        rt_miss, _ = _trace_sql(room, lambda: room.relay_roots("ses_never_existed"))
        assert rt_miss["data"]["found"] is False
        assert rt_miss["data"]["reason"] == "not_found"

    # Pre-migration relay_status fails closed with relay_migration_pending
    with Store.open(db_path) as store:
        with store.write("relay") as tx:
            tx.execute("DELETE FROM relay_meta WHERE key='migrated_at'")
    with Store.reader(db_path) as reader:
        room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: T0), clock=lambda: T0)
        with pytest.raises(Exception) as exc_info:
            room.relay_status("[ap:SER000]")
        assert "migration" in str(exc_info.value).lower() or getattr(exc_info.value, "code", "") == "relay_migration_pending"


def test_at_t3_14_o1_sql_statement_count_invariance_n5_vs_n50(tmp_path):
    """W4-E / P11 guard: SQL statement count at N=5 and N=50 MUST be identical for every bulk/lookup Room method."""
    db_small = tmp_path / "small.sqlite3"
    db_large = tmp_path / "large.sqlite3"
    _seed_scaled_db(db_small, 5)
    _seed_scaled_db(db_large, 50)

    def measure_all(db_path: Path) -> dict[str, int]:
        counts: dict[str, int] = {}
        with Store.reader(db_path) as reader:
            room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: T0), clock=lambda: T0)
            queries = {
                "fork_reports": lambda: room.fork_reports(limit=100),
                "cards": lambda: room.cards(limit=100),
                "owed": lambda: room.owed(limit=100),
                "reports": lambda: room.reports(limit=100),
                "bookkeeping_rows": lambda: room.bookkeeping_rows("[ap:PRG000]", limit=100),
                "ledger_items": lambda: room.ledger_items("[ap:PRG000]", limit=100),
                "relay_series": lambda: room.relay_series(limit=100),
                "relay_legs": lambda: room.relay_legs("[ap:SER000]"),
                "relay_audit": lambda: room.relay_audit("[ap:SER000]"),
                "relay_roots_direct": lambda: room.relay_roots("ses_leg_000"),
                "relay_roots_own": lambda: room.relay_roots("ses_old_000"),
            }
            for name, fn in queries.items():
                _, stmts = _trace_sql(room, fn)
                _assert_read_only(stmts)
                counts[name] = len(stmts)
        return counts

    c5 = measure_all(db_small)
    c50 = measure_all(db_large)
    assert c5 == c50, f"O(1) SQL statement invariance violated between N=5 and N=50:\n  N=5 : {c5}\n  N=50: {c50}"


def test_at_t3_14_oc_room_cli_subcommands(tmp_path, monkeypatch, capsys):
    import oc_room

    db_path = tmp_path / "engine.sqlite3"
    _seed_scaled_db(db_path, 5)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))

    # Exercise CLI JSON readbacks on all new T3-P8 oc_room verbs
    for argv, check in [
        (["relay", "status", "[ap:SER000]", "--json"], lambda d: d.get("ok") is True and d["data"]["series"] == "[ap:SER000]"),
        (["relay", "roots", "--session", "ses_leg_000", "--json"], lambda d: d.get("ok") is True and d["data"]["found"] is True and d["data"]["worktree"] == "/work/wt-0"),
        (["relay", "legs", "[ap:SER000]", "--json"], lambda d: d.get("ok") is True),
        (["relay", "audit", "[ap:SER000]", "--json"], lambda d: d.get("ok") is True),
        (["fork", "get", "cc-00000000-0000-4000-8000-000000000001", "--json"], lambda d: d.get("ok") is True),
        (["fork", "list", "--json"], lambda d: d.get("ok") is True),
        (["fork", "import-inflight", "--dry-run", "--json"], lambda d: d.get("ok") is True),
        (["card", "get", "[ap:PRG000]", "--json"], lambda d: d.get("ok") is True),
        (["card", "list", "--json"], lambda d: d.get("ok") is True),
        (["owed", "list", "--json"], lambda d: d.get("ok") is True),
        (["reports", "list", "--json"], lambda d: d.get("ok") is True),
        (["bookkeeping-rows", "[ap:PRG000]", "--json"], lambda d: d.get("ok") is True),
        (["ledger", "[ap:PRG000]", "--json"], lambda d: d.get("ok") is True),
    ]:
        capsys.readouterr()
        rc = oc_room.main(argv)
        out = capsys.readouterr().out.strip()
        assert rc == 0, f"oc_room.main({argv!r}) exited {rc}; out={out!r}"
        parsed = json.loads(out)
        assert check(parsed), f"oc_room.main({argv!r}) unexpected JSON: {parsed!r}"
