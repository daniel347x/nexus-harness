"""⚖️ The Desk's kept rulings in the App (desk_history.py): windows and one id read from the core store.

No engine store is opened: Room is injected. server.py's GET route is C5's; the explain press moved there
with the rest of the App's acts.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desk_history  # noqa: E402

CLOCK = 1800000000.0
RID = 'DR-20270115-004'
OTHER = 'DR-20270115-003'


def ruling(ruling_id, receipt=None):
    row = {'id': ruling_id, 'state': 'settled', 'outcome': 'GO', 'attention': 'normal',
           'written': {'at': '2027-01-15T07:00:00Z'}}
    if receipt is not None:
        row['sent'] = {'message_id': 4, 'key': 'desk:4', 'kind': 'notice', 'to': 'role:primary',
                       'state': 'passed', 'receipt': receipt}
    return row


class FakeStore:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeRoom:
    """One request's read-only Room: cursor-paged windows and one exact ruling."""

    def __init__(self, pages=None, exact=None, error=None):
        self.pages = pages or []
        self.exact = exact or []
        self.error = error
        self.calls = []
        self.store = FakeStore()

    def desk_history(self, *, since_ms=None, ruling_id=None, limit=None, cursor=None):
        self.calls.append((since_ms, ruling_id, limit, cursor))
        if self.error is not None:
            return {'ok': False, 'message': self.error}
        if ruling_id is not None:
            return {'ok': True, 'items': self.exact, 'has_more': False, 'next_cursor': None}
        index = int(cursor[1:]) if isinstance(cursor, str) else 0
        page = self.pages[index]
        more = index + 1 < len(self.pages)
        return {'ok': True, 'items': page, 'has_more': more, 'next_cursor': f'c{index + 1}' if more else None}


def owner(room):
    return desk_history.DeskHistory(room=lambda: room, clock=lambda: CLOCK)


def test_a_window_reads_every_page_and_answers_the_core_records():
    room = FakeRoom(pages=[[ruling(RID)], [ruling(OTHER)]])
    code, payload = owner(room).history('24h')
    assert code == 200 and payload['ok'] is True and payload['since'] == '24h'
    assert payload['count'] == 2 and [row['id'] for row in payload['rulings']] == [RID, OTHER]
    assert payload['readAt'] == int(CLOCK * 1000)
    assert room.calls[0] == (int((CLOCK - 24 * 60 * 60) * 1000), None, desk_history.PAGE, None)
    assert room.calls[1][3] == 'c1'
    assert room.store.closed is True


def test_the_all_window_has_no_time_floor():
    room = FakeRoom(pages=[[ruling(RID)]])
    owner(room).history('all')
    assert room.calls[0][0] is None


def test_only_the_steer_printout_is_replaced_by_its_length():
    room = FakeRoom(pages=[[ruling(RID, receipt='x' * 40)]])
    row = owner(room).history('24h')[1]['rulings'][0]
    assert 'receipt' not in row['sent'] and row['sent']['receiptChars'] == 40
    assert row['sent']['key'] == 'desk:4'


def test_one_id_reads_the_core_ruling_by_id_and_keeps_it_alone():
    room = FakeRoom(exact=[ruling(RID)])
    code, payload = owner(room).history(id='dr-20270115-004')
    assert code == 200 and payload['since'] == 'one' and payload['id'] == RID
    assert [row['id'] for row in payload['rulings']] == [RID]
    assert room.calls == [(None, RID, desk_history.PAGE, None)]


def test_a_missing_ruling_id_is_a_successful_empty_read():
    payload = owner(FakeRoom(exact=[])).history(id=RID)[1]
    assert payload['ok'] is True and payload['count'] == 0 and payload['rulings'] == []


@pytest.mark.parametrize('query', ['no', 'DR-2027-004', '20270115', 'DR-20270115-4'])
def test_an_invalid_id_is_refused_before_any_read(query):
    room = FakeRoom()
    with pytest.raises(desk_history.DeskHistoryError) as caught:
        owner(room).history(id=query)
    assert caught.value.code == 400 and room.calls == []


@pytest.mark.parametrize('since', ['', '2h', '0', '30d', 'ALL', None])
def test_any_other_window_is_refused_before_any_read(since):
    room = FakeRoom()
    with pytest.raises(desk_history.DeskHistoryError) as caught:
        owner(room).history(since)
    assert caught.value.code == 400 and room.calls == []


def test_an_unreadable_store_refuses_by_name_and_still_closes_its_room():
    room = FakeRoom(error='unknown_coverage: the Desk tables are not built')
    with pytest.raises(desk_history.DeskHistoryError, match='could not be read') as caught:
        owner(room).history('24h')
    assert caught.value.code == 503 and room.store.closed is True


def test_refresh_is_the_same_live_read():
    room = FakeRoom(pages=[[ruling(RID)]])
    reader = owner(room)
    reader.history('24h')
    reader.history('24h', refresh=True)
    assert len(room.calls) == 2


def test_the_explain_press_is_not_this_reader():
    assert not hasattr(desk_history.DeskHistory, 'explain')


def test_real_room_desk_history_hydrates_linked_message_states_and_recorded_disposition(tmp_path):
    """Real Store + Room + DeskHistory parity: never uses a Room double that copies missing sent hydration."""
    import json
    from engine.desk import schema as desk_schema
    from engine.desk.store import _advance_ruling_tx, _iso
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store

    db_path = tmp_path / 'engine.sqlite3'
    now_ms = int(CLOCK * 1000)
    passed_s = CLOCK - 60.0
    passed_iso = _iso(int(round(passed_s * 1000)))
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        desk_schema.ensure(store)
        with store.write(('desk', 'state')) as tx:
            tx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, "
                "started_at, finished_at, legacy_imported) VALUES ('DK-1', 'Desk-1', 'ses_run', 'ses_desk', "
                "'finished', 1, ?, ?, 0)",
                (CLOCK - 120.0, CLOCK - 10.0),
            )
            for mid, key, kind, to, state, p_at, r_why in (
                (401, 'answer:301', 'answer', 'ses_ask', 'passed', passed_s, None),
                (402, 'answer:302', 'answer', 'ses_ask', 'waiting', None, None),
                (403, 'answer:303', 'answer', 'ses_ask', 'returned', None, 'session_closed'),
            ):
                tx.execute(
                    'INSERT INTO messages (id, key, kind, sender, "to", body, wake, delivery, created_at, '
                    'state, passed_to, claims, passed_at, returned_why) '
                    "VALUES (?, ?, ?, 'ses_run', ?, 'body', 'now', 'steer', ?, ?, ?, ?, ?, ?)",
                    (mid, key, kind, to, CLOCK - 90.0, state, to if state == 'passed' else None,
                     1 if state == 'passed' else 0, p_at, r_why),
                )
            rows = (
                ('DR-20270115-101', 'I1', 'settled', 'answer', 301, 401, None, None, 0, {}),
                ('DR-20270115-102', 'I2', 'settled', 'answer', 302, 402, None, None, 0, {}),
                ('DR-20270115-103', 'I3', 'settled', 'answer', 303, 403, None, None, 0, {}),
                ('DR-20270115-104', 'I4', 'settled', 'answer', 304, 99404, None, None, 0, {}),
                ('DR-20270115-105', 'I5', 'settled', 'recorded', 305, None, 401, None, 0, {}),
                ('DR-20270115-106', 'I6', 'decided', 'recorded', 306, None, None, None, 0, {}),
            )
            for idx, (rid, iref, outcome, deliver, root_id, ans_id, found_id, rul_id, legacy, extra) in enumerate(rows):
                at_ms = now_ms - (len(rows) - idx) * 1000
                tx.execute(
                    "INSERT INTO desk_rulings (ruling_id, run_id, item_ref, program_ap, outcome, state, "
                    "authority_actor, written_at_ms, written_day, root_message_id, deliver, answer_message_id, "
                    "found_answer_id, ruling_message_id, legacy_imported, updated_seq, updated_at_ms) "
                    "VALUES (?, 'DK-1', ?, '[ap:APP001]', ?, 'active', 'desk', ?, '2027-01-15', ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rid, iref, outcome, at_ms, root_id, deliver, ans_id, found_id, rul_id, legacy, -at_ms, at_ms),
                )
                tx.execute(
                    "INSERT INTO desk_ruling_bodies (ruling_id, title, question, ruling_text, extra_json) "
                    "VALUES (?, ?, 'Q?', 'R.', ?)",
                    (rid, f'Title {rid}', json.dumps(extra)),
                )
                _advance_ruling_tx(tx, rid, at_ms)

    reader = desk_history.DeskHistory(room=lambda: Room.open(db_path), clock=lambda: CLOCK)
    code, payload = reader.history('all')
    assert code == 200 and payload['ok'] is True and payload['count'] == 6
    by_id = {row['id']: row for row in payload['rulings']}
    assert by_id['DR-20270115-101']['sent'] == {
        'message_id': 401, 'key': 'answer:301', 'kind': 'answer', 'to': 'ses_ask', 'state': 'passed', 'at': passed_iso,
    }
    assert by_id['DR-20270115-102']['sent'] == {
        'message_id': 402, 'key': 'answer:302', 'kind': 'answer', 'to': 'ses_ask', 'state': 'waiting',
    }
    assert 'at' not in by_id['DR-20270115-102']['sent']
    assert by_id['DR-20270115-103']['sent'] == {
        'message_id': 403, 'key': 'answer:303', 'kind': 'answer', 'to': 'ses_ask',
        'state': 'returned', 'returned_why': 'session_closed',
    }
    assert by_id['DR-20270115-104']['sent'] == {
        'message_id': 99404, 'key': None, 'kind': None, 'to': None, 'state': 'not known',
    }
    assert 'sent' not in by_id['DR-20270115-105'] and by_id['DR-20270115-105']['found_answer_id'] == 401
    assert 'sent' not in by_id['DR-20270115-106'] and by_id['DR-20270115-106']['deliver'] == 'recorded'
    one_code, one_payload = reader.history(id='DR-20270115-101')
    assert one_code == 200 and one_payload['rulings'] == [by_id['DR-20270115-101']]
