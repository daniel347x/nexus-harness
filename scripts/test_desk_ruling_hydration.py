"""Range 4A real-owner tests: ONE hydrate_rulings projection and honest CLI/memory/App presentation (R4.4).

Exercises real private Store + Desk + Room + oc_desk + memory.desk_records + transcription-pane DeskHistory
owners against isolated tmp_path databases (zero SQLite/Room/Desk doubles, zero live state I/O).
"""
from __future__ import annotations

import importlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

import oc_desk
from engine.desk import Desk, schema as desk_schema
from engine.desk.store import _advance_ruling_tx, _iso
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
from memory import desk_records as records

REPO = Path(__file__).resolve().parent.parent
PANE_DIR = REPO / "transcription-pane"
if str(PANE_DIR) not in sys.path:
    sys.path.insert(0, str(PANE_DIR))

import desk_history as app_desk_history  # noqa: E402

NOW_MS = 1_797_600_000_000  # 2026-12-18T13:20:00Z
NOW_S = NOW_MS / 1000.0
PASSED_AT_S = 1_797_600_060.0  # 2026-12-18T13:21:00Z
PASSED_AT_ISO = _iso(int(round(PASSED_AT_S * 1000)))
RUN_ID = "DK-20261218-132000"


def _make_cfg(tmp_path: Path, store_path: Path) -> dict[str, Any]:
    return {
        "engine_store_path": str(store_path),
        "state_dir": str(tmp_path / "mem-state"),
        "cache_dir": str(tmp_path / "mem-cache"),
        "index_path": str(tmp_path / "mem-cache" / "index.sqlite3"),
        "nexus_data": str(tmp_path / "nexus-data"),
        "fresh_days": 30,
        "workflowy": {"permission_page": "[ap:9CZAZP]", "desk_page": "[ap:DGIFE2]"},
        "desk_reports": {"dock": None, "writer": None, "for": []},
    }


def _insert_message(
    tx: Any,
    *,
    mid: int,
    key: str,
    kind: str,
    sender: str,
    to: str,
    state: str,
    created_at: float = NOW_S - 60.0,
    passed_at: float | None = None,
    returned_why: str | None = None,
    reply_to: int | None = None,
) -> int:
    tx.execute(
        """INSERT INTO messages (
            id, key, kind, sender, "to", body, reply_to, wake, delivery,
            created_at, state, passed_to, claims, passed_at, returned_why
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'now', 'steer', ?, ?, ?, ?, ?, ?)""",
        (
            mid,
            key,
            kind,
            sender,
            to,
            f"Body for M-{mid}",
            reply_to,
            created_at,
            state,
            to if state == "passed" else None,
            1 if state in ("passing", "passed") else 0,
            passed_at,
            returned_why,
        ),
    )
    return mid


def _insert_ruling(
    tx: Any,
    *,
    ruling_id: str,
    item_ref: str,
    outcome: str = "settled",
    state: str = "active",
    deliver: str | None = "answer",
    root_message_id: int | None = 1,
    answer_message_id: int | None = None,
    found_answer_id: int | None = None,
    ruling_message_id: int | None = None,
    legacy_imported: int = 0,
    written_at_ms: int = NOW_MS,
    program_ap: str = "[ap:PRG4A1]",
    extra: dict[str, Any] | None = None,
    title: str | None = None,
) -> str:
    tx.execute(
        """INSERT INTO desk_rulings (
            ruling_id, run_id, item_ref, inbox_n, program_ap, outcome, state,
            authority_actor, bar_json, bar_met, undoable, show_dan, desk_label,
            written_by, written_at_ms, written_day, root_message_id, deliver,
            answer_message_id, found_answer_id, ruling_message_id, legacy_imported,
            updated_seq, updated_at_ms
        ) VALUES (
            ?, ?, ?, 1, ?, ?, ?, 'desk', '[1,2]', 1, 1, 0, 'Desk-401',
            'desk ses_desk_run', ?, '2026-12-18', ?, ?, ?, ?, ?, ?, ?, ?
        )""",
        (
            ruling_id,
            RUN_ID,
            item_ref,
            program_ap,
            outcome,
            state,
            written_at_ms,
            root_message_id,
            deliver,
            answer_message_id,
            found_answer_id,
            ruling_message_id,
            legacy_imported,
            -written_at_ms,
            written_at_ms,
        ),
    )
    tx.execute(
        """INSERT INTO desk_ruling_bodies (
            ruling_id, title, question, ruling_text, recommend, waiting_json,
            gate1_json, grill_json, see_also_json, item_meta_json, extra_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            ruling_id,
            title or f"Title for {ruling_id}",
            f"Question for {ruling_id}?",
            f"Ruling text for {ruling_id}.",
            None if outcome not in ("to-dan", "to-manager") else "Recommended action.",
            json.dumps({"what": "decision", "critical": False}),
            json.dumps({
                "hard_to_reverse": False,
                "surprising_without_context": False,
                "real_tradeoff": False,
                "why": "bounded",
            }),
            json.dumps({"used": False, "proxy_session": None, "rounds": 0, "mode": "auto"}),
            json.dumps([]),
            json.dumps({
                "ref": item_ref,
                "inbox_n": 1,
                "program": program_ap,
                "from": "Conductor -001",
                "asked_at": "2026-12-18T13:00:00Z",
            }),
            json.dumps(extra or {}),
        ),
    )
    tx.execute(
        """INSERT INTO desk_ruling_notes (
            ruling_id, note_n, basis, load_bearing, level, q, a, quote, ref, date_text
        ) VALUES (?, 1, 'quoted', 1, 1, 'Check?', 'Yes.', 'Keep one owner.', 'h:fix#1', '2026-12-18 08:00 EST')""",
        (ruling_id,),
    )
    tx.execute(
        """INSERT INTO desk_ruling_evidence (
            ruling_id, seq, ref, level, effective_level, climbs_to, said_at, age_days, current, verified
        ) VALUES (?, 0, 'h:fix#1', 1, 1, NULL, '2026-12-18T13:00:00Z', 0.0, 1, 1)""",
        (ruling_id,),
    )
    _advance_ruling_tx(tx, ruling_id, written_at_ms)
    return ruling_id


def _seed_full_world(tmp_path: Path) -> tuple[Store, Desk, Room, Path, dict[str, str]]:
    store_path = tmp_path / "engine.sqlite3"
    store = Store.open(store_path, create=True)
    state_schema.ensure(store)
    desk_schema.ensure(store)
    with store.write(("desk", "state")) as tx:
        for sid, role, seat, holds, prog in (
            ("ses_primary", "manager", "role:primary", 1, None),
            ("ses_desk", "desk", "role:desk", 1, None),
            ("ses_desk_run", "desk-run", None, 0, None),
            ("ses_asker", "conductor", "program:[ap:PRG4A1]", 1, "[ap:PRG4A1]"),
        ):
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, program, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
                   VALUES (?, 'opencode', ?, ?, ?, ?, ?, 0, 0, ?)""",
                (sid, role, prog, "program" if prog else "freestanding", seat, holds, NOW_S - 300.0),
            )
        tx.execute(
            """INSERT INTO desk_runs
               (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, finished_at, legacy_imported)
               VALUES (?, 'Desk-401', 'ses_desk_run', 'ses_desk', 'finished', 100, ?, ?, 0)""",
            (RUN_ID, NOW_S - 120.0, NOW_S - 10.0),
        )
        # Linked messages covering passed, waiting, passing, returned(session_closed), to-manager, to-program.
        _insert_message(
            tx, mid=16354, key="answer:16296", kind="answer", sender="ses_desk_run",
            to="ses_asker", state="passed", passed_at=PASSED_AT_S, reply_to=16296,
        )
        _insert_message(
            tx, mid=16355, key="answer:16297", kind="answer", sender="ses_desk_run",
            to="ses_asker", state="waiting", passed_at=None, reply_to=16297,
        )
        _insert_message(
            tx, mid=16356, key="answer:16298", kind="answer", sender="ses_desk_run",
            to="ses_asker", state="passing", passed_at=None, reply_to=16298,
        )
        _insert_message(
            tx, mid=16357, key="answer:16299", kind="answer", sender="ses_desk_run",
            to="ses_asker", state="returned", passed_at=None, returned_why="session_closed", reply_to=16299,
        )
        _insert_message(
            tx, mid=16358, key="desk:ruling:DR-20261218-005", kind="notice", sender="ses_desk_run",
            to="role:primary", state="passed", passed_at=PASSED_AT_S,
        )
        _insert_message(
            tx, mid=16359, key="desk:ruling:DR-20261218-006", kind="steer", sender="ses_desk_run",
            to="program:[ap:PRG4A1]", state="waiting", passed_at=None,
        )
        # Existing answer row that a deliver='recorded' ruling cites via found_answer_id (never coerced to sent!).
        _insert_message(
            tx, mid=16360, key="answer:16300", kind="answer", sender="ses_primary",
            to="ses_asker", state="passed", passed_at=PASSED_AT_S, reply_to=16300,
        )

        rids: dict[str, str] = {}
        rids["ans_passed"] = _insert_ruling(
            tx, ruling_id="DR-20261218-001", item_ref="I1", outcome="settled",
            deliver="answer", root_message_id=16296, answer_message_id=16354,
            written_at_ms=NOW_MS - 10_000,
        )
        rids["ans_waiting"] = _insert_ruling(
            tx, ruling_id="DR-20261218-002", item_ref="I2", outcome="settled",
            deliver="answer", root_message_id=16297, answer_message_id=16355,
            written_at_ms=NOW_MS - 9_000,
        )
        rids["ans_passing"] = _insert_ruling(
            tx, ruling_id="DR-20261218-003", item_ref="I3", outcome="going-ahead",
            deliver="answer", root_message_id=16298, answer_message_id=16356,
            written_at_ms=NOW_MS - 8_000,
        )
        rids["ans_returned"] = _insert_ruling(
            tx, ruling_id="DR-20261218-004", item_ref="I4", outcome="settled",
            deliver="answer", root_message_id=16299, answer_message_id=16357,
            written_at_ms=NOW_MS - 7_000,
        )
        rids["to_manager"] = _insert_ruling(
            tx, ruling_id="DR-20261218-005", item_ref="I5", outcome="to-manager",
            deliver="to-manager", root_message_id=16301, ruling_message_id=16358,
            written_at_ms=NOW_MS - 6_000,
        )
        rids["to_program"] = _insert_ruling(
            tx, ruling_id="DR-20261218-006", item_ref="I6", outcome="decided",
            deliver="to-program", root_message_id=16302, ruling_message_id=16359,
            written_at_ms=NOW_MS - 5_000,
        )
        rids["recorded_found"] = _insert_ruling(
            tx, ruling_id="DR-20261218-007", item_ref="I7", outcome="settled",
            deliver="recorded", root_message_id=16300, found_answer_id=16360,
            written_at_ms=NOW_MS - 4_000,
        )
        rids["recorded_none"] = _insert_ruling(
            tx, ruling_id="DR-20261218-008", item_ref="I8", outcome="decided",
            deliver="recorded", root_message_id=16303, found_answer_id=None,
            written_at_ms=NOW_MS - 3_000,
        )
        rids["to_dan"] = _insert_ruling(
            tx, ruling_id="DR-20261218-009", item_ref="I9", outcome="to-dan",
            deliver="recorded", root_message_id=16304, found_answer_id=None,
            written_at_ms=NOW_MS - 2_000,
        )
        rids["dangling_ans"] = _insert_ruling(
            tx, ruling_id="DR-20261218-010", item_ref="I10", outcome="settled",
            deliver="answer", root_message_id=16305, answer_message_id=99991,
            written_at_ms=NOW_MS - 1_000,
        )
        rids["dangling_ruling"] = _insert_ruling(
            tx, ruling_id="DR-20261218-011", item_ref="I11", outcome="to-manager",
            deliver="to-manager", root_message_id=16306, ruling_message_id=99992,
            written_at_ms=NOW_MS - 500,
        )
        rids["legacy"] = _insert_ruling(
            tx, ruling_id="DR-20261202-030", item_ref="B0231.1", outcome="to-manager",
            deliver=None, root_message_id=None, legacy_imported=1,
            written_at_ms=NOW_MS - 20_000,
            extra={
                "sent": {
                    "state": "sending",
                    "at": "2026-12-02T11:30:00Z",
                    "to": "primary",
                    "receipt": "legacy steer printout",
                }
            },
        )
    desk = Desk(store, ensure_schema=False)
    room = Room.over(store)
    return store, desk, room, store_path, rids


def _index_by_id(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in items}


def test_single_owner_ruling_hydration_parity_across_room_desk_explain_and_unknowns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """R4.4: real Store/Desk/Room parity across all 5 Room readers, Desk readers, desk explain, and App DeskHistory."""
    store, desk, room, store_path, rids = _seed_full_world(tmp_path)
    cfg = _make_cfg(tmp_path, store_path)
    try:
        # ---- All 5 Room ruling readers
        r_rulings = room.rulings(limit=50)
        assert r_rulings["ok"] is True
        room_rulings_map = _index_by_id(r_rulings["items"])

        r_history = room.desk_history(since_ms=0, limit=50)
        assert r_history["ok"] is True
        room_history_map = _index_by_id(r_history["items"])

        r_settled = room.desk_settled_since(0, limit=50)
        assert r_settled["ok"] is True
        room_settled_map = _index_by_id(r_settled["items"])

        r_changes = room.desk_changes_since(0, limit=50)
        assert r_changes["ok"] is True
        room_changes_map = _index_by_id(r_changes["items"])

        room_single_map: dict[str, dict[str, Any]] = {}
        room_history_one_map: dict[str, dict[str, Any]] = {}
        for rid in rids.values():
            one = room.desk_ruling(rid)
            assert one["ok"] is True and one["data"] is not None
            room_single_map[rid] = one["data"]
            hone = room.desk_history(ruling_id=rid)
            assert hone["ok"] is True and len(hone["items"]) == 1
            room_history_one_map[rid] = hone["items"][0]

        # ---- All existing Desk readers
        desk_history_map = _index_by_id(desk.history(since_ms=0))
        desk_settled_map = _index_by_id(desk.settled_since(0))
        desk_run_map = _index_by_id(desk.run_rulings(RUN_ID))
        desk_cards_map = _index_by_id(desk.open_cards(include_all_cards=True))
        desk_changes_items, _, _, _ = desk.changes_since(0, limit=50)
        desk_changes_map = _index_by_id(desk_changes_items)
        desk_eligible_map = _index_by_id(desk.eligible_page(0, limit=50))
        desk_single_map = {rid: desk.ruling_by_id(rid) for rid in rids.values()}

        # ---- Exact parity across EVERY Desk and Room reader
        assert set(room_rulings_map) == set(rids.values())
        for rid in rids.values():
            canonical = desk_single_map[rid]
            assert canonical is not None
            assert room_rulings_map[rid] == canonical
            assert room_single_map[rid] == canonical
            assert room_history_map[rid] == canonical
            assert room_history_one_map[rid] == canonical
            assert room_changes_map[rid] == canonical
            assert desk_history_map[rid] == canonical
            assert desk_run_map[rid] == canonical
            assert desk_changes_map[rid] == canonical
            assert desk_eligible_map[rid] == canonical
            if rid in room_settled_map:
                assert room_settled_map[rid] == canonical
                assert desk_settled_map[rid] == canonical
            if rid in desk_cards_map:
                assert desk_cards_map[rid] == canonical

        assert set(room_settled_map) == set(desk_settled_map)

        # ---- Exact projected `sent` contracts per case
        ans_passed = room_single_map[rids["ans_passed"]]
        assert ans_passed["sent"] == {
            "message_id": 16354,
            "key": "answer:16296",
            "kind": "answer",
            "to": "ses_asker",
            "state": "passed",
            "at": PASSED_AT_ISO,
        }

        ans_waiting = room_single_map[rids["ans_waiting"]]
        assert ans_waiting["sent"] == {
            "message_id": 16355,
            "key": "answer:16297",
            "kind": "answer",
            "to": "ses_asker",
            "state": "waiting",
        }
        assert "at" not in ans_waiting["sent"] and "returned_why" not in ans_waiting["sent"]

        ans_passing = room_single_map[rids["ans_passing"]]
        assert ans_passing["sent"] == {
            "message_id": 16356,
            "key": "answer:16298",
            "kind": "answer",
            "to": "ses_asker",
            "state": "passing",
        }
        assert "at" not in ans_passing["sent"]

        ans_returned = room_single_map[rids["ans_returned"]]
        assert ans_returned["sent"] == {
            "message_id": 16357,
            "key": "answer:16299",
            "kind": "answer",
            "to": "ses_asker",
            "state": "returned",
            "returned_why": "session_closed",
        }
        assert "at" not in ans_returned["sent"]

        to_manager = room_single_map[rids["to_manager"]]
        assert to_manager["sent"] == {
            "message_id": 16358,
            "key": "desk:ruling:DR-20261218-005",
            "kind": "notice",
            "to": "role:primary",
            "state": "passed",
            "at": PASSED_AT_ISO,
        }

        to_program = room_single_map[rids["to_program"]]
        assert to_program["sent"] == {
            "message_id": 16359,
            "key": "desk:ruling:DR-20261218-006",
            "kind": "steer",
            "to": "program:[ap:PRG4A1]",
            "state": "waiting",
        }
        assert "at" not in to_program["sent"]

        # deliver='recorded' never coerces found_answer_id into sent
        rec_found = room_single_map[rids["recorded_found"]]
        assert "sent" not in rec_found
        assert rec_found["deliver"] == "recorded" and rec_found["found_answer_id"] == 16360

        rec_none = room_single_map[rids["recorded_none"]]
        assert "sent" not in rec_none
        assert rec_none["deliver"] == "recorded" and rec_none["found_answer_id"] is None

        to_dan = room_single_map[rids["to_dan"]]
        assert "sent" not in to_dan and to_dan["outcome"] == "to-dan"

        # Missing / dangling linked message rows project honest state='not known'
        dang_ans = room_single_map[rids["dangling_ans"]]
        assert dang_ans["sent"] == {
            "message_id": 99991,
            "key": None,
            "kind": None,
            "to": None,
            "state": "not known",
        }
        dang_ruling = room_single_map[rids["dangling_ruling"]]
        assert dang_ruling["sent"] == {
            "message_id": 99992,
            "key": None,
            "kind": None,
            "to": None,
            "state": "not known",
        }

        # Pre-C7 legacy_imported preserves extra_json['sent'] untouched
        legacy = room_single_map[rids["legacy"]]
        assert legacy["sent"] == {
            "state": "sending",
            "at": "2026-12-02T11:30:00Z",
            "to": "primary",
            "receipt": "legacy steer printout",
        }

        # Single-module write("desk") transaction hydration (record_report_ap) also hydrates identically
        updated_with_ap = desk.record_report_ap(rids["ans_passed"], "[ap:RPT4A1]", now_ms=NOW_MS + 1000)
        assert updated_with_ap["sent"] == ans_passed["sent"]
        assert room.desk_ruling(rids["ans_passed"])["data"] == updated_with_ap

        # ---- oc.sh desk explain text & JSON output over real Room.desk_history
        monkeypatch.setattr(oc_desk.config, "load", lambda: cfg)
        capsys.readouterr()
        code = oc_desk.main([
            "explain",
            rids["ans_passed"],
            rids["ans_waiting"],
            rids["ans_returned"],
            rids["recorded_found"],
            rids["recorded_none"],
            rids["to_dan"],
            rids["dangling_ans"],
            rids["legacy"],
        ])
        out = capsys.readouterr().out
        assert code == 0
        expected_passed_clock = records._when(PASSED_AT_ISO)
        assert f"Sent: {expected_passed_clock} (passed) M-16354 → ses_asker" in out
        assert "Sent: (waiting) M-16355 → ses_asker" in out
        assert "Sent: (returned (session_closed)) M-16357 → ses_asker" in out
        assert "Sent: recorded (existing answer M-16360; no Desk message sent)" in out
        assert "Sent: recorded (no message sent)" in out
        assert "Sent: not sent, a card for Dan" in out
        assert "Sent: (not known) M-99991" in out
        assert "Sent: 2026-12-02 06:30 EST (sending) → primary" in out

        # ---- Real App DeskHistory over real Room.open(store_path)
        reader = app_desk_history.DeskHistory(
            room=lambda: Room.open(store_path),
            clock=lambda: NOW_S + 10.0,
        )
        status, payload = reader.history("all")
        assert status == 200 and payload["ok"] is True
        app_map = _index_by_id(payload["rulings"])
        assert app_map[rids["ans_passed"]]["sent"] == ans_passed["sent"]
        assert app_map[rids["ans_waiting"]]["sent"] == ans_waiting["sent"]
        assert app_map[rids["ans_returned"]]["sent"] == ans_returned["sent"]
        assert app_map[rids["to_manager"]]["sent"] == to_manager["sent"]
        assert app_map[rids["to_program"]]["sent"] == to_program["sent"]
        assert app_map[rids["dangling_ans"]]["sent"] == dang_ans["sent"]
        assert "sent" not in app_map[rids["recorded_found"]]
        assert "sent" not in app_map[rids["recorded_none"]]
        assert "sent" not in app_map[rids["to_dan"]]
        # Legacy receipt slimming stays intact on DeskHistory
        assert "receipt" not in app_map[rids["legacy"]]["sent"]
        assert app_map[rids["legacy"]]["sent"]["receiptChars"] == len("legacy steer printout")
        assert app_map[rids["legacy"]]["sent"]["state"] == "sending"
    finally:
        store.close()


def test_hydrate_rulings_desk_only_store_null_ids_zero_messages_query_and_nonnull_fails_closed(
    tmp_path: Path,
) -> None:
    """Desk-only store with NULL message IDs makes zero messages queries; non-null ID fails closed (never 'not sent')."""
    db_path = tmp_path / "desk_only.sqlite3"
    with Store.open(db_path, create=True) as writer:
        desk_schema.ensure(writer)
        with writer.write("desk") as tx:
            tx.execute(
                """INSERT INTO desk_runs
                   (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported)
                   VALUES (?, 'Desk-Only', 'ses_d', 'engine', 'finished', 1, 1.0, 0)""",
                (RUN_ID,),
            )
            _insert_ruling(
                tx, ruling_id="DR-20261218-101", item_ref="D1", outcome="settled",
                deliver="recorded", root_message_id=10, found_answer_id=77,
                written_at_ms=NOW_MS - 2_000,
            )
            _insert_ruling(
                tx, ruling_id="DR-20261218-102", item_ref="D2", outcome="decided",
                deliver="recorded", root_message_id=11, found_answer_id=None,
                written_at_ms=NOW_MS - 1_000,
            )

    ro_room = Room.open(db_path)
    ro_desk = Desk.reader(db_path)
    try:
        # All 5 Room readers and Desk reader succeed with zero messages table!
        for res in (
            ro_room.rulings(limit=20),
            ro_room.desk_settled_since(0, limit=20),
            ro_room.desk_history(since_ms=0, limit=20),
            ro_room.desk_changes_since(0, limit=20),
        ):
            assert res["ok"] is True and len(res["items"]) == 2
            assert all("sent" not in row for row in res["items"])
        single = ro_room.desk_ruling("DR-20261218-101")
        assert single["ok"] is True and "sent" not in single["data"]
        assert single["data"]["found_answer_id"] == 77
        assert ro_desk.ruling_by_id("DR-20261218-101") == single["data"]
    finally:
        ro_room.store.close()
        ro_desk.close()

    # Now add a row with a non-null answer_message_id into the same desk-only store (no messages table).
    with Store.open(db_path, create=False) as writer:
        with writer.write("desk") as tx:
            _insert_ruling(
                tx, ruling_id="DR-20261218-103", item_ref="D3", outcome="settled",
                deliver="answer", root_message_id=12, answer_message_id=5555,
                written_at_ms=NOW_MS,
            )

    ro_room2 = Room.open(db_path)
    ro_desk2 = Desk.reader(db_path)
    try:
        for res in (
            ro_room2.rulings(limit=20),
            ro_room2.desk_ruling("DR-20261218-103"),
            ro_room2.desk_settled_since(0, limit=20),
            ro_room2.desk_history(since_ms=0, limit=20),
            ro_room2.desk_history(ruling_id="DR-20261218-103"),
            ro_room2.desk_changes_since(0, limit=20),
        ):
            assert res["ok"] is False, f"expected fail-closed unknown_coverage, got {res}"
            assert res["code"] == "unknown_coverage", res
            assert "messages" in res["message"], res

        # Direct Desk reader must ALSO propagate the real SQLite error, never swallowing it into no-'sent'.
        with pytest.raises(sqlite3.OperationalError, match="messages"):
            ro_desk2.ruling_by_id("DR-20261218-103")
    finally:
        ro_room2.store.close()
        ro_desk2.close()


def test_hydrate_rulings_exported_single_owner_batches_messages_once_per_chunk(tmp_path: Path) -> None:
    """engine.desk exports hydrate_rulings; batches linked message PK lookups into one query per chunk (zero on NULLs)."""
    desk_pkg = importlib.import_module("engine.desk")
    desk_store_mod = importlib.import_module("engine.desk.store")
    assert hasattr(desk_pkg, "hydrate_rulings")
    assert desk_pkg.hydrate_rulings is desk_store_mod.hydrate_rulings
    hydrate_rulings = desk_pkg.hydrate_rulings

    store, _desk, _room, _store_path, rids = _seed_full_world(tmp_path)
    try:
        sql_log: list[str] = []

        class CountingReader:
            def __init__(self, snap: Any) -> None:
                self._snap = snap

            def read(self, sql: str, args: Any = ()) -> list[Any]:
                sql_log.append(sql)
                return self._snap.read(sql, args)

        with store.read_snapshot() as snap:
            all_rows = snap.read("SELECT r.* FROM desk_rulings r ORDER BY r.ruling_id")
            hydrated = hydrate_rulings(CountingReader(snap), all_rows)
            assert len(hydrated) == len(rids)
            msg_queries = [s for s in sql_log if "FROM messages" in s]
            assert len(msg_queries) == 1, f"expected 1 batched messages query, got {len(msg_queries)}: {msg_queries}"

            sql_log.clear()
            null_rows = [
                r for r in all_rows
                if r["answer_message_id"] is None and r["ruling_message_id"] is None
            ]
            assert len(null_rows) >= 3
            hydrate_rulings(CountingReader(snap), null_rows)
            assert [s for s in sql_log if "FROM messages" in s] == []
    finally:
        store.close()


def test_render_ruling_record_honest_sent_and_legacy_preservation() -> None:
    """render_ruling_record formats real state/M-id/returned_why/not known/recorded while preserving legacy & to-dan."""
    base: dict[str, Any] = {
        "id": "DR-20261218-200",
        "outcome": "settled",
        "state": "active",
        "title": "Test",
        "question": "Q?",
        "ruling": "A.",
        "item": {"program": "[ap:PRG4A1]", "ref": "I1"},
        "written": {"desk": "Desk-401", "run": RUN_ID, "at": "2026-12-18T13:20:00Z"},
        "notes": [],
        "rests_on": [],
        "bar": [1],
        "bar_met": True,
        "waiting": {},
        "gate1": {},
        "fate": {},
    }

    # Passed with passed_at
    passed_text = records.render_ruling_record({
        **base,
        "sent": {"message_id": 16354, "state": "passed", "at": PASSED_AT_ISO, "to": "ses_abc"},
    })
    assert f"Sent: {records._when(PASSED_AT_ISO)} (passed) M-16354 → ses_abc" in passed_text

    # Waiting without at
    waiting_text = records.render_ruling_record({
        **base,
        "sent": {"message_id": 16355, "state": "waiting", "to": "ses_abc"},
    })
    assert "Sent: (waiting) M-16355 → ses_abc" in waiting_text

    # Returned with returned_why and without returned_why
    returned_why_text = records.render_ruling_record({
        **base,
        "sent": {"message_id": 16357, "state": "returned", "returned_why": "session_closed", "to": "ses_abc"},
    })
    assert "Sent: (returned (session_closed)) M-16357 → ses_abc" in returned_why_text

    returned_plain_text = records.render_ruling_record({
        **base,
        "sent": {"message_id": 16358, "state": "returned", "to": "ses_abc"},
    })
    assert "Sent: (returned) M-16358 → ses_abc" in returned_plain_text

    # Dangling not known (no to, no at)
    unknown_text = records.render_ruling_record({
        **base,
        "sent": {"message_id": 99991, "key": None, "kind": None, "to": None, "state": "not known"},
    })
    assert "\nSent: (not known) M-99991\n" in unknown_text

    # Recorded with and without found_answer_id
    rec_found_text = records.render_ruling_record({
        **base, "deliver": "recorded", "found_answer_id": 16360,
    })
    assert "Sent: recorded (existing answer M-16360; no Desk message sent)" in rec_found_text

    rec_none_text = records.render_ruling_record({
        **base, "deliver": "recorded", "found_answer_id": None,
    })
    assert "Sent: recorded (no message sent)" in rec_none_text

    # to-dan preserves card wording even when deliver='recorded'
    to_dan_text = records.render_ruling_record({
        **base, "outcome": "to-dan", "deliver": "recorded", "found_answer_id": None,
    })
    assert "Sent: not sent, a card for Dan" in to_dan_text

    # Legacy pre-C7 (no message_id) and legacy unsent (no deliver)
    legacy_sent_text = records.render_ruling_record({
        **base,
        "outcome": "to-manager",
        "sent": {"state": "sending", "at": "2026-12-02T11:30:00Z", "to": "primary"},
    })
    assert "Sent: 2026-12-02 06:30 EST (sending) → primary" in legacy_sent_text

    legacy_unsent_text = records.render_ruling_record({**base, "outcome": "parked"})
    assert "\nSent: not sent\n" in legacy_unsent_text
