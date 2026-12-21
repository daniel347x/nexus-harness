"""🎛️ 📥 Standing agents in the Manager App: each held role's seat, the engine loop, and the inbox's messages.

    GET /api/standing-agents                     every declared held role's seat, read from the core now
    GET /api/standing-agents/inbox-log?since=24h|7d|all   the messages the core addresses to role:inbox

server.Handler._standing_agents_route → StandingAgents.status() / .inbox_log(since). A role's answer is
``Room.seat("role:‹name›")`` and, for a holder, ``Room.session(holder)``; the engine loop is the
operating system's own ``systemctl show -p ActiveState,SubState,Result,NRestarts,InvocationID
oc-engine`` (Desk D-585 Note 1). The inbox's history is ``Room.messages`` for the core rows addressed to
``role:inbox`` — the core's own state words, never a private event log. The declared roles are
``config/standing_roles.toml`` through ``usage_db_sources.standing_roles``, never a hardcoded pair.

Nothing is cached, reused or watched: every request reads the core and the operating system again, and
a read that cannot answer says so by name. The one child runner left here is the App's synchronous
``oc.sh`` reader (``backup_status`` uses it); it finishes by its own answer or a transport error, never
by a caller's clock.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time
import tomllib

REPO = Path(__file__).resolve().parents[1]
OC_SH = REPO / 'scripts' / 'oc.sh'
SCHEMA = 1
# The core's own messages.state vocabulary (engine.room._MESSAGE_STATES): the words the App may read.
MESSAGE_STATES = ('waiting', 'passing', 'passed', 'not known', 'returned')
INBOX = 'role:inbox'
WORDS = ('covering', 'in_wake', 'starting', 'overdue', 'stopped', 'unknown')
SINCE = {'24h': 24 * 60 * 60, '7d': 7 * 24 * 60 * 60, 'all': None}

_SCRIPTS = str(REPO / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.room import Room  # noqa: E402


class StandingError(Exception):
    """A refused request (its query) or an unreadable core answer, with the HTTP code the route answers."""

    def __init__(self, code, *messages):
        text = messages[-1] if messages else ''
        super().__init__(text)
        self.code = code
        self.kind = messages[0] if len(messages) > 1 else None


def open_room():
    """One read-only Room snapshot for this request; the caller closes ``room.store``."""
    return Room.open()


def standing_roles(path=None):
    """The held standing roles declared by config/standing_roles.toml (OC_STANDING_ROLES aware).

    A role added to the file appears here with no code edit. An unreadable or empty declaration is
    refused by name, never shown as "no standing roles".
    """
    raw_path = path if path is not None else (os.environ.get('OC_STANDING_ROLES') or (REPO / 'config' / 'standing_roles.toml'))
    try:
        data = tomllib.loads(Path(raw_path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise StandingError(503, 'unavailable',
                            f'config/standing_roles.toml could not be read: {error}') from None
    table = data.get('role') if isinstance(data, dict) else None
    roles = tuple(sorted(
        name for name, entry in (table.items() if isinstance(table, dict) else ())
        if isinstance(entry, dict) and not entry.get('adopt') and not entry.get('elect')
    ))
    if not roles:
        raise StandingError(503, 'unavailable',
                            'config/standing_roles.toml declared no held standing roles; no role is shown')
    return roles


def engine_reading():
    """The engine loop's own systemd facts, read once per request (Desk D-585 Note 1; display only, never stored)."""
    try:
        done = subprocess.run(
            ['systemctl', 'show', 'oc-engine',
             '--property=ActiveState,SubState,Result,NRestarts,InvocationID'],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace')
    except OSError as error:
        return {'ok': False, 'error': f'{type(error).__name__}: {error}'[:300]}
    if done.returncode != 0:
        return {'ok': False, 'exit': done.returncode,
                'error': ' '.join((done.stderr or '').split())[-300:] or 'systemctl show failed'}
    values = {}
    for line in (done.stdout or '').splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            values[key] = value
    restarts = values.get('NRestarts', '')
    return {'ok': True, 'activeState': values.get('ActiveState'), 'subState': values.get('SubState'),
            'result': values.get('Result'),
            'nRestarts': int(restarts) if restarts.isdigit() else None,
            'invocationId': values.get('InvocationID')}


def run_child(argv, cwd):
    """One oc.sh child in its own process group → (returncode, stdout, stderr).

    It finishes by its own answer or a transport error; there is no wall-clock cutoff and no retry.
    """
    child = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                             start_new_session=True)
    out, err = child.communicate()
    return child.returncode, out, err


# @beacon[
#   id=opc-pane@_role_reading,
#   slice_labels=opc-pane,opc-app-surface,opc-session-lifecycle,
#   kind=ast,
#   comment=One held role's seat and holder facts from Room (spec [ap:40QKKD] §2.2, §4.3, §5.1, P11): stopped when purged (deleted), stood down (Room.stood_down), act-stopped (wakes on a message), crashed (process gone), or live_state stopped; unknown when process is not known; else covering.,
# ]
def _role_reading(room, name):
    """One held role's seat and holder facts; the status word states only what the core recorded."""
    answer = room.seat('role:' + name)
    if not isinstance(answer, dict) or answer.get('ok') is not True:
        message = (answer or {}).get('message') if isinstance(answer, dict) else None
        raise StandingError(503, 'unavailable', f"Room.seat('role:{name}') answered: {message or 'no reading'}")
    seat = answer.get('data') or {}
    number = seat.get('seat_number')
    reading = {'status': 'stopped', 'session': None, 'page': None,
               'title': f'{name.title()}-{number:03d}' if type(number) is int else None,
               'agent': None, 'reason': 'no holder recorded',
               'last_wake_at': None, 'next_wake_at': None, 'due_at': None,
               'host': None, 'open': None, 'unhandled': None, 'out': None,
               'holder_exists': False, 'resumable_holder': None, 'backend': None, 'phase': None,
               'live_context': None, 'last_turn_outcome': None}
    holder = seat.get('holder') if seat.get('status') == 'held' else None
    if not isinstance(holder, str) or not holder:
        return reading
    session_answer = room.session(holder)
    if not isinstance(session_answer, dict) or session_answer.get('ok') is not True:
        message = (session_answer or {}).get('message') if isinstance(session_answer, dict) else None
        raise StandingError(503, 'unavailable', f'Room.session({holder}) answered: {message or "no reading"}')
    session = session_answer.get('data') or {}
    process = session.get('process')
    if session.get('purge_state') == 'purged':
        status, reason = 'stopped', 'its holder has been deleted from disk'
    elif room.stood_down(session):
        status, reason = 'stopped', 'its holder is stood down'
    elif session.get('ended_by_act') is True:
        status, reason = 'stopped', 'its holder is stopped; a message wakes it'
    elif process == 'gone':
        status, reason = 'stopped', 'its holder process is gone'
    elif session.get('live_state') == 'stopped':
        status, reason = 'stopped', 'its holder is stopped; a message wakes it'
    elif process == 'not known':
        status, reason = 'unknown', 'its holder process could not be read'
    else:
        status, reason = 'covering', None
    return {**reading, 'status': status, 'session': holder, 'page': session.get('socket'),
            'reason': reason, 'host': session.get('engine'), 'holder_exists': True,
            'backend': session.get('engine'),
            'live_context': session.get('live_context'),
            'last_turn_outcome': session.get('last_turn_outcome')}


# @beacon[
#   id=opc-pane@StandingAgents,
#   slice_labels=opc-pane,opc-allocator-agent,opc-app-surface,
#   kind=ast,
#   comment=GET /api/standing-agents and its inbox log's owner, read fresh per request: every held role from config/standing_roles.toml (OC_STANDING_ROLES aware, never a hardcoded pair) through Room.seat + Room.session + Room.stood_down (covering while a running, non-stood-down holder has a live process; stopped when none, purged, stood down, stopped or gone; unknown when its process cannot be read), the engine loop through systemctl show oc-engine, and the inbox history through Room.messages for role:inbox. Zero cache, TTL, worker thread, child status read or private event log; an unreadable core or declaration answers by name.,
# ]
class StandingAgents:
    def __init__(self, *, room=None, roles=None, clock=None, engine=None):
        self.room = room or open_room
        self.roles = tuple(roles) if roles is not None else None
        self.clock = clock or time.time
        self.engine = engine or engine_reading

    def _roles(self):
        return self.roles if self.roles is not None else standing_roles()

    def status(self):
        """Both agents' seats and the engine loop → (HTTP code, payload)."""
        read_at = int(self.clock() * 1000)
        roles = self._roles()
        try:
            room = self.room()
            try:
                agents = {name: {'ok': True, 'readAt': read_at, 'status': _role_reading(room, name)}
                          for name in roles}
            finally:
                room.store.close()
        except StandingError:
            raise
        except Exception as error:  # noqa: BLE001 - an unreadable core is answered by name at the route
            raise StandingError(503, 'unavailable',
                                f'the standing roles could not be read: {type(error).__name__}: {error}') from None
        return 200, {'schemaVersion': SCHEMA, 'ok': True, 'readAt': read_at,
                     'engine': self.engine(), 'agents': agents}

    def inbox_log(self, since='24h'):
        """The core's messages addressed to role:inbox over one window → (HTTP code, payload)."""
        if since not in SINCE:
            raise StandingError(400, 'since is 24h, 7d or all')
        read_at = int(self.clock() * 1000)
        since_epoch = None if SINCE[since] is None else self.clock() - SINCE[since]
        try:
            room = self.room()
            try:
                events = []
                for state in MESSAGE_STATES:
                    events.extend(self._messages(room, state, since_epoch))
            finally:
                room.store.close()
        except StandingError:
            raise
        except Exception as error:  # noqa: BLE001 - an unreadable core is answered by name at the route
            raise StandingError(503, 'unavailable',
                                f'the inbox messages could not be read: {type(error).__name__}: {error}') from None
        events.sort(key=lambda row: (row.get('at') or 0, row.get('messageId') or 0))
        return 200, {'schemaVersion': SCHEMA, 'since': since, 'ok': True, 'readAt': read_at, 'events': events}

    @staticmethod
    def _messages(room, state, since_epoch):
        """Every core message row in one state addressed to the inbox, keyset-paged through Room's own cursor."""
        rows, cursor = [], None
        while True:
            answer = room.messages(to=INBOX, state=state, limit=500, cursor=cursor, created_after=since_epoch)
            if not isinstance(answer, dict) or answer.get('ok') is not True:
                message = (answer or {}).get('message') if isinstance(answer, dict) else None
                raise StandingError(503, 'unavailable',
                                    f'Room.messages(to={INBOX!r}, state={state!r}) answered: {message or "no reading"}')
            rows.extend(_event(row) for row in answer.get('items') or [] if isinstance(row, dict))
            if not answer.get('has_more') or not answer.get('next_cursor'):
                return rows
            cursor = answer['next_cursor']


def _event(row):
    """One core message row as a log entry: its own state word and timestamps, no second classification."""
    state = row.get('state')
    return {'at': row.get('created_at'), 'event': f'message.{state}', 'state': state,
            'messageId': row.get('id'), 'key': row.get('key'), 'kind': row.get('kind'),
            'sender': row.get('sender'), 'to': row.get('to'),
            'passedAt': row.get('passed_at'), 'returnedWhy': row.get('returned_why'),
            'replyError': row.get('reply_error'),
            'summary': f"{row.get('key')} ({row.get('kind')}) {state}"}
