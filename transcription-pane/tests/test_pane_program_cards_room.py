"""Real-Store / real-Room contract regressions for transcription-pane/pane_program_cards.py (Track A)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

_PANE_DIR = str(Path(__file__).resolve().parent.parent)
_SCRIPTS_DIR = str(Path(__file__).resolve().parents[2] / "scripts")
for _p in (_PANE_DIR, _SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine.mark.schema import ensure as ensure_mark_schema
from engine.mark.store import MarkStore
from engine.prog.cards import CardsStore
from engine.prog.reports import ensure as ensure_reports_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import pane_program_cards
import pane_room
import program_cards

NOW = 1_800_000_000.0
LIVE = "[ap:LIVE01]"
ORPH = "[ap:ORPH01]"


@pytest.fixture(autouse=True)
def _repo_phone_addresses(monkeypatch, tmp_path):
    """Keep report addresses offline from repo config rather than live pane-remote.json."""
    import phone_links_server

    monkeypatch.setattr(phone_links_server, "LIVE_REMOTE_CONFIG", tmp_path / "no-live-copy.json")


@pytest.fixture
def real_card_world(tmp_path: Path):
    """Real private Store + Room.over(store) containing BOTH a paused live program and a true orphan card."""
    store = Store.open(tmp_path / "pane_cards.sqlite3", create=True)
    state_schema.ensure(store)
    ensure_mark_schema(store)
    cards = CardsStore(store, clock=lambda: NOW)
    ensure_reports_schema(store)
    marks = MarkStore(store, clock=lambda: NOW)

    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, lifecycle, paused_until, pause_why, pause_ref, started_at) "
            "VALUES (?, 'full', 'Live Program', 'open', 'forever', 'Dan asked', '[ap:WORD01]', ?)",
            (LIVE, NOW - 5000),
        )
        tx.execute(
            "INSERT INTO sessions(id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_pane_cards_prim', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
        )

    prim_env = {"OPENCODE_SESSION_ID": "ses_pane_cards_prim"}
    cards.upsert_card(
        LIVE,
        caller="ses_pane_cards_prim",
        env=prim_env,
        purpose_text="Current live program purpose.",
        purpose_at=NOW - 4000,
        purpose_by="Manager-Session-442",
        purpose_rev=1,
        purpose_why="initial",
        progress_text="50% · running",
        progress_at=NOW - 1000,
        progress_by="Conductor -001",
        updated_at=NOW - 1000,
    )
    cards.upsert_card(
        ORPH,
        caller="ses_pane_cards_prim",
        env=prim_env,
        purpose_text="Historical orphan purpose.",
        purpose_at=NOW - 9000,
        purpose_by="Manager-Session-400",
        purpose_rev=1,
        purpose_why="initial",
        progress_text="100% · done",
        progress_at=NOW - 8000,
        progress_by="Conductor -001",
        result_state="done",
        result_text="Historical orphan finished.",
        result_at=NOW - 8000,
        result_by="Conductor -001",
        updated_at=NOW - 8000,
    )

    with store.write("prog") as tx:
        for idx in range(105):
            tx.execute(
                "INSERT INTO prog_owed VALUES (?, ?, 'action', ?, 'open', 'batch', NULL, 1, ?, ?)",
                (LIVE, f"live-ow-{idx}", f"Live owed {idx}", NOW - 1000, NOW - 1000),
            )
            tx.execute("INSERT INTO prog_owed_owners VALUES (?, ?, 'dan')", (LIVE, f"live-ow-{idx}"))
        for idx in range(103):
            tx.execute(
                "INSERT INTO prog_owed VALUES (?, ?, 'decision', ?, 'open', 'batch', NULL, 1, ?, ?)",
                (ORPH, f"orph-ow-{idx}", f"Orphan owed {idx}", NOW - 8000, NOW - 8000),
            )
            tx.execute("INSERT INTO prog_owed_owners VALUES (?, ?, 'dan')", (ORPH, f"orph-ow-{idx}"))
        for idx in range(12):
            rap = f"[ap:LIV{idx:03d}]"
            rstate = "writing" if idx == 11 else "landed"
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, created_at, "
                "landed_at, landed_by, version) VALUES (?, ?, ?, 'stop', ?, ?, ?, ?, 1)",
                (
                    rap,
                    f"Live Report {idx}",
                    LIVE,
                    rstate,
                    NOW - 500 + idx,
                    None if rstate == "writing" else NOW - 400 + idx,
                    None if rstate == "writing" else "oc.sh html",
                ),
            )
            if rstate == "writing":
                tx.execute(
                    "INSERT INTO prog_report_briefs(report_ap, seq, opened_at, opened_by) VALUES (?, 1, ?, ?)",
                    (rap, NOW - 100, "ses_live_brief"),
                )
        for idx in range(11):
            rap = f"[ap:ORP{idx:03d}]"
            rstate = "writing" if idx == 10 else "landed"
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, created_at, "
                "landed_at, landed_by, version) VALUES (?, ?, ?, 'stop', ?, ?, ?, ?, 1)",
                (
                    rap,
                    f"Orphan Report {idx}",
                    ORPH,
                    rstate,
                    NOW - 600 + idx,
                    None if rstate == "writing" else NOW - 500 + idx,
                    None if rstate == "writing" else "oc.sh html",
                ),
            )
            if rstate == "writing":
                tx.execute(
                    "INSERT INTO prog_report_briefs(report_ap, seq, opened_at, opened_by) VALUES (?, 1, ?, ?)",
                    (rap, NOW - 120, "ses_orph_brief"),
                )

    marks.set_mark(f"program:{LIVE}", "star", value="1")
    marks.set_mark(f"program:{ORPH}", "star", value="1")
    room = Room.over(store, clock=lambda: NOW)
    try:
        yield store, room
    finally:
        store.close()


def test_progress_presence_truth_for_paused_live_and_true_orphan(real_card_world, monkeypatch):
    """progress() delegates to ProgramCards.load with omitted program (_UNSET), never synthetic program=None."""
    store, room = real_card_world

    # Direct _card default (_UNSET) checks for both live paused program and true orphan.
    live_card = pane_program_cards._card(room, "LIVE01")
    assert live_card is not None
    assert live_card["program_row_present"] is True
    assert live_card["title"] == "Live Program"
    assert live_card["shows"] == "paused"
    assert live_card["pause_line"].startswith("Paused · until forever")
    assert len(live_card["owed"]["items"]) == 105
    assert len(live_card["reports"]["items"]) == 11
    assert live_card["reports"]["items"][-1] == {"earlier": 2}
    assert live_card["reports"]["items"][0]["id"] == "LIV011"
    assert live_card["reports"]["items"][0]["by"] == "ses_live_brief"

    orph_card = pane_program_cards._card(room, "ORPH01")
    assert orph_card is not None
    assert orph_card["program_row_present"] is False
    assert orph_card["title"] is None
    assert orph_card["shows"] is None
    assert orph_card["pause_line"] is None
    assert len(orph_card["owed"]["items"]) == 103
    assert len(orph_card["reports"]["items"]) == 11
    assert orph_card["reports"]["items"][-1] == {"earlier": 1}
    assert orph_card["reports"]["items"][0]["id"] == "ORP010"
    assert orph_card["reports"]["items"][0]["by"] == "ses_orph_brief"

    # Spy around real ProgramCards.load while executing real progress() over the real Room.
    recorded = []
    real_load = program_cards.ProgramCards.load

    def spy_load(self, root, *args, **kwargs):
        result = real_load(self, root, *args, **kwargs)
        recorded.append((root, dict(kwargs), result))
        return result

    monkeypatch.setattr(program_cards.ProgramCards, "load", spy_load)
    payload = pane_program_cards.progress(room, ["LIVE01", "ORPH01", "NOCARD"])

    assert set(payload) == {"schemaVersion", "as_of", "progress", "reports"}
    assert [root for root, _, _ in recorded] == [LIVE, ORPH, "[ap:NOCARD]"]
    for _root, kwargs, _res in recorded:
        assert kwargs.get("room") is room
        assert kwargs.get("program", program_cards._UNSET) is program_cards._UNSET

    # Normal live program MUST be projected with program_row_present=True (fails synthetic program=None).
    live_loaded = recorded[0][2]
    assert live_loaded["program_row_present"] is True
    assert live_loaded["title"] == "Live Program"
    assert live_loaded["shows"] == "paused"
    assert live_loaded["pause_line"].startswith("Paused · until forever")

    # True orphan MUST be projected with explicit verified-absence fields.
    orph_loaded = recorded[1][2]
    assert orph_loaded["program_row_present"] is False
    assert orph_loaded["title"] is None
    assert orph_loaded["shows"] is None
    assert orph_loaded["pause_line"] is None

    # Missing card returns None and adds no progress or report line.
    assert recorded[2][2] is None
    assert payload["progress"] == {
        "LIVE01": {"text": "50% · running", "at": NOW - 1000, "by": "Conductor -001"},
        "ORPH01": {"text": "100% · done", "at": NOW - 8000, "by": "Conductor -001"},
    }
    assert set(payload["reports"]) == {"LIVE01", "ORPH01"}
    assert payload["reports"]["LIVE01"][0]["by"] == "ses_live_brief"
    assert payload["reports"]["LIVE01"][-1] == {"earlier": 2}
    assert payload["reports"]["ORPH01"][0]["by"] == "ses_orph_brief"
    assert payload["reports"]["ORPH01"][-1] == {"earlier": 1}

    # Borrowed request store remains open after progress().
    assert store.read("SELECT 1")[0][0] == 1


def test_snapshot_and_program_card_shared_loader_and_verified_program_reuse(real_card_world, monkeypatch):
    """snapshot() and program_card() reuse verified rows/None, hydrate full Owed/Reports+briefs, and preserve entry shapes."""
    store, room = real_card_world

    program_calls = []
    real_room_program = room.program

    def track_program(handle, *args, **kwargs):
        program_calls.append(handle)
        return real_room_program(handle, *args, **kwargs)

    monkeypatch.setattr(room, "program", track_program)

    snap = pane_program_cards.snapshot(room)
    assert set(snap) == {"schemaVersion", "as_of", "cores", "programs", "card_cores", "seals"}
    assert snap["cores"] == ["LIVE01", "ORPH01"]
    assert snap["card_cores"] == ["LIVE01", "ORPH01"]
    # Zero duplicate Room.program lookups during snapshot (complete drain_programs proved presence/absence).
    assert program_calls == []

    live_entry = snap["programs"]["LIVE01"]
    orph_entry = snap["programs"]["ORPH01"]
    expected_entry_keys = {
        "core", "root", "title", "kind", "shows", "lifecycle",
        "sealed", "sealed_at", "sealed_by", "pause", "starred", "card",
    }
    assert set(live_entry) == expected_entry_keys
    assert set(orph_entry) == expected_entry_keys
    assert live_entry["card"]["program_row_present"] is True
    assert live_entry["card"]["title"] == "Live Program"
    assert live_entry["card"]["shows"] == "paused"
    assert len(live_entry["card"]["owed"]["items"]) == 105
    assert live_entry["card"]["reports"]["items"][0]["by"] == "ses_live_brief"
    assert live_entry["card"]["reports"]["items"][-1] == {"earlier": 2}

    assert orph_entry["card"]["program_row_present"] is False
    assert orph_entry["card"]["title"] is None
    assert orph_entry["card"]["shows"] is None
    assert orph_entry["card"]["pause_line"] is None
    assert len(orph_entry["card"]["owed"]["items"]) == 103
    assert orph_entry["card"]["reports"]["items"][0]["by"] == "ses_orph_brief"
    assert orph_entry["card"]["reports"]["items"][-1] == {"earlier": 1}

    # Single-card route reads Room.program once per call and reuses verified row/None in _card.
    program_calls.clear()
    single_live = pane_program_cards.program_card(room, "LIVE01")
    assert program_calls == [LIVE]
    assert single_live["card"]["program_row_present"] is True
    assert len(single_live["card"]["owed"]["items"]) == 105
    assert single_live["card"]["reports"]["items"][0]["by"] == "ses_live_brief"

    program_calls.clear()
    single_orph = pane_program_cards.program_card(room, "ORPH01")
    assert program_calls == [ORPH]
    assert single_orph["card"]["program_row_present"] is False
    assert single_orph["card"]["title"] is None
    assert single_orph["card"]["shows"] is None
    assert single_orph["card"]["pause_line"] is None
    assert len(single_orph["card"]["owed"]["items"]) == 103
    assert single_orph["card"]["reports"]["items"][0]["by"] == "ses_orph_brief"

    single_missing = pane_program_cards.program_card(room, "NOCARD")
    assert single_missing["card"] is None
    assert single_missing["core"] == "NOCARD"


def test_real_reader_floor_errors_and_strict_malformed_envelopes(real_card_world):
    """Real Room unknown_coverage failures and malformed envelopes raise CardReadError loudly."""
    store, room = real_card_world

    # 1. Strict malformed-envelope boundaries at _optional_data and _card.
    for bad in (
        None,
        "bad",
        {},
        {"ok": True, "data": None},
        {"ok": True, "data": []},
        {"ok": True, "data": {}, "error": {"code": "bad"}},
        {"ok": 1, "data": {}},
        {"ok": False},
        {"ok": False, "error": "bad"},
        {"ok": False, "error": {"code": "unknown_coverage", "message": "stale"}},
    ):
        with pytest.raises(pane_program_cards.CardReadError):
            pane_program_cards._optional_data(bad, "program(LIVE01)")

    class _MalformedCardBoundaryRoom:
        def __init__(self, card_ans):
            self._card_ans = card_ans
            self.store = store

        def card(self, _handle):
            return self._card_ans

    with pytest.raises(pane_program_cards.CardReadError) as mal_exc:
        pane_program_cards._card(_MalformedCardBoundaryRoom({"ok": True, "data": None}), "LIVE01")
    assert mal_exc.value.error_code == "malformed_room_answer"

    # 2. Real Store reader-floor error: unknown_coverage preserved across progress, program_card, and snapshot.
    import sqlite3

    with sqlite3.connect(store.path) as raw_conn:
        raw_conn.execute("UPDATE engine_schema SET min_reader_version = 999 WHERE name = 'state'")
        raw_conn.commit()
    stale_room = Room.over(store, clock=lambda: NOW)

    with pytest.raises(pane_program_cards.CardReadError) as prog_exc:
        pane_program_cards.progress(stale_room, ["LIVE01"])
    assert prog_exc.value.error_code == "unknown_coverage"

    with pytest.raises(pane_program_cards.CardReadError) as single_exc:
        pane_program_cards.program_card(stale_room, "LIVE01")
    assert single_exc.value.error_code == "unknown_coverage"

    with pytest.raises(pane_room.RoomDrainError) as snap_drain_exc:
        pane_program_cards.snapshot(stale_room)
    assert snap_drain_exc.value.error_code == "unknown_coverage"

    # 3. Missing prog_cards table while programs/marks remain valid -> snapshot's _card raises CardReadError(unknown_coverage).
    with sqlite3.connect(store.path) as raw_conn:
        raw_conn.execute("UPDATE engine_schema SET min_reader_version = 0 WHERE name = 'state'")
        raw_conn.execute("DROP TABLE prog_owed_owners")
        raw_conn.execute("DROP TABLE prog_owed")
        raw_conn.execute("DROP TABLE prog_cards")
        raw_conn.commit()
    broken_card_room = Room.over(store, clock=lambda: NOW)
    with pytest.raises(pane_program_cards.CardReadError) as snap_card_exc:
        pane_program_cards.snapshot(broken_card_room)
    assert snap_card_exc.value.error_code == "unknown_coverage"
