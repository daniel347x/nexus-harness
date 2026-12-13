"""🎛️ 📥 Standing agents in the Manager App: the allocator's and the inbox's health, and the inbox's history.

    GET /api/standing-agents[?refresh=1]                      every held role's reading from the App Room Hub's health snapshot
    GET /api/standing-agents/inbox-log?since=24h|7d|all[&refresh=1]   the inbox's history: `inbox_agent log --json`

server.Handler._standing_agents_route → StandingAgents.status() / .inbox_log(since). Status reads the App Room Hub's
cached health_snapshot — Room.health's per-role reading and Room.holder's tenure (the one standing source, W1-F1) —
status, session, page, title, reason, the wake and batch times — in the shape the page reads; the inbox's history is
the one `bash scripts/oc.sh inbox_agent log --json --since …` child, in its own process group on a worker thread. The
roles are the held roles declared by config/standing_roles.toml (`usage_db_sources.standing_roles`), never a hardcoded
pair: a new standing role appears with no code edit. Nothing here is a second store of program or conversation truth.
A reading answers again for STATUS_SECONDS (a log window for LOG_SECONDS), so the desktop and the phone polling together
start one child; identical reads in flight share it; refresh=1 reads again. A child silent for CHILD_SECONDS is stopped
with its group and answered as unavailable. The browser names no flag, path or command: only `since`, one of three fixed
windows.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

REPO = Path(__file__).resolve().parents[1]
OC_SH = REPO / 'scripts' / 'oc.sh'
SCHEMA = 1
STATUS_SECONDS = 15.0   # one status reading answers again for this long (the page polls every 20 s while shown)
LOG_SECONDS = 10.0      # one log window answers again for this long
CHILD_SECONDS = 60.0    # a status or log child that has not answered by then is stopped
WORDS = ('covering', 'in_wake', 'starting', 'overdue', 'stopped', 'unknown')
SINCE = {'24h': '24h', '7d': '7d', 'all': '0'}  # the page's window → the CLI's --since (0 = everything)


def standing_roles():
    """The held standing roles declared by config/standing_roles.toml, newest declaration first-class.

    One source (``usage_db_sources.standing_roles``, the same reading Tokens' standing lanes and the
    allocator use), never a hardcoded pair: a role added to the file appears here with no code edit.
    An unreadable declaration file answers no roles — never an invented one."""
    try:
        from usage_db_sources import standing_roles as declared
        return tuple(sorted(declared()))
    except Exception:  # noqa: BLE001 — unreadable declarations: no role is shown, never a guessed one
        return ()


def _utc(value):
    """Room's epoch-seconds fact as the CLI's UTC words (None when it has no such fact)."""
    if type(value) not in (int, float) or not value:
        return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


def _holder_data(value):
    """One Hub standing entry as the holder's data payload (a {data: …} envelope is unwrapped)."""
    if isinstance(value, Mapping) and 'number' not in value and isinstance(value.get('data'), Mapping):
        return value['data']
    return value if isinstance(value, Mapping) else {}


# @beacon[
#   id=opc-pane@standing_agents.room_status,
#   slice_labels=opc-app-surface,opc-pane,opc-allocator-agent,opc-room-api,
#   kind=ast,
#   comment=Every declared role's reading from the App Room Hub's health_snapshot in RAM: the cached Room.health role reading (preserving every shared WORDS state including in_wake, also published by app_metadata) and the per-role holder tenure (number, session, page, backend, phase) with zero request-thread Store.reader()/Room.holder opens and zero idle SQLite polls; an unavailable Hub raises, so the route reports unavailable rather than inventing a role.,
# ]
def room_status(roles=None, *, snapshot=None):
    """Every declared role's reading from the App Room Hub's health snapshot — the one standing source.

    The status word (including in_wake), holder identity, page, reason, holder existence/resumability and the wake/batch
    times all come from the Hub's cached Room.health + Room.holder projection (W1-F1); no parallel ``standing health`` CLI
    result is read for status. Raises when the Hub cannot answer, so the route reports unavailable rather than
    inventing a role. A test may hand a focused snapshot in."""
    from app_room_hub import get_hub
    declared = tuple(roles) if roles is not None else tuple(sorted(standing_roles()))
    reading = snapshot if snapshot is not None else get_hub().health_snapshot(max_age=5.0)
    if not isinstance(reading, Mapping):
        raise RuntimeError('Room store unavailable')
    health = (reading.get('health') or {}).get('data') or {}
    standing = reading.get('standing') if isinstance(reading.get('standing'), Mapping) else {}
    known = health.get('roles') if isinstance(health.get('roles'), Mapping) else {}
    out = {}
    for name in declared:
        role = known.get(name) if isinstance(known.get(name), Mapping) else {}
        holder = _holder_data(standing.get(name))
        facts = role.get('facts') if isinstance(role.get('facts'), Mapping) else {}
        number = holder.get('number')
        state = role.get('state')
        out[name] = {
            'status': state if state in WORDS else 'unknown',
            'session': holder.get('session'), 'page': holder.get('page'),
            'title': f'{name.title()}-{number:03d}' if isinstance(number, int) else None,
            'agent': None, 'reason': role.get('reason'),
            'last_wake_at': _utc(facts.get('last_done_at')),
            'next_wake_at': _utc(facts.get('next_due_at')),
            'due_at': _utc(facts.get('due_at')),
            'host': holder.get('backend') or None,
            'open': facts.get('open'), 'unhandled': facts.get('unhandled'), 'out': facts.get('out'),
            'holder_exists': role.get('holder_exists'),
            'resumable_holder': role.get('resumable_holder'),
            'backend': holder.get('backend'), 'phase': holder.get('phase')}
    return out


class StandingError(Exception):
    """A refused request (its query), answered with its HTTP code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def run_child(argv, cwd, timeout=CHILD_SECONDS):
    """One oc.sh child in its own process group → (returncode, stdout, stderr); returncode None when it did not answer
    within `timeout` and was stopped. Both pipes are drained and the child reaped; its group is killed on any exit
    path that leaves it running."""
    child = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                             start_new_session=True)
    try:
        try:
            out, err = child.communicate(timeout=timeout)
            return child.returncode, out, err
        except subprocess.TimeoutExpired:
            _kill(child)
            out, err = child.communicate()
            return None, out, (err or '') + f' (no answer within {timeout:.0f} s: stopped)'
    finally:
        if child.returncode is None:
            _kill(child)
            child.wait()


def _kill(child):
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except OSError:
        pass


class _Job:
    def __init__(self):
        self.done = threading.Event()
        self.reply = None    # (HTTP code, payload) once read


# @beacon[
#   id=opc-pane@StandingAgents,
#   slice_labels=opc-pane,opc-allocator-agent,opc-app-surface,
#   kind=ast,
#   comment=GET /api/standing-agents and /api/standing-agents/inbox-log's owner: every held role (config/standing_roles.toml via usage_db_sources.standing_roles, never a hardcoded pair) read from the App Room Hub's health_snapshot in RAM — Room.health's role reading and Room.holder's tenure, the one standing source and its page/wake/batch facts, no parallel standing-health CLI result and no request-thread reader — and the inbox's `oc.sh inbox_agent log --json --since 24h|7d|0`, an own-process-group child on a worker thread, stopped after 60 s. Status is reused 15 s and a usable log window 10 s (refresh skips it), identical reads in flight share it, an unavailable Hub answers 502 unavailable rather than a guessed role, and nothing is stored.,
# ]
class StandingAgents:
    def __init__(self, *, runner=None, clock=time.time, start=None, oc_sh=OC_SH, cwd=REPO,
                 status_seconds=STATUS_SECONDS, log_seconds=LOG_SECONDS, child_seconds=CHILD_SECONDS,
                 roles=None, room=room_status):
        self.runner = runner or run_child
        self.clock = clock
        self.start = start or (lambda work: threading.Thread(target=work, name='standing-agents', daemon=True).start())
        self.oc_sh, self.cwd = Path(oc_sh), Path(cwd)
        self.status_seconds, self.log_seconds, self.child_seconds = status_seconds, log_seconds, child_seconds
        self.roles = tuple(roles) if roles is not None else standing_roles()
        self.room = room
        self.lock = threading.Lock()
        self.jobs = {}       # key → the _Job in flight for it
        self.kept = {}       # key → (kept_at, payload): its last reading, while it still answers

    def argv(self, args):
        return ['bash', str(self.oc_sh), *args]

    def status(self, *, refresh=False, gone=None, wait=0.25):
        """Both agents' status → (HTTP code, payload), or None when the page went away while it waited."""
        return self._answer(('status',), self._read_status, self.status_seconds, refresh, gone, wait)

    def inbox_log(self, since='24h', *, refresh=False, gone=None, wait=0.25):
        """The inbox's history over one window → (HTTP code, payload), or None when the page went away."""
        if since not in SINCE:
            raise StandingError(400, 'since is 24h, 7d or all')
        return self._answer(('log', since), lambda: self._read_log(since), self.log_seconds, refresh, gone, wait)

    def _answer(self, key, work, keep, refresh, gone, wait):
        with self.lock:
            now = self.clock()
            kept = self.kept.get(key)
            if kept is not None and not refresh and now - kept[0] < keep:
                return kept[1][0], self._served(kept[1][1], True)
            job, new = self.jobs.get(key), False
            if job is None:
                job, new = _Job(), True
                self.jobs[key] = job
        if new:  # outside the lock: the worker takes it again to publish
            self.start(lambda: self._run(key, work, job))
        while not job.done.wait(wait):
            if gone is not None and gone():
                return None
        code, payload = job.reply
        return code, self._served(payload, False)

    def _served(self, payload, hit):
        return {**payload, 'servedAt': int(self.clock() * 1000), 'cacheHit': hit}

    def _run(self, key, work, job):
        reply = None
        try:
            reply = work()
        except Exception as error:  # noqa: BLE001 — a failed read is answered, never kept
            reply = (502, {'schemaVersion': SCHEMA, 'ok': False, 'error': f'Standing agents could not run oc.sh: {error}'})
        finally:
            with self.lock:
                if reply is not None and reply[0] == 200:
                    self.kept[key] = (self.clock(), reply)
                if self.jobs.get(key) is job:
                    del self.jobs[key]
            job.reply = reply or (502, {'schemaVersion': SCHEMA, 'ok': False, 'error': 'Standing agents stopped before oc.sh answered'})
            job.done.set()

    def _read_status(self):
        """Every declared role's reading from the Hub's health snapshot; no parallel standing-health child."""
        read_at = int(self.clock() * 1000)
        try:
            readings = self.room(self.roles)
        except Exception as error:  # noqa: BLE001 — Hub unreadable: answered as unavailable, never guessed
            return 502, {'schemaVersion': SCHEMA, 'ok': False,
                         'error': f'Room could not answer the standing roles: {error}'}
        agents = {name: {'ok': True, 'readAt': read_at, 'status': reading}
                  for name, reading in (readings or {}).items()}
        return 200, {'schemaVersion': SCHEMA, 'agents': agents}

    def _read_log(self, since):
        code, out, err = self.runner(self.argv(['inbox_agent', 'log', '--json', '--since', SINCE[since]]),
                                     self.cwd, self.child_seconds)
        read_at = int(self.clock() * 1000)
        text = (out or '').strip()
        try:
            events = json.loads(text) if text else None
        except ValueError:
            events = None
        if code == 0 and isinstance(events, list) and all(isinstance(e, dict) for e in events):
            return 200, {'schemaVersion': SCHEMA, 'since': since, 'ok': True, 'readAt': read_at, 'events': events}
        tail = ' '.join((err or '').split())[-300:]
        what = 'no output' if not text else 'output that is not its log JSON'
        exit_word = 'no exit: stopped' if code is None else f'exit {code}'
        return 502, {'schemaVersion': SCHEMA, 'since': since, 'ok': False, 'readAt': read_at,
                     'error': f'oc.sh inbox_agent log --json gave {what} ({exit_word})' + (f': {tail}' if tail else '')}
