"""Unit 8 checkpoint 8c (U8-P2 / U8-P3 / U8-P5): clean forks facade, deletions, and loud failure proofs.

Strictly offline: uses Store.memory() and tmp_path SQLite files only, installing conftest's
sqlite3.connect live-store audit guard locally so the guard stays active under --noconftest.
"""
from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path
import sqlite3

import pytest

from engine.store import Store

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"

CC_MGR = "cc-00000000-0000-4000-8000-000000000100"
CC_FORK_1 = "cc-00000000-0000-4000-8000-000000000101"
SES_FORK_2 = "ses_111111111111111111111111"
AGY_FORK_3 = "agy-00000000-0000-4000-8000-000000000108"
T0 = 1_797_300_000.0

DELETED_META_FILES = (
    "scripts/engine/meta/__init__.py",
    "scripts/engine/meta/closes.py",
    "scripts/engine/meta/export.py",
    "scripts/engine/meta/feeds.py",
    "scripts/engine/meta/fold.py",
    "scripts/engine/meta/holds.py",
    "scripts/engine/meta/index.py",
    "scripts/engine/meta/islands.py",
    "scripts/engine/meta/items.py",
    "scripts/engine/meta/kinds.py",
    "scripts/engine/meta/opencode.py",
    "scripts/engine/meta/policy.py",
    "scripts/engine/meta/records.py",
    "scripts/engine/meta/references.py",
    "scripts/engine/meta/render.py",
    "scripts/engine/meta/rules.py",
    "scripts/engine/meta/typed_migrate.py",
    "scripts/engine/meta/views.py",
    "scripts/engine/meta/vocab.py",
)

CUT_SEATS_MODULES = (
    "address",
    "batch",
    "clock",
    "duties",
    "forks_migrate",
    "handover",
    "health",
    "migrate",
    "mirror",
    "offer_wrapper",
    "policy",
    "queue",
    "recover",
    "roles",
    "tenures",
    "tenures_backfill",
    "watch",
)

DELETED_SEATS_FILES = tuple(f"scripts/engine/seats/{name}.py" for name in CUT_SEATS_MODULES)

DELETED_PROD_FILES = DELETED_META_FILES + DELETED_SEATS_FILES + ("scripts/oc_meta.py",)

DELETED_TEST_FILES = (
    "scripts/test_engine_meta.py",
    "scripts/test_engine_meta_births.py",
    "scripts/test_engine_meta_coverage.py",
    "scripts/test_engine_meta_feeds.py",
    "scripts/test_engine_meta_holds.py",
    "scripts/test_engine_meta_landings.py",
    "scripts/test_engine_meta_legs.py",
    "scripts/test_engine_meta_legs_by_kind.py",
    "scripts/test_engine_meta_lifecycle_facts.py",
    "scripts/test_engine_meta_lifetime.py",
    "scripts/test_engine_meta_opencode_card.py",
    "scripts/test_engine_meta_programs_batch.py",
    "scripts/test_engine_meta_record_typing.py",
    "scripts/test_engine_meta_seam.py",
    "scripts/test_engine_meta_snapshot.py",
    "scripts/test_engine_meta_waits.py",
    "scripts/test_meta_card1_phase.py",
    "scripts/test_meta_decider_attested.py",
    "scripts/test_meta_feeds_paging.py",
    "scripts/test_meta_hold_plan.py",
    "scripts/test_meta_opencode_before_host.py",
    "scripts/test_engine_fold.py",
    "scripts/test_engine_records.py",
    "scripts/test_engine_rules.py",
    "scripts/test_engine_kind_backfill.py",
    "scripts/test_oc_meta_records.py",
    "scripts/test_oc_meta_show.py",
    "scripts/test_engine_seats.py",
    "scripts/test_engine_batch.py",
    "scripts/test_engine_clock.py",
    "scripts/test_engine_migrate.py",
)

HELD_SIBLING_PATHS = (
    "config/delivery.toml",
    "scripts/oc_marks.py",
    "scripts/engine/mark/migrate.py",
    "scripts/engine/relay/migrate.py",
    "scripts/engine/prog/boom_migrate.py",
    "scripts/engine/desk/sweep.py",
    "scripts/systemd/oc-desk-sweep.service",
    "scripts/systemd/oc-desk-sweep.timer",
    "scripts/stallwatch",
)


@pytest.fixture(autouse=True)
def _live_engine_store_guard():
    """Keep conftest's sqlite3.connect live-store audit hook active even under --noconftest."""
    import conftest

    conftest._install_live_engine_store_guard()
    before = len(conftest._LIVE_ENGINE_STORE_OPENS)
    yield
    conftest._fail_on_live_engine_store_opens(before)


def test_deleted_8c_modules_absent_and_unimportable():
    assert len(DELETED_PROD_FILES) == 37
    assert len(DELETED_TEST_FILES) == 31
    assert not (REPO / "scripts/engine/meta").exists()
    for rel in DELETED_PROD_FILES + DELETED_TEST_FILES:
        assert not (REPO / rel).exists(), f"8c deleted path still exists: {rel}"

    for mod_name in ("engine.meta", "oc_meta") + tuple(f"engine.seats.{name}" for name in CUT_SEATS_MODULES):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(mod_name)


def test_engine_seats_init_exports_only_forks_facade():
    import engine.seats as seats_pkg
    from engine.seats import forks

    expected = {
        "FORKS_SCHEMA",
        "SCHEMA_NAME",
        "ForkReports",
        "SeatsConflict",
        "SeatsForkError",
        "SeatsInvalidForkReport",
        "ensure",
        "render_report_markdown",
    }
    assert set(seats_pkg.__all__) == expected
    for name in expected:
        assert getattr(seats_pkg, name) is getattr(forks, name)
    assert not hasattr(seats_pkg, "Seats")
    assert not hasattr(seats_pkg, "KEEP_DAYS")
    assert seats_pkg.SCHEMA_NAME == "seats.forks"
    assert hasattr(forks, "_ap")


@pytest.mark.parametrize("use_file", [False, True], ids=["memory", "tmp_file"])
def test_fork_reports_record_cas_and_reads_on_2m_store(tmp_path: Path, use_file: bool):
    from engine.seats import ForkReports, SeatsConflict, SeatsInvalidForkReport
    from engine.seats import forks

    # Verify oc_seat.py:3382 signature compatibility (including source default)
    sig = inspect.signature(forks.ForkReports.record)
    assert "source" in sig.parameters
    assert sig.parameters["source"].default == "cmd_report"
    bound = sig.bind(
        None,
        fork_session=CC_FORK_1,
        manager_session_num=420,
        manager_session_sub="a",
        manager_session_id=CC_MGR,
        fork_kind="forklift",
        route_kind="launched",
        source="cmd_report",
    )
    bound.apply_defaults()
    assert bound.arguments["source"] == "cmd_report"
    assert forks._ap("[ap:RCPT01]", "receipt_ap") == "[ap:RCPT01]"

    store = Store.open(tmp_path / "engine.sqlite3", create=True) if use_file else Store.memory()
    try:
        fr = ForkReports(store, clock=lambda: T0)

        rec1 = fr.record(
            CC_FORK_1,
            manager_session_num=420,
            manager_session_sub="a",
            manager_session_id=CC_MGR,
            fork_kind="forklift",
            route_kind="launched",
            route_summary="Launched quick program",
            ring_mode="at_end",
            ring_reason="Short run",
            receipt_ap="[ap:RCPT01]",
            human_page_ap="[ap:HUMN01]",
            programs=[
                {"program_ap": "[ap:PRG001]", "disposition": "created", "note": "Started program"},
                {"program_ap": None, "disposition": "none", "note": "No other programs"},
            ],
            expected_version=0,
            source="cmd_report",
        )
        assert rec1["fork_session"] == CC_FORK_1
        assert rec1["version"] == 1
        assert rec1["route_kind"] == "launched"
        assert rec1["ring_mode"] == "at_end"
        assert [p["seq"] for p in rec1["programs"]] == [1, 2]
        assert rec1["programs"][0]["program_ap"] == "[ap:PRG001]"

        # CAS mismatch refuses and leaves version & programs unchanged
        with pytest.raises(SeatsConflict):
            fr.record(
                CC_FORK_1,
                manager_session_num=420,
                manager_session_sub="a",
                manager_session_id=CC_MGR,
                fork_kind="forklift",
                route_kind="done",
                expected_version=99,
            )

        # Missing fork refuses non-zero expected_version
        with pytest.raises(SeatsConflict):
            fr.record(
                SES_FORK_2,
                manager_session_num=420,
                manager_session_id=CC_MGR,
                fork_kind="quick_fork",
                route_kind="done",
                expected_version=1,
            )

        # CAS match increments version 1 -> 2 and replaces program rows 1..N
        rec2 = fr.record(
            CC_FORK_1,
            manager_session_num=420,
            manager_session_sub="a",
            manager_session_id=CC_MGR,
            fork_kind="forklift",
            route_kind="done",
            route_summary="Completed",
            ring_mode="now",
            ring_reason="Ready for Dan",
            receipt_ap="[ap:RCPT01]",
            human_page_ap="[ap:HUMN01]",
            programs=[{"program_ap": "[ap:PRG001]", "disposition": "engaged", "note": "Updated"}],
            reported_at=T0 + 30.0,
            expected_version=1,
        )
        assert rec2["version"] == 2
        assert rec2["route_kind"] == "done"
        assert rec2["ring_mode"] == "now"
        assert rec2["programs"] == [
            {"seq": 1, "program_ap": "[ap:PRG001]", "disposition": "engaged", "note": "Updated"}
        ]

        # Record a second fork for filter checks (also exercises OpenCode + Antigravity syntax-only session IDs)
        fr.record(
            AGY_FORK_3,
            manager_session_num=421,
            manager_session_id=SES_FORK_2,
            fork_kind="quick_fork",
            route_kind="steered",
            receipt_ap="[ap:RCPT02]",
            programs=[{"program_ap": "[ap:PRG002]", "disposition": "resumed", "note": "Steered"}],
            reported_at=T0 + 60.0,
        )

        # Validation refusals write nothing
        for bad_kwargs in (
            dict(fork_session="not-a-session", manager_session_num=421, manager_session_id=CC_MGR,
                 fork_kind="quick_fork", route_kind="done"),
            dict(fork_session=SES_FORK_2, manager_session_num=421, manager_session_id=CC_MGR,
                 fork_kind="quick_fork", route_kind="done", receipt_ap="not-an-ap"),
            dict(fork_session=SES_FORK_2, manager_session_num=421, manager_session_id=CC_MGR,
                 fork_kind="quick_fork", route_kind="bogus_route"),
            dict(fork_session=SES_FORK_2, manager_session_num=421, manager_session_id=CC_MGR,
                 fork_kind="quick_fork", route_kind="done", ring_mode="later"),
        ):
            with pytest.raises(SeatsInvalidForkReport):
                fr.record(**bad_kwargs)
        assert ForkReports.get(store, SES_FORK_2) is None

        # ForkReports.get & ForkReports.list_reports match the exact committed SQLite rows
        # (Room.fork_report / Room.fork_reports parity runs in test_engine_room_retained_answers.py once 8b
        # removes engine/mark/addresses.py:9's deleted engine.seats.address import; Conductor ruling [ap:ISQP08].)
        with pytest.raises(sqlite3.OperationalError):
            store.read("SELECT 1 FROM engine_events")
        schema_rows = store.read("SELECT version FROM engine_schema WHERE name = 'seats.forks'")
        assert [tuple(r) for r in schema_rows] == [(1,)]

        raw_report = store.read("SELECT * FROM seats_fork_reports WHERE fork_session = ?", (CC_FORK_1,))
        assert len(raw_report) == 1
        raw_programs = store.read(
            "SELECT seq, program_ap, disposition, note FROM seats_fork_programs "
            "WHERE fork_session = ? ORDER BY seq",
            (CC_FORK_1,),
        )
        expected_cc1 = {**dict(raw_report[0]), "programs": [dict(item) for item in raw_programs]}
        got = ForkReports.get(store, CC_FORK_1)
        assert got == rec2
        assert got == expected_cc1

        by_mgr = ForkReports.list_reports(store, manager_session_num=420)
        assert [r["fork_session"] for r in by_mgr] == [CC_FORK_1]
        assert by_mgr[0] == expected_cc1

        by_prog = ForkReports.list_reports(store, program_ap="[ap:PRG002]")
        assert [r["fork_session"] for r in by_prog] == [AGY_FORK_3]
        assert by_prog[0]["programs"] == [
            {"seq": 1, "program_ap": "[ap:PRG002]", "disposition": "resumed", "note": "Steered"}
        ]
    finally:
        store.close()


def test_fork_reports_get_and_list_reports_fail_loudly_without_table_exists_probe():
    from engine.seats import ForkReports

    store = Store.memory()
    try:
        # Schema seats.forks was NOT ensured on this fresh store: reads must fail loudly, never return None/[]
        with pytest.raises(sqlite3.OperationalError):
            ForkReports.get(store, CC_FORK_1)
        with pytest.raises(sqlite3.OperationalError):
            ForkReports.list_reports(store)
    finally:
        store.close()

    # Static source & AST inspection on both kept engine/seats files
    forbidden_substrings = (
        "table_exists",
        "sqlite_master",
        "tx.event",
        "record_kind",
        "activity-YYYY-MM.jsonl",
        ".backend",
    )
    for rel in ("scripts/engine/seats/__init__.py", "scripts/engine/seats/forks.py"):
        src = (REPO / rel).read_text(encoding="utf-8")
        for token in forbidden_substrings:
            assert token not in src, f"forbidden token {token!r} found in {rel}"
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in ("table_exists", "event", "backend"), (
                    f"forbidden attribute .{node.attr} in {rel}:{node.lineno}"
                )


def test_render_report_markdown_deterministic_and_refuses_missing_route_kind():
    from engine.seats import ForkReports, SeatsInvalidForkReport, render_report_markdown

    store = Store.memory()
    try:
        rec = ForkReports(store, clock=lambda: T0).record(
            CC_FORK_1,
            manager_session_num=420,
            manager_session_id=CC_MGR,
            fork_kind="forklift",
            route_kind="launched",
            route_summary="Launched quick program",
            ring_mode="at_end",
            ring_reason="Short run",
            receipt_ap="[ap:RCPT01]",
            human_page_ap="[ap:HUMN01]",
            pending_program_ap="[ap:PEND01]",
            pending_reason="Awaiting lock",
            programs=[
                {"program_ap": "[ap:PRG001]", "disposition": "created", "note": "Started program"},
            ],
        )
    finally:
        store.close()

    md1 = render_report_markdown(rec)
    md2 = render_report_markdown(rec)
    assert md1 == md2
    assert md1.startswith("[ap:RCPT01]\nROUTE: LAUNCHED · Launched quick program → [ap:PEND01] (pending)\n")
    assert "Awaiting lock\n" in md1
    assert "For the human → [ap:HUMN01]\n" in md1
    assert "RING: AT END · Short run\n" in md1
    assert "Programs:\n- created [ap:PRG001] · Started program\n" in md1
    assert "Worker:" not in md1

    # Missing, None, blank, or non-string route_kind must refuse loudly (zero silent "done" default)
    for bad in ({}, {"route_kind": None}, {"route_kind": ""}, {"route_kind": "   "}, {"route_kind": 42}):
        with pytest.raises(SeatsInvalidForkReport, match="route_kind is required"):
            render_report_markdown(bad)

    # Unrecognized non-empty ring_mode must refuse loudly (zero silent "AT END" fallback)
    with pytest.raises(SeatsInvalidForkReport, match="ring_mode"):
        render_report_markdown({"route_kind": "done", "ring_mode": "later"})


def test_held_sibling_files_preserved():
    # Each formerly held sibling path was subsequently removed by its own D2 checkpoint
    # (4h delivery.toml, 8a desk/sweep, 8c-o3 boom_migrate, 8c-o4 oc_marks & mark/migrate,
    # 8c-o5 relay/migrate, 8c-o6 stallwatch), while the kept D2 sibling stores remain intact.
    for rel in HELD_SIBLING_PATHS:
        assert not (REPO / rel).exists(), f"retired sibling path still exists: {rel}"
    for kept in (
        "scripts/engine/desk/store.py",
        "scripts/engine/mark/store.py",
        "scripts/engine/relay/store.py",
        "scripts/engine/prog/boom.py",
    ):
        assert (REPO / kept).exists(), f"kept sibling authority missing: {kept}"
