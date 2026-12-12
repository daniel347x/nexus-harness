"""The Manager App's seal queue: one persisted queue in the engine's program records, one worker thread, one child at a time.

    server.main()  →  SealQueue().start()      (never at import: the pane's tests import server.py)

Every press is an entry, a single Seal and every row of a Seal all alike. The worker runs the locked seal contract
(`scripts/oc_seal.py`, `oc.sh seal ‹core› --via app:… --json …`) as a child in its own process group, reads its JSON
reply and exit code, and waits two seconds before the next. The child is also tied to the pane thread that started
it: a pane killed while a child runs leaves no orphan retrying a daemon that never answers. The queue survives a pane
restart: every entry lives in `prog_records(kind='seal_request')` and the global pause/deadline/dock counters in
`prog_meta('seal_queue_meta')`, written through `ProgRecords.queue_mutate` in one SQLite transaction (no file and no
lock), so an entry that was running when the pane stopped is looked at again ten minutes later (the script looks
before it writes, so a retry never doubles a seal). Every read and write fails closed with `ProgNotMigrated` until
`prog_meta['records_migrated_at']` is set.

A ⏸ Pause or ▶ Unpause press (U03 [ap:2UPBBM] §6.9) is an entry too, one program at a time and never a batch (there
is no bulk Pause): the worker runs the pause record's one writer, `oc.sh pause ‹core› --by Dan --via app:… --json`
(`--undo` to unpause), whose reply is the seal's envelope with the same refusal classes, so every rule below holds for
it (an `uncertain` write is looked at again, never re-sent blind: the script finds the asked state and answers no-op).

Classes, as the queue sees them (the script's refusal classes):
- account (WFB, blocked writes, a rate limit, an unexpected 403): everything pauses until Dan presses Resume;
  nothing is re-sent by itself.
- a child past its 10-minute deadline (process group killed), or an `uncertain` reply: the entry waits 10 minutes
  and runs again (the script looks first); two deadlines in a row pause the queue.
- dock (the seals Dock not writable): its row says so; two in a row pause the queue.
- locked ("Still sealing elsewhere"): back of the queue, a minute later.
- anything else (running, unreadable, transient, conflict, archived, usage): its row says so, with no retry; a
  single press is pressed again, and Seal all only ever touches what is still unsealed.
"""
from __future__ import annotations

from copy import deepcopy
import json
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

_SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from engine.prog import ProgRecords  # noqa: E402  (the one program-records writer/reader)
from engine.store import ProgNotMigrated, StaleBuildError, Store  # noqa: E402  (the engine's one SQLite store; never a bare sqlite3 connection)

from app_room_hub import HubUnavailableError, get_hub  # noqa: E402  (the App's one published engine reader)

REPO = Path(__file__).resolve().parents[1]
OC_SH = REPO / 'scripts' / 'oc.sh'
GAP = 2.0                     # seconds between children
DEADLINE = 600.0              # a child's wall-clock deadline
REAP_GRACE = 15.0             # seconds a killed child group gets to be reaped before its pipes are closed
RETRY_AFTER = 600.0           # an uncertain entry runs again no sooner than this
LOCKED_AFTER = 60.0           # "Still sealing elsewhere": back of the queue, this much later
KEEP_FINISHED = 400           # finished entries kept for their rows and toasts
_QUEUE_ORDER = 1e-6           # a one-microsecond step keeps queued_at strictly monotonic (press order) in SQLite
VIAS = ('app:phone', 'app:desktop')
OUTCOMES = ('auto', 'completed', 'stopped')
ACTIONS = ('seal', 'release', 'release_revoke', 'pause', 'unpause')
SINGLE = ('pause', 'unpause')  # Dan's ⏸ / ▶ on one program's ⋯: one item, never a batch (U03: no bulk Pause)


class QueueError(Exception):
    """A refused queue change (bad request)."""


_PYTHON = sys.executable or 'python3'


def _plain(value):
    """A frozen Hub projection as an ordinary mutable copy (mapping proxies and tuples unwrapped)."""
    if hasattr(value, 'items'):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


# A fixed stdlib bootstrap, started by -c in the child's own PID: mark the process to die with the pane that started
# it (PR_SET_PDEATHSIG), close the one race left by Popen's ordinary fork/exec — the pane dying before the mark lands
# is caught by comparing getppid() to the pane PID captured before Popen — then exec the real argv in that same PID.
# No Python code runs between fork and exec, so a threaded pane cannot deadlock in a preexec hook.
_DIE_WITH_PARENT = (
    "import ctypes, os, signal, sys\n"
    "expected = int(sys.argv[1])\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:\n"
    "    raise OSError(ctypes.get_errno(), 'Could not bind seal child to its pane parent')\n"
    "if os.getppid() != expected:\n"
    "    os._exit(70)\n"
    "os.execvp(sys.argv[2], sys.argv[2:])\n"
)


def _kill_and_reap(child):
    """Kill only this child's own process group and reap it; every abandoned read ends here."""
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except OSError:
        try:
            child.kill()
        except OSError:
            pass
    try:
        out, err = child.communicate(timeout=REAP_GRACE)
        return out or '', err or ''
    except Exception:  # noqa: BLE001 — an abandoned read must still not leave the child running
        for pipe in (child.stdout, child.stderr):
            try:
                pipe.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            child.wait(timeout=REAP_GRACE)
        except Exception:  # noqa: BLE001
            pass
        return '', ''


# @beacon[
#   id=opc-pane@_child,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Runs one seal or scan child under its existing process-group deadline. On Linux a fresh stdlib bootstrap checks PR_SET_PDEATHSIG and the captured pane PID before execing the real argv in the same PID; no threaded preexec hook or silent untied launch. Deadline and abandoned-read cleanup target only this owned group.,
# ]
def _child(argv, deadline):
    """Run one seal child in its own process group → (returncode | 'deadline', stdout, stderr).

    On Linux the command is started through the _DIE_WITH_PARENT bootstrap: the process is tied to the pane thread
    that started it, then execs the real argv in the same PID, so a pane killed mid-scan leaves no orphan (exactly
    how stuck seal scans accumulated before). While the pane lives, the process-group deadline still bounds a daemon
    that never answers. A child killed this way is the same 'uncertain' case the queue already recovers: an entry
    running at a restart is looked at again before anything is written.
    """
    command = [_PYTHON, '-c', _DIE_WITH_PARENT, str(os.getpid()), *argv] if sys.platform == 'linux' else argv
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding='utf-8', errors='replace', start_new_session=True)
    try:
        out, err = child.communicate(timeout=deadline)
        return child.returncode, out, err
    except subprocess.TimeoutExpired:
        out, err = _kill_and_reap(child)
        return 'deadline', out, err
    except BaseException:
        _kill_and_reap(child)
        raise


# @beacon[
#   id=opc-pane@SealQueue,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The Manager App's one persisted queue for Seal, Unseal, Release, Revoke release and (U03) ⏸ Pause / ▶ Unpause, stored in the engine's prog_records(kind='seal_request') and prog_meta('seal_queue_meta') through ProgRecords.queue_mutate (one SQLite transaction, zero queue file, zero flock, fail-closed ProgNotMigrated before records_migrated_at), and its one worker thread: every idle recover()/_next() read comes from the App Room Hub's frozen seal_queue in RAM (zero SQLite poll; a custom injected store keeps its own read in tests), and only a running recovery or a due queued entry opens Store.open()/BEGIN IMMEDIATE. A startup recovery deferred by a pre-cutover gate or an unavailable Hub stays unrecovered and retries, never inferring an empty queue, then runs oc.sh seal, release or pause --via app:… --json one child at a time with a 2 s gap and a 10-minute process-group deadline. The idle wait is the next due not_before from RAM or five seconds, whichever is sooner, and a Hub publication that changes the seal queue wakes it immediately. Release records Dan's press with its device and fixed reason; finished entries supply its Undo without a second store. Pause and Unpause take one program, never a batch, and run oc.sh pause CORE --by Dan (--undo to unpause), the pause record's one writer, whose reply carries the seal's classes. Account pauses until Resume, two deadlines or two dock refusals pause, uncertain/deadline entries look again after 10 minutes, an entry running at a restart is looked at again, and queued_at stays monotonic so the persisted order is the press order. Every write captures this thread's committed event id (last_committed_event_id) before its store closes so the App route can wait on the Hub's own cursor. A breaking-epoch StaleBuildError logs once and pauses the drain, leaving every entry durable for the next start instead of crashing the pane. The child dies with the pane thread that started it (PR_SET_PDEATHSIG), so a killed pane leaves no orphan.,
# ]
class SealQueue:
    def __init__(self, *, store=None, runner=None, clock=time.time, gap=GAP, deadline=DEADLINE,
                 lock_seconds=5.0):
        self._store = store
        self.runner = runner or _child
        self.clock, self.gap, self.deadline, self.lock_seconds = clock, gap, deadline, lock_seconds
        self._mutex = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._recovered = False
        self._events = threading.local()      # this calling thread's last committed event id
        self._queue_doc = None                # the Hub publication the callback last saw (a reference, not an id)
        self._subscribed = False

    @property
    def last_committed_event_id(self) -> int | None:
        """This calling thread's last committed queue event (after submit/unseal/cancel/dismiss/resume), else None."""
        return getattr(self._events, 'last_event_id', None)

    # ------------------------------------------------------------------ the records

    def _change(self, change):
        """Run one queue read-modify-write inside one prog transaction, under the in-process mutex.

        The injected store serves the pane and its tests; a production pane opens the engine store for the write and
        closes it again. ``ProgRecords.queue_mutate`` owns the atomic document, pruning past ``KEEP_FINISHED`` and the
        ``prog.seal_request_changed`` events; an unmigrated store refuses before the transaction with zero writes.
        The committed event id is captured on this thread before the store closes, so a concurrent HTTP writer can
        never clobber or regress another's receipt.
        """
        with self._mutex:
            self._events.last_event_id = None
            if self._store is not None:
                result = ProgRecords(self._store, clock=self.clock).queue_mutate(change)
                self._events.last_event_id = getattr(self._store, 'last_tx_event_id', None)
                return result
            with Store.open() as store:
                result = ProgRecords(store, clock=self.clock).queue_mutate(change)
                self._events.last_event_id = getattr(store, 'last_tx_event_id', None)
                return result

    @staticmethod
    def _append(entries, new, now):
        """Append new entries after every existing one (SQLite orders by queued_at, id; keep press order monotonic)."""
        latest = max(max((float(entry.get('queued_at') or 0.0) for entry in entries), default=0.0), float(now))
        for offset, entry in enumerate(new, start=1):
            entry['queued_at'] = latest + offset * _QUEUE_ORDER
            entries.append(entry)

    # ------------------------------------------------------------------ requests

    def submit(self, items, *, via, batch=False, action='seal'):
        """Queue Seal, Release, Revoke release, Pause or Unpause; → the new entries. Seal items also take outcome and
        clear_star. Pause and Unpause are Dan's press on one program's ⋯: exactly one item and never a batch."""
        if via not in VIAS:
            raise QueueError(f'via must be one of {VIAS}')
        if action not in ACTIONS:
            raise QueueError('action must be seal, release, release_revoke, pause or unpause')
        if action in SINGLE and (batch or len(items) != 1):
            raise QueueError(f'{action} takes one program at a time, never a batch (no bulk Pause)')
        batch_id = uuid.uuid4().hex[:10] if batch else None
        new = []
        for item in items:
            if not isinstance(item, dict):
                raise QueueError('each queue item must be an object with a program core')
            core = str((item or {}).get('core') or '')
            outcome = (item or {}).get('outcome') or 'auto'
            if not re.fullmatch(r'[A-Z0-9]{6}', core) or outcome not in OUTCOMES:
                raise QueueError(f'bad seal item {item!r}')
            new.append(self._entry(core, action, via, outcome=outcome if action == 'seal' else None,
                                   clear_star=action == 'seal' and bool(item.get('clear_star')),
                                   batch=batch_id))

        def change(data):
            self._append(data['entries'], new, self.clock())
            return deepcopy(new)
        result = self._change(change)
        self._wake.set()
        return result

    def unseal(self, cores, *, via):
        """Unseal (Undo). A seal of the same core still queued is simply removed (the two cancel out); otherwise an
        Unseal is queued, behind a seal that is running now ("Already sealing. Will unseal right after.")."""
        if via not in VIAS:
            raise QueueError(f'via must be one of {VIAS}')

        def change(data):
            out = []
            added = []
            for core in cores:
                queued = [e for e in data['entries'] if e['core'] == core and e['action'] == 'seal'
                          and e['state'] == 'queued']
                if queued:
                    for e in queued:
                        e.update(state='cancelled', ended_at=self.clock(), message='Cancelled before it started')
                    out.append({'core': core, 'cancelled': [e['id'] for e in queued]})
                    continue
                entry = self._entry(core, 'reopen', via)
                if any(e['core'] == core and e['state'] == 'running' for e in data['entries']):
                    entry['message'] = 'Already sealing. Will unseal right after.'
                added.append(entry)
                out.append(entry)
            self._append(data['entries'], added, self.clock())
            return deepcopy(out)
        result = self._change(change)
        self._wake.set()
        return result

    def cancel(self, ids=(), batch=None):
        """Remove entries not yet started (by id, or a whole Seal all by its batch id)."""
        def change(data):
            gone = []
            for e in data['entries']:
                if e['state'] == 'queued' and (e['id'] in ids or (batch and e.get('batch') == batch)):
                    e.update(state='cancelled', ended_at=self.clock(), message='Cancelled before it started')
                    gone.append(e['id'])
            return gone
        return self._change(change)

    def dismiss(self, ids):
        """Forget finished rows the browser has shown."""
        def change(data):
            data['entries'] = [e for e in data['entries'] if not (e['id'] in ids and e['state'] not in
                                                                  ('queued', 'running'))]
            return True
        return self._change(change)

    def resume(self):
        def change(data):
            data.update(paused=None, deadlines=0, docks=0)
            return True
        result = self._change(change)
        self._wake.set()
        return result

    def status(self):
        """The ten-second answer's block: paused, and every entry (queued, running and recent finished).

        Strictly read-only: the injected store (tests/CLI) reads ``ProgRecords.seal_queue_status`` as before; the
        production worker reads the App Room Hub's frozen ``seal_queue`` in RAM — zero SQLite and zero idle FDs.
        An unmigrated store (or a Hub publication before the records migration) raises ``ProgNotMigrated`` and an
        unavailable Hub raises ``HubUnavailableError`` so the route answers 503 instead of "queue idle", and the
        worker retries rather than assuming nothing is queued."""
        with self._mutex:
            if self._store is not None:
                data = ProgRecords.seal_queue_status(self._store)
            else:
                snapshot = get_hub().snapshot()
                if getattr(snapshot, 'status', None) != 'ready':
                    raise HubUnavailableError('the App Room Hub has no ready snapshot')
                if getattr(snapshot, 'prog_migrated', True) is False:
                    raise ProgNotMigrated("prog_records migration pending (prog_meta['records_migrated_at'] unset)")
                data = getattr(snapshot, 'seal_queue', None)
                data = data if hasattr(data, 'items') else {}
        return {'paused': _plain(data.get('paused')),
                'entries': [_plain(entry) for entry in data.get('entries') or ()],
                'as_of': self.clock()}

    def _entry(self, core, action, via, *, outcome=None, clear_star=False, batch=None):
        return {'id': uuid.uuid4().hex[:12], 'core': core, 'action': action, 'via': via, 'outcome': outcome,
                'clear_star': clear_star, 'batch': batch, 'state': 'queued', 'queued_at': self.clock(),
                'not_before': 0, 'attempts': 0, 'started_at': None, 'ended_at': None, 'reply': None,
                'message': None}

    # ------------------------------------------------------------------ the worker

    def recover(self):
        """At start: an entry the pane left running is looked at again, no sooner than RETRY_AFTER.

        The pre-check reads the Hub's frozen queue in RAM (a custom injected store reads itself); an unavailable
        Hub raises before anything is written, so ``_recovered`` stays false and the worker retries rather than
        concluding that nothing was running."""
        if self._store is None:
            # Read-only pre-check: avoid opening Store.open() / BEGIN IMMEDIATE when nothing was left running.
            snap = self.status()
            if not any(e.get('state') == 'running' for e in snap['entries']):
                self._recovered = True
                return True
        def change(data):
            for e in data['entries']:
                if e['state'] == 'running':
                    e.update(state='queued', not_before=self.clock() + RETRY_AFTER,
                             message="Interrupted by a pane restart. Couldn't confirm; will look first and retry.")
            return True
        result = self._change(change)
        self._recovered = True
        return result

    def argv(self, entry):
        if entry['action'] in SINGLE:   # the pause record's one writer (U03 §5.3); Dan's press, its door
            return ['bash', str(OC_SH), 'pause', entry['core'], '--by', 'Dan', '--via', entry['via'], '--json'] + (
                ['--undo'] if entry['action'] == 'unpause' else [])
        if entry['action'] in ('release', 'release_revoke'):
            return ['bash', str(OC_SH), 'release', entry['core'], '--via', entry['via'], '--json',
                    '--by', 'Dan', '--reason', 'pressed Release in the Manager App'] + (
                        ['--revoke'] if entry['action'] == 'release_revoke' else [])
        args = ['bash', str(OC_SH), 'seal', entry['core'], '--via', entry['via'], '--json']
        if entry['action'] == 'reopen':
            return args + ['--reopen']
        args += ['--outcome', entry.get('outcome') or 'auto']
        if entry.get('clear_star'):
            args.append('--clear-star')
        if entry.get('batch'):
            args.append('--no-archive')   # a Seal all leaves the History copy to the daily sweep
        return args

    def _next(self):
        if self._store is None:
            # Idle pre-check on the Hub's frozen queue in RAM: never open Store.open() or BEGIN IMMEDIATE every
            # five seconds while the queue is empty or paused. An unavailable Hub raises, never "nothing queued".
            snap = self.status()
            if snap['paused']:
                return None
            now = self.clock()
            if not any(e.get('state') == 'queued' and (e.get('not_before') or 0) <= now for e in snap['entries']):
                return None
        def change(data):
            if data['paused']:
                return None
            now = self.clock()
            for e in data['entries']:
                if e['state'] == 'queued' and (e.get('not_before') or 0) <= now:
                    e.update(state='running', started_at=now, attempts=(e.get('attempts') or 0) + 1)
                    return deepcopy(e)
            return None
        return self._change(change)

    def run_one(self):
        """Run the next due entry, if any → its finished copy, or None."""
        if not self._recovered:
            self.recover()
        entry = self._next()
        if entry is None:
            return None
        code, out, err = self.runner(self.argv(entry), self.deadline)
        reply = None
        for line in reversed((out or '').strip().splitlines()):
            try:
                reply = json.loads(line)
                break
            except ValueError:
                continue
        if code == 75 and (((reply or {}).get('error') or {}).get('code') == 'stale_build'
                           or 'stale build' in str(err or '').lower()):
            # The CLI met the same epoch fence as this process would. Do not turn the
            # still-durable running request into a refusal or spend its retry budget.
            logging.getLogger(__name__).warning(
                'seal queue paused (stale build): child exited 75; the request stays durable for restart')
            self._stop.set()
            self._wake.set()
            return None
        return self._change(lambda data: self._finish(data, entry['id'], code, reply, err))

    def _finish(self, data, entry_id, code, reply, err):
        e = next(x for x in data['entries'] if x['id'] == entry_id)
        now = self.clock()
        e.update(ended_at=now, reply=reply)
        if code == 'deadline':
            data['deadlines'] = data.get('deadlines', 0) + 1
            e.update(state='queued', not_before=now + RETRY_AFTER,
                     message="Workflowy isn't responding to the seal. Couldn't confirm; will look first and retry.")
            if data['deadlines'] >= 2:
                data['paused'] = {'class': 'deadline', 'at': now, 'message':
                                  'Seals are paused: two in a row passed their 10-minute deadline. Resume when '
                                  'Workflowy answers again.'}
            return deepcopy(e)
        data['deadlines'] = 0
        if not isinstance(reply, dict) or 'ok' not in reply:
            e.update(state='queued' if e['attempts'] < 3 else 'uncertain', not_before=now + RETRY_AFTER,
                     message=f"No reply from the seal script (exit {code}). Couldn't confirm; will look first and "
                             f"retry. {(err or '').strip()[-160:]}")
            return deepcopy(e)
        if reply.get('ok'):
            data['docks'] = 0
            e.update(state='done', message=reply.get('message'))
            return deepcopy(e)
        cls = (reply.get('refusal') or {}).get('class')
        e['message'] = reply.get('message')
        if cls == 'account':
            e['state'] = 'refused'
            data['paused'] = {'class': 'account', 'at': now, 'message':
                              f"Seals are paused: Workflowy refused for the account ({reply.get('message')}). Nothing "
                              "is re-sent by itself; press Resume when it clears."}
        elif cls == 'uncertain' and e['attempts'] < 3:
            e.update(state='queued', not_before=now + RETRY_AFTER,
                     message="Couldn't confirm the write. Will look first and retry.")
        elif cls == 'locked' and e['attempts'] < 4:
            latest = max([float(other.get('queued_at') or 0.0) for other in data['entries'] if other is not e]
                         + [now])
            data['entries'].remove(e)
            data['entries'].append(e)
            e.update(state='queued', not_before=now + LOCKED_AFTER, message='Still sealing elsewhere. Will try again.',
                     queued_at=latest + _QUEUE_ORDER)
        else:
            e['state'] = 'refused'
            if cls == 'dock':
                data['docks'] = data.get('docks', 0) + 1
                if data['docks'] >= 2:
                    data['paused'] = {'class': 'dock', 'at': now, 'message':
                                      "Seals are paused: the 🔒 Seals of archived programs Dock isn't writable. Ask a "
                                      'Manager, then Resume.'}
        return deepcopy(e)

    def start(self):
        """Recover, subscribe to the Hub's publication, then the one worker thread (daemon)."""
        if self._store is None and not self._subscribed:
            # A RAM callback: the Hub's next publication of a changed seal queue wakes the worker (prog.seal_request).
            get_hub().on_snapshot(self._on_snapshot)
            self._subscribed = True
        try:
            self.recover()
        except Exception:  # noqa: BLE001 — an unmigrated/unreadable store or unavailable Hub still starts the
            pass           # worker, which fails closed on every tick; HTTP status/queue answers fail closed too
        self._thread = threading.Thread(target=self._loop, name='seal-queue', daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _on_snapshot(self, snapshot):
        """Hub publication callback (hub thread): wake the worker when the seal queue document actually changed."""
        if getattr(snapshot, 'status', None) != 'ready':
            return
        document = getattr(snapshot, 'seal_queue', None)
        if document is not getattr(self, '_queue_doc', None):
            self._queue_doc = document
            self._wake.set()

    def _idle_wait(self):
        """The idle worker's wait: the next queued retry's RAM not_before, or five seconds, whichever is sooner.

        Never a SQLite poll and never an inferred empty queue: an unavailable Hub or injected-store failure is
        the ordinary five-second retry, so the worker keeps looking until the Hub answers."""
        try:
            if self._store is not None:
                entries = ProgRecords.seal_queue_status(self._store).get('entries') or ()
            else:
                snapshot = get_hub().snapshot()
                if (getattr(snapshot, 'status', None) != 'ready'
                        or getattr(snapshot, 'prog_migrated', True) is False):
                    return self.lock_seconds
                document = getattr(snapshot, 'seal_queue', None)
                entries = (document.get('entries') if hasattr(document, 'get') else None) or ()
            now = self.clock()
            upcoming = [float(entry.get('not_before') or 0.0) - now for entry in entries
                        if hasattr(entry, 'get') and entry.get('state') == 'queued'
                        and float(entry.get('not_before') or 0.0) > now]
        except Exception:  # noqa: BLE001 — an unreadable queue is retried, never read as empty
            return self.lock_seconds
        return max(0.0, min(self.lock_seconds, min(upcoming))) if upcoming else self.lock_seconds

    def _loop(self):
        while not self._stop.is_set():
            try:
                done = self.run_one()
            except StaleBuildError as error:
                # W5-B.6: this App build is older than the store's breaking epoch. Pause the drain (never crash the
                # pane): every queued entry stays durable in prog_records for the next start, after the cutover order
                # has restarted V1/V2. Logged once; the process never retries against a store it cannot write.
                logging.getLogger(__name__).warning(
                    'seal queue paused (stale build): %s; queued entries stay durable for the next start', error)
                self._stop.set()
                self._wake.set()
                return
            except Exception:  # noqa: BLE001 — a broken entry never kills the worker; the next tick tries again
                self._wake.wait(timeout=self.lock_seconds)
                self._wake.clear()
                continue
            if done is None:
                self._wake.wait(timeout=self._idle_wait())
                self._wake.clear()
            else:
                self._stop.wait(self.gap)


SCAN_DEADLINE = 300.0         # one listing child's wall-clock deadline
SCAN_EVERY = 1800.0           # the seal scan's own interval (30 minutes); never the shared idle-scan setting
NOTES_EVERY = 3600.0          # the seal-note check (A8, C8, an Unseal that will refuse): hourly


# @beacon[
#   id=opc-pane@SealScan,
#   slice_labels=opc-pane,opc-history,opc-programs,
#   kind=ast,
#   comment=The status scan's pane thread: a minute after start, then every independent SCAN_EVERY (30 minutes), one nice-19 seal --unsealed child receives --root-cache and the last --changed-since MARK. Only the child owns the root-read file; it rejudges every program and rereads only moved or missing roots. Start and daily scans omit MARK; unreadable Program Core or cache makes the child scan fully. Seal notes ride hourly. Publish the full-row answer before one concise summary; a failed child keeps the last answer and MARK. Existing deadline and PR_SET_PDEATHSIG ownership stay unchanged; no Workflowy read on a request thread.,
# ]
class SealScan:
    FULL_EVERY = 86400.0

    def __init__(self, *, runner=None, clock=time.time, every=None, delay=60.0, deadline=SCAN_DEADLINE):
        self.runner = runner or _child
        self.clock, self.delay, self.deadline = clock, delay, deadline
        self.every = every
        self._mutex = threading.Lock()
        self._stop = threading.Event()
        self._mark = None
        self._full_at = None
        self._root_cache = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local' / 'state') / (
            'opencode-companion/pane/seal-roots.json')
        self._last = {'as_of': None, 'programs': [], 'seal_notes': [], 'notes_as_of': None, 'error': None,
                      'running': False}

    def status(self):
        with self._mutex:
            return deepcopy(self._last)

    def argv(self, notes):
        argv = ['nice', '-n', '19', 'bash', str(OC_SH), 'seal', '--root-cache', str(self._root_cache)]
        if self._mark is not None and self._full_at is not None and self.clock() - self._full_at < self.FULL_EVERY:
            argv += ['--changed-since', self._mark]
        return argv + ['--unsealed', '--json'] + (['--seal-notes'] if notes else [])

    def run_once(self):
        """Publish one freshly judged sweep and its MARK; roots stay in the child, notes ride hourly.

        The first successful sweep and one every 24 hours omit MARK. A child that cannot read Program Core returns
        no MARK, so subsequent sweeps stay full until it can. A failed child advances neither MARK nor the full clock.
        """
        started = self.clock()
        with self._mutex:
            last_notes = self._last['notes_as_of']
            self._last['running'] = True
        notes = last_notes is None or self.clock() - last_notes >= NOTES_EVERY
        try:
            argv = self.argv(notes)
            code, out, err = self.runner(argv, self.deadline)
            data = None
            for line in reversed((out or '').strip().splitlines()):
                try:
                    data = json.loads(line)
                    break
                except ValueError:
                    continue
            if code == 'deadline' or not isinstance(data, dict) or not isinstance(data.get('programs'), list):
                raise RuntimeError('the status scan passed its deadline' if code == 'deadline' else
                                   f'the status scan gave no answer (exit {code}): {(err or "").strip()[-200:]}')
            with self._mutex:
                as_of = data.get('as_of') or self.clock()
                notes_ran = bool(notes and isinstance(data.get('seal_notes'), list))
                self._last.update(as_of=as_of, programs=data['programs'], error=None)
                self._mark = data.get('changed_since')
                if '--changed-since' not in argv:
                    self._full_at = started
                if notes_ran:
                    self._last.update(seal_notes=data['seal_notes'], notes_as_of=self.clock())
            errors = sum(1 for row in data['programs'] if isinstance(row, dict) and row.get('error'))
            summary = (f'seal scan: {len(data["programs"])} programs, {errors} '
                       f'{"error" if errors == 1 else "errors"}, notes {"ran" if notes_ran else "unconfirmed" if notes else "not due"}, '
                       f'{self.clock() - started:.1f} s, as of {as_of}')
        except Exception as error:  # noqa: BLE001 — the last answer stays, and says it is old
            with self._mutex:
                self._last['error'] = str(error)[:300]
                as_of = self._last['as_of']
            summary = (f'seal scan failed after {self.clock() - started:.1f} s: '
                       f'{" ".join(str(error).split())[:300]}; old answer retained '
                       f'(as of {as_of if as_of is not None else "never"})')
        finally:
            with self._mutex:
                self._last['running'] = False
        answer = self.status()
        print(summary, flush=True)
        return answer

    def start(self):
        threading.Thread(target=self._loop, name='seal-scan', daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def _loop(self):
        if self._stop.wait(self.delay):
            return
        every = SCAN_EVERY if self.every is None else self.every
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(every)
