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
