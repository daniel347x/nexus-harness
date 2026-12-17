"""⚖️ The Desk's kept rulings in the Manager App, read straight from the core store.

    GET /api/desk/history?since=1h|6h|24h|7d|all[&refresh=1], or ?id=DR-YYYYMMDD-NNN
    POST /api/desk/explain with schemaVersion 1 and one ruling id   (server.py's press; not this reader)

server.Handler._desk_history_route → DeskHistory.history(...) → ``Room.desk_history`` (a window, by the
core's own cursor) or ``Room.desk_ruling`` for one exact id. The rulings come back hydrated by the
store exactly as it recorded them — every outcome and state, newest first — and only each one's
``sent.receipt`` (the steer's whole printout) is replaced by its length as ``sent.receiptChars``.

Nothing is cached or reused: a window or an id is read again at every request, and ``refresh=1`` is the
same live read. An unreadable store refuses by name; a missing ruling id is a successful empty read.
"""
from __future__ import annotations

import time

import sys
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from memory import ids  # noqa: E402  (the one Desk/Memory id codec)

SCHEMA = 1
SINCE = {'1h': 60 * 60, '6h': 6 * 60 * 60, '24h': 24 * 60 * 60, '7d': 7 * 24 * 60 * 60, 'all': None}
PAGE = 200


class DeskHistoryError(Exception):
    """A refused request (its query) or an unreadable core answer, with the HTTP code the route answers."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def open_room():
    """One read-only Room snapshot for this request; the caller closes ``room.store``."""
    from engine.room import Room
    return Room.open()


def slim(ruling):
    """One ruling for the page: the record unchanged but for the steer's printout, which only its length replaces."""
    if not isinstance(ruling, dict):
        return ruling
    sent = ruling.get('sent')
    if isinstance(sent, dict) and 'receipt' in sent:
        receipt = sent.get('receipt')
        sent = {k: v for k, v in sent.items() if k != 'receipt'}
        sent['receiptChars'] = len(receipt) if isinstance(receipt, str) else 0
        return {**ruling, 'sent': sent}
    return ruling


# @beacon[
#   id=opc-pane@DeskHistory,
#   slice_labels=opc-pane,opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Owns the App's fixed Desk history reads through the core store: Room.desk_history for one window (the core's own keyset cursor to the end) or one exact DR id, hydrated exactly as recorded and slimmed only by replacing sent.receipt with its length. Zero cache, TTL, worker thread or oc.sh child; refresh is the same live read and an unreadable store refuses by name.,
# ]
class DeskHistory:
    def __init__(self, *, room=None, clock=None):
        self.room = room or open_room
        self.clock = clock or time.time

    def history(self, since='24h', *, id=None, refresh=False):
        """One window or one exact ruling → (HTTP code, payload).

        ``refresh`` is accepted for the page's existing query and is the same live read: this owner keeps
        nothing that a refresh could bypass.
        """
        if id is not None:
            rid = str(id).strip().upper()
            if not ids.is_valid(rid, expected_kind='DR'):
                raise DeskHistoryError(400, 'id must be DR-YYYYMMDD-NNN')
            selection = {'since': 'one', 'id': rid}
            since_ms, ruling_id = None, rid
        else:
            if since not in SINCE:
                raise DeskHistoryError(400, 'since is 1h, 6h, 24h, 7d or all')
            selection = {'since': since}
            since_ms = None if SINCE[since] is None else int((self.clock() - SINCE[since]) * 1000)
            ruling_id = None
        room = None
        try:
            room = self.room()
            items = self._page(room, since_ms, ruling_id=ruling_id)
        except DeskHistoryError:
            raise
        except Exception as error:  # noqa: BLE001 - an unreadable core is answered by name at the route
            raise DeskHistoryError(503, f"The Desk's rulings could not be read: {type(error).__name__}: {error}") from None
        finally:
            if room is not None:
                room.store.close()
        rulings = [slim(row) for row in items]
        if ruling_id is not None:
            rulings = [row for row in rulings if row.get('id') == ruling_id]
        return 200, {'schemaVersion': SCHEMA, **selection, 'ok': True,
                     'readAt': int(self.clock() * 1000), 'count': len(rulings), 'rulings': rulings}

    @staticmethod
    def _page(room, since_ms, *, ruling_id=None):
        """Every hydrated ruling for the window, following the core's own cursor to its end."""
        rows, cursor = [], None
        while True:
            answer = room.desk_history(since_ms=since_ms, ruling_id=ruling_id, limit=PAGE, cursor=cursor)
            if not isinstance(answer, dict) or answer.get('ok') is not True:
                message = (answer or {}).get('message') if isinstance(answer, dict) else None
                raise DeskHistoryError(503, f"The Desk's rulings could not be read: {message or 'no reading'}")
            rows.extend(item for item in answer.get('items') or [] if isinstance(item, dict))
            if ruling_id is not None or not answer.get('has_more') or not answer.get('next_cursor'):
                return rows
            cursor = answer['next_cursor']
