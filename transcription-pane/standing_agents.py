"""🎛️ 📥 Standing agents in the Manager App: the allocator agent's and the inbox agent's status, and the inbox's history.

    GET /api/standing-agents[?refresh=1]                      both agents: each one's own `status --json` object
    GET /api/standing-agents/inbox-log?since=24h|7d|all[&refresh=1]   the inbox's history: `inbox_agent log --json`

server.Handler._standing_agents_route → StandingAgents.status() / .inbox_log(since) → one `bash scripts/oc.sh …` child
per reading (`allocator_agent status --json`, `inbox_agent status --json`, `inbox_agent log --json --since …`), each in
its own process group on a worker thread, never in a request thread. The answers are those objects unchanged, the very
readings `oc.sh managers` and the CLI print (oc_allocator_agent.status, oc_inbox_agent.status and read_log), beside when
they were read: nothing here is a second store of program or conversation truth. A reading answers again for
STATUS_SECONDS (a log window for LOG_SECONDS), so the desktop and the phone polling together start one child; identical
reads in flight share it; refresh=1 reads again. A child silent for CHILD_SECONDS is stopped with its group and answered
as unavailable. The browser names no flag, path or command: only `since`, one of three fixed windows.
"""
from __future__ import annotations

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
AGENTS = (('allocator', 'allocator_agent'), ('inbox', 'inbox_agent'))
WORDS = ('covering', 'starting', 'overdue', 'stopped')
STATUS_EXITS = (0, 3, 4, 5)  # covering · starting · overdue · stopped: every one of them is a reading
SINCE = {'24h': '24h', '7d': '7d', 'all': '0'}  # the page's window → the CLI's --since (0 = everything)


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
#   slice_labels=opc-pane,opc-allocator-agent,
#   kind=ast,
#   comment=GET /api/standing-agents and /api/standing-agents/inbox-log's owner: both agents' `oc.sh allocator_agent status --json` and `oc.sh inbox_agent status --json` (two children at once; exit 0·3·4·5 with its JSON is a reading, anything else that agent's plain error) and the inbox's `oc.sh inbox_agent log --json --since 24h|7d|0`, each an own-process-group child on a worker thread, stopped after 60 s. Answers the CLI's objects unchanged beside readAt/servedAt/cacheHit; a status reading is reused 15 s and a usable log window 10 s (refresh skips it), identical reads in flight share one child, and nothing is stored.,
# ]
class StandingAgents:
    def __init__(self, *, runner=None, clock=time.time, start=None, oc_sh=OC_SH, cwd=REPO,
                 status_seconds=STATUS_SECONDS, log_seconds=LOG_SECONDS, child_seconds=CHILD_SECONDS):
        self.runner = runner or run_child
        self.clock = clock
        self.start = start or (lambda work: threading.Thread(target=work, name='standing-agents', daemon=True).start())
        self.oc_sh, self.cwd = Path(oc_sh), Path(cwd)
        self.status_seconds, self.log_seconds, self.child_seconds = status_seconds, log_seconds, child_seconds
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
        """Both status children at once (about two seconds each); each agent's answer stands on its own."""
        agents = {}

        def one(name, script):
            agents[name] = self._reading(name, [script, 'status', '--json'])

        threads = [threading.Thread(target=one, args=pair, name='standing-agents-' + pair[0], daemon=True) for pair in AGENTS]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return 200, {'schemaVersion': SCHEMA, 'agents': {name: agents[name] for name, _ in AGENTS}}

    def _reading(self, name, args):
        code, out, err = self.runner(self.argv(args), self.cwd, self.child_seconds)
        read_at = int(self.clock() * 1000)
        text = (out or '').strip()
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        if code in STATUS_EXITS and isinstance(data, dict) and data.get('status') in WORDS:
            return {'ok': True, 'readAt': read_at, 'exit': code, 'status': data}
        tail = ' '.join((err or '').split())[-300:]
        what = 'no output' if not text else 'output that is not its status JSON'
        exit_word = 'no exit: stopped' if code is None else f'exit {code}'
        return {'ok': False, 'readAt': read_at, 'exit': code,
                'error': f'oc.sh {args[0]} status --json gave {what} ({exit_word})' + (f': {tail}' if tail else '')}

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
