"""⚖️ The Desk's badge facts in the App (desk_history.py), read through the core store only.

This file covers this checkpoint's own Desk facade: the ruling fields a badge is drawn from (attention,
show_dan, undoable, state, outcome, bar/bar_met, notes, rests_on, fate) pass through exactly as the store
hydrated them; only the steer's printout is replaced by its length. V2's and server.py's joins are the
lead's (C3/C5).
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desk_history  # noqa: E402

CLOCK = 1800000000.0
RID = 'DR-20270115-011'

BADGED = {
    'id': RID, 'state': 'settled', 'outcome': 'HALT', 'attention': 'dan', 'show_dan': True,
    'undoable': True, 'bar': {'gate': 'answer'}, 'bar_met': True,
    'title': 'Switch the App to the one core', 'question': 'Proceed with the cutover?',
    'ruling': 'GO', 'recommend': 'GO now',
    'written': {'by': 'desk', 'desk': 'D-701', 'run': 'DK-20270115-070000', 'at': '2027-01-15T07:00:00Z'},
    'notes': [{'n': 1, 'basis': 'Dan', 'load_bearing': True, 'level': 'high', 'q': 'why now'}],
    'rests_on': [{'piece': 'SkyView', 'current': True}],
    'fate': {'answered_by': 'M-17', 'note': None},
    'sent': {'message_id': 9, 'key': 'desk:9', 'kind': 'notice', 'to': 'role:primary',
             'state': 'passed', 'receipt': 'steer printout that never reaches the browser'},
}


class FakeStore:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeRoom:
    def __init__(self, rows):
        self.rows = rows
        self.store = FakeStore()

    def desk_history(self, *, since_ms=None, ruling_id=None, limit=None, cursor=None):
        return {'ok': True, 'items': [dict(row) for row in self.rows],
                'has_more': False, 'next_cursor': None}


def owner():
    return desk_history.DeskHistory(room=lambda: FakeRoom([BADGED]), clock=lambda: CLOCK)


def test_every_badge_fact_reaches_the_page_exactly_as_the_store_hydrated_it():
    row = owner().history('24h')[1]['rulings'][0]
    for key, value in BADGED.items():
        if key == 'sent':
            continue
        assert row[key] == value, key


def test_the_badge_facts_are_independent_of_the_slimmed_printout():
    row = owner().history(id=RID)[1]['rulings'][0]
    assert row['sent']['receiptChars'] == len(BADGED['sent']['receipt'])
    assert row['sent']['state'] == 'passed' and row['sent']['key'] == 'desk:9'
    assert 'receipt' not in row['sent']
    assert row['attention'] == 'dan' and row['show_dan'] is True and row['undoable'] is True
    assert row['outcome'] == 'HALT' and row['bar_met'] is True


def test_the_facade_adds_no_badge_fact_of_its_own():
    row = owner().history('24h')[1]['rulings'][0]
    assert set(row) == set(BADGED)
