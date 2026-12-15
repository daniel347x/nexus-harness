"""Session lines (usage_db_lines): line, kind and coverage strictly from Room's declared program, role and kind."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_lines as L  # noqa: E402
from usage_db_store import connect  # noqa: E402

FULL, QUICK, JOB = "[ap:6MU3WV]", "[ap:LHWFF7]", "[ap:CZB11L]"


class Room:
    """A strict Room double: only program_kind, answering in the declared Room._answer shape."""

    def __init__(self, kinds=None, errors=None):
        self.kinds = dict(kinds or {})
        self.errors = dict(errors or {})
        self.asked = []

    def program_kind(self, handle):
        self.asked.append(handle)
        if handle in self.errors:
            code, message = self.errors[handle]
            return {"ok": False, "code": code, "message": message, "as_of": 0.0, "data": None,
                    "items": None, "has_more": False, "next_cursor": None,
                    "error": {"code": code, "message": message}}
        data = {"kind": self.kinds[handle]} if handle in self.kinds else {}
        return {"ok": True, "as_of": 0.0, "data": data, "error": None}


def s(sid, *, program=FULL, role=None, parent=None):
    row = {"id": sid, "program_root": program, "seat_role": role, "parent_session": parent}
    return row


def by_id(rows):
    return {r["session_id"]: r for r in rows}


def test_a_conductor_serves_the_whole_program_and_a_helper_inherits_its_parents_line():
    room = Room({FULL: "full"})
    got = by_id(L.label([
        s("cond", role="Conductor"),
        s("impl", role="implementer", parent="cond"),
        s("help", role="helper", parent="cond"),
    ], program_kinds={FULL: "full"}))
    assert (got["cond"]["line"], got["cond"]["line_basis"]) == (L.WHOLE, "room:conductor")
    # Full-program workers have no line stamp any more: the title and legacy meta are never read.
    assert (got["impl"]["line"], got["impl"]["line_basis"]) == (None, L.NOT_RECORDED)
    assert (got["help"]["line"], got["help"]["line_basis"]) == (L.WHOLE, "room:parent")
    assert {r["rules"] for r in got.values()} == {L.LINES_VERSION}
    assert room.asked == []


def test_a_one_line_program_kind_places_every_session_on_that_program():
    for kind in ("quick", "job", "manager", "session", "lane"):
        got = by_id(L.label([s("w", role="implementer")], program_kinds={FULL: kind}))
        assert (got["w"]["line"], got["w"]["line_basis"]) == (FULL, f"room:program_kind={kind}")


def test_a_non_ap_program_id_takes_its_one_line_kind_from_its_prefix_without_a_room_read():
    room = Room()
    got = by_id(L.label([
        s("j", program="job:manager-label:255:" + JOB),
        s("m", program="manager:cc-1", role="Manager"),
        s("x", program="program-unknown"),
    ], program_kinds=L._program_kind_map(
        {"job:manager-label:255:" + JOB, "manager:cc-1", "program-unknown"}, room)))
    assert (got["j"]["line"], got["j"]["line_basis"]) == ("job:manager-label:255:" + JOB, "room:program_kind=job")
    assert (got["m"]["line"], got["m"]["line_basis"]) == ("manager:cc-1", "room:program_kind=manager")
    assert got["x"]["line"] is None
    assert room.asked == []                     # only AP program roots ask Room


def test_a_helper_only_inherits_a_parent_in_its_own_program_and_a_cycle_never_recurses():
    got = by_id(L.label([
        s("cond", program=FULL, role="Conductor"),
        s("other", program=QUICK, role="Conductor"),
        s("help", program=FULL, role="helper", parent="other"),
        s("a", program=JOB, role="helper", parent="b"),
        s("b", program=JOB, role="helper", parent="a"),
    ], program_kinds={FULL: "full", QUICK: "full", JOB: "full"}))
    assert (got["help"]["line"], got["help"]["line_basis"]) == (None, L.NOT_RECORDED)
    assert got["a"]["line"] is None and got["b"]["line"] is None


def test_no_program_and_an_absent_role_are_named_not_guessed():
    got = by_id(L.label([s("n", program=None, role="unknown"), s("r", role=None)]))
    assert (got["n"]["line"], got["n"]["line_basis"]) == (None, "no program")
    assert (got["r"]["kind"], got["r"]["kind_basis"]) == (L.NOT_RECORDED, L.NOT_RECORDED)


def test_room_facts_are_read_strictly_and_absence_is_not_an_error():
    room = Room({FULL: "job"}, {QUICK: ("no_program", "no such program"), JOB: ("boom", "fixture failure")})
    kinds = L._program_kind_map({FULL, QUICK, "lane:x"}, room)
    assert kinds == {FULL: "job", QUICK: L.NOT_RECORDED, "lane:x": "lane"}
    with pytest.raises(RuntimeError, match="fixture failure"):
        L._program_kind_map({JOB}, room)
    assert L._room_program_kind(None, FULL) == L.NOT_RECORDED


def seed(db, room):
    db.execute("INSERT INTO sessions(id, program_root, seat_role, parent_session, first_call, last_call) "
               "VALUES ('cond', ?, 'Conductor', NULL, 100.0, 200.0)", (FULL,))
    db.execute("INSERT INTO sessions(id, program_root, seat_role, parent_session, first_call, last_call) "
               "VALUES ('help', ?, 'helper', 'cond', 100.0, 200.0)", (FULL,))
    db.execute("INSERT INTO calls(id, session_id, timestamp, input_uncached, cache_read, cache_write, output, "
               "model_start, model_end) VALUES ('c-cond', 'cond', 150.0, 1, 100, 10, 5, 140.0, 150.0)")
    db.execute("INSERT INTO calls(id, session_id, timestamp, input_uncached, cache_read, cache_write, output, "
               "model_start, model_end) VALUES ('c-help', 'help', 170.0, 1, 100, 10, 5, 160.0, 170.0)")
    L.label_lines(db, room=room)


def test_label_lines_stores_only_changes_and_removes_gone_sessions(tmp_path):
    db = connect(tmp_path / "usage.sqlite")
    room = Room({FULL: "full"})
    try:
        seed(db, room)
        stored = {r["session_id"]: dict(r) for r in db.execute("SELECT * FROM session_lines")}
        assert stored["cond"]["line"] == L.WHOLE and stored["help"]["line_basis"] == "room:parent"
        stamped = stored["help"]["labelled_at"]
        again = L.label_lines(db, room=room)
        assert (again["changed"], again["removed"]) == (0, 0)
        assert db.execute("SELECT labelled_at FROM session_lines WHERE session_id='help'").fetchone()[0] == stamped
        db.execute("DELETE FROM sessions WHERE id='help'")
        assert L.label_lines(db, room=room)["removed"] == 1
        dry = L.label_lines(db, room=room, dry_run=True)
        assert dry["dry_run"] is True and dry["sessions"] == 1
    finally:
        db.close()


def test_coverage_reads_tokens_by_kind_and_basis_and_names_coarser_history(tmp_path):
    db = connect(tmp_path / "usage.sqlite")
    room = Room({FULL: "full"})
    try:
        seed(db, room)
        result = L.coverage(db, FULL, room=room)
        assert result["tokens"] == 232
        assert {r["program_kind"]: r["tokens"] for r in result["program_kinds"]} == {"full": 232}
        assert {r["line_basis"]: r["tokens"] for r in result["line_basis"]} == {
            "room:conductor": 116, "room:parent": 116}
        line = result["lines"][0]
        assert (line["line"], line["sessions"], line["tokens"]) == (L.WHOLE, 2, 232)
        assert {c["kind"] for c in line["components"]} == {"Conductor", "helper"}
        assert "history_note" not in result
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,"
                   "input_uncached,output) VALUES (0,'test','m',?,'implementer','a',1,30,20)", (FULL,))
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,"
                   "input_uncached,output) VALUES (0,'test','m',?,'helper','a',1,30,20)", (QUICK,))
        after = L.coverage(db, FULL, room=room)
        assert after["tokens"] == 282
        assert after["history_note"] == "past 30 days: daily totals"
        assert {r["program_kind"]: r["tokens"] for r in after["program_kinds"]} == {"full": 282}
        overall = L.coverage(db, room=room)
        assert overall["tokens"] == 332
        assert {r["program_kind"]: r["tokens"] for r in overall["program_kinds"]} == {"full": 282, "not recorded": 50}
        text = L.render_coverage(after, {"rules": L.LINES_VERSION, "sessions": 2, "changed": 2})
        assert "program-wide" in text and "past 30 days" in text and "**program-wide**" in text
    finally:
        db.close()
