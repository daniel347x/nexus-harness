"""A22–A23: real Desk CLI readers select configured explanations and exact addressed mail."""
import json

import pytest

import oc_desk
from engine.room import Room
from test_desk_explain import cfg, desk, runtime, seeded, cli


@pytest.mark.parametrize("consumer", ["explain", "status_explanations", "status_messages"])
def test_desk_consumers_select_before_rows_are_returned(cfg, desk, runtime, capsys, monkeypatch, consumer):
    target = seeded(cfg, desk, outcome="to-dan")["id"]
    with desk.store.write("state") as tx:
        for number in range(5000):
            tx.execute("INSERT INTO sessions(id, engine, role, live_state, started_at, last_activity_at, "
                       "holds_seat, covered_seq, close_on_done) "
                       "VALUES (?, 'opencode', 'worker', 'stopped', 1, 1, 0, 0, 0)", (f"noise-{number}",))
            tx.execute('INSERT INTO messages(key, kind, sender, "to", wake, delivery, created_at, state, '
                       "passed_to, passed_seq, claims) VALUES (?, 'notice', 'job:fixture', 'role:primary', "
                       "'now', 'steer', 1, 'passed', 'ses_desk', ?, 1)", (f"other-mail-{number}", number + 1000))
        for number in range(205):
            tx.execute('INSERT INTO messages(key, kind, sender, "to", wake, delivery, created_at, state, '
                       "passed_to, passed_seq, claims) VALUES (?, 'notice', 'job:fixture', 'role:desk', "
                       "'now', 'steer', 1, 'passed', 'ses_desk', ?, 1)", (f"desk-mail-{number}", number + 10000))
    with desk.store.write("desk") as tx:
        for number in range(5000):
            tx.execute("INSERT INTO desk_rulings(ruling_id, run_id, item_ref, outcome, state, authority_actor, "
                       "show_dan, written_at_ms, written_day, legacy_imported, updated_seq, updated_at_ms) "
                       "VALUES (?, 'DK-20261202-110000', ?, 'settled', 'active', 'desk', 0, ?, "
                       "'2026-12-02', 1, ?, ?)",
                       (f"noise-ruling-{number}", f"noise-{number}", number, number + 10000, number))
    received = {"rulings": [], "messages": []}
    plans = []
    sql_read = Room._sql_read

    def sql(self, statement, args=(), **kwargs):
        is_rulings = statement.startswith("SELECT * FROM desk_rulings INDEXED BY desk_rulings_explain_owed")
        is_mail = statement.startswith("SELECT * FROM messages INDEXED BY idx_messages_passed_to_state")
        if is_rulings or is_mail:
            plans.extend(row["detail"] for row in sql_read(self, "EXPLAIN QUERY PLAN " + statement, args, **kwargs))
        rows = sql_read(self, statement, args, **kwargs)
        if is_rulings:
            received["rulings"].extend(row["ruling_id"] for row in rows)
        if is_mail:
            received["messages"].extend(row["to"] for row in rows)
        return rows

    monkeypatch.setattr(Room, "_sql_read", sql)
    if consumer == "explain":
        code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--owed", "--json")
        assert code == 0 and [row["id"] for row in value["results"]] == [target]
    else:
        args = oc_desk.build_parser().parse_args(["status", "--json"])
        assert oc_desk.cmd_status(args, cfg, desk=desk, desk_session="ses_desk") == 0
        value = json.loads(capsys.readouterr().out)
        assert [row["ruling_id"] for row in value["explanations_owed"]] == [target]
        assert len(value["uncovered_items"]) == 205
    if consumer != "status_messages":
        assert received["rulings"] == [target]
        assert any("desk_rulings_explain_owed" in plan for plan in plans)
    else:
        assert received["messages"] and set(received["messages"]) == {"role:desk"}
        assert len(received["messages"]) <= 210  # 205 requested rows plus page lookahead and the ruled source
        assert any("idx_messages_passed_to_state" in plan for plan in plans)
    room = Room.over(desk.store)
    assert room.desk_explanations_active(selection=[])["items"] == []
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_rulings SET show_dan = 1 WHERE ruling_id = 'noise-ruling-0'")
    selected = room.desk_explanations_active(selection=["show_dan"])
    assert [row["ruling_id"] for row in selected["items"]] == ["noise-ruling-0"]
