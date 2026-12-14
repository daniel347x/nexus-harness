"""⚖️ The Desk's decisions in the Manager App: read every ruling and ask for its report.

    GET /api/desk/history?since=1h|6h|24h|7d|all[&refresh=1], or ?id=DR-YYYYMMDD-NNN
    POST /api/desk/explain with schemaVersion 1 and one ruling id

server.Handler._desk_history_route → DeskHistory.history(since) → one `bash scripts/oc.sh desk history --json --since …`
child (oc_desk.cmd_history over oc_desk.read_rulings: the one reader and parser of the ruling files in nexus-data), run in
its own process group on a worker thread, never in a request thread (standing_agents.run_child). The rulings come back as
the CLI parsed them, every outcome and state, newest first; only each one's `sent.receipt` (the steer's whole printout)
is left out, its length kept as `sent.receiptChars`. The sheet never changes a ruling's decision; its one action asks
the Desk for a report through `oc.sh desk explain ID --write-report --json`, which writes only the ruling's report field. A
window's reading answers again for KEEP_SECONDS (the desktop and the phone together start one child); identical reads in
flight share it; refresh=1 reads again. A single id reads only its dated ruling file, never the other rulings.
The action shares in-flight starts by id and adds no child deadline. Its completion fences older history jobs out of
the cache without cancelling their waiters. The browser names no path or command: only a window or a ruling id.
"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time

from standing_agents import REPO, OC_SH, run_child, _Job  # the same child runner and in-flight record
from memory import ids  # the one Desk/Memory id codec

SCHEMA = 1
KEEP_SECONDS = 15.0     # one window's reading answers again for this long
CHILD_SECONDS = 90.0    # a history child that has not answered by then is stopped
SINCE = {'1h': '1h', '6h': '6h', '24h': '24h', '7d': '7d', 'all': '0'}  # the page's window → the CLI's --since


class DeskHistoryError(Exception):
    """A refused request (its query), answered with its HTTP code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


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
#   comment=Owns fixed Desk history reads and the one explicit-id report action through the existing worker-thread runner. History keeps its 90 s deadline and 15 s reuse per window or exact id. Explain shares in-flight starts per id without an App deadline; every completion clears and generation-fences history caches while detached old jobs still answer their own waiters. Only oc.sh desk explain --write-report writes the report field; the decision stays unchanged.,
# ]
class DeskHistory:
    def __init__(self, *, runner=None, clock=time.time, start=None, oc_sh=OC_SH, cwd=REPO,
                 keep_seconds=KEEP_SECONDS, child_seconds=CHILD_SECONDS):
        self.runner = runner or run_child
        self.clock = clock
        self.start = start or (lambda work: threading.Thread(target=work, name='desk-history', daemon=True).start())
        self.oc_sh, self.cwd = Path(oc_sh), Path(cwd)
        self.keep_seconds, self.child_seconds = keep_seconds, child_seconds
        self.lock = threading.Lock()
        self.jobs = {}       # since → the _Job in flight for it
        self.kept = {}       # since → (kept_at, (code, payload)): its last usable reading
        self.explaining = {}  # id → the shared report-start _Job in flight
        self.generation = 0  # an explain completion fences every earlier history read

    def history(self, since='24h', *, id=None, refresh=False, gone=None, wait=0.25):
        """One window or one exact ruling → (HTTP code, payload), or None when the page went away while it waited."""
        if id is not None:
            id = str(id).strip().upper()
            if not ids.is_valid(id, expected_kind="DR"):
                raise DeskHistoryError(400, 'id must be DR-YYYYMMDD-NNN')
            since = 'id:' + id
        elif since not in SINCE:
            raise DeskHistoryError(400, 'since is 1h, 6h, 24h, 7d or all')
        with self.lock:
            kept = self.kept.get(since)
            if kept is not None and not refresh and self.clock() - kept[0] < self.keep_seconds:
                return kept[1][0], self._served(kept[1][1], True)
            job, new = self.jobs.get(since), False
            if job is None:
                job, new = _Job(), True
                job.generation = self.generation
                self.jobs[since] = job
        if new:  # outside the lock: the worker takes it again to publish
            self.start(lambda: self._run(since, job))
        while not job.done.wait(wait):
            if gone is not None and gone():
                return None
        code, payload = job.reply
        return code, self._served(payload, False)

    def _served(self, payload, hit):
        return {**payload, 'servedAt': int(self.clock() * 1000), 'cacheHit': hit}

    def _run(self, since, job):
        reply = None
        try:
            reply = self._read(since)
        except Exception as error:  # noqa: BLE001 — a failed read is answered, never kept
            reply = (502, {'schemaVersion': SCHEMA, 'since': since, 'ok': False,
                           'error': f'The Desk\'s history could not run oc.sh: {error}'})
        finally:
            with self.lock:
                if reply is not None and reply[0] == 200 and job.generation == self.generation:
                    self.kept[since] = (self.clock(), reply)
                if self.jobs.get(since) is job:
                    del self.jobs[since]
            job.reply = reply or (502, {'schemaVersion': SCHEMA, 'since': since, 'ok': False,
                                        'error': 'The Desk\'s history stopped before oc.sh answered'})
            job.done.set()

    # @beacon[
    #   id=opc-pane@DeskHistory.explain,
    #   slice_labels=opc-pane,opc-memory,
    #   kind=ast,
    #   comment=Runs only oc.sh desk explain ID --write-report --json through the existing child runner with timeout None. Same-id waiters share an in-flight start; exit 0 or 1 schema-1 replies pass through with exitCode and other failures are plain 502s. Every completion removes the job and fences all history cache keys; a gone page stops waiting without stopping the command.,
    # ]
    def explain(self, id, *, gone=None, wait=0.25):
        """Ask the Desk for one report; no completed action reply is cached."""
        id = str(id).strip().upper()
        if not ids.is_valid(id, expected_kind="DR"):
            raise DeskHistoryError(400, 'id must be DR-YYYYMMDD-NNN')
        with self.lock:
            job, new = self.explaining.get(id), False
            if job is None:
                job, new = _Job(), True
                self.explaining[id] = job

        def run():
            reply = None
            try:
                code, out, err = self.runner(['bash', str(self.oc_sh), 'desk', 'explain', id,
                                             '--write-report', '--json'], self.cwd, None)
                text = (out or '').strip()
                try:
                    data = json.loads(text) if text else None
                except ValueError:
                    data = None
                if (code in (0, 1) and isinstance(data, dict) and type(data.get('schemaVersion')) is int
                        and data['schemaVersion'] == SCHEMA and isinstance(data.get('results'), list)
                        and (data.get('reason') is None or isinstance(data.get('reason'), str))):
                    reply = (200, {**data, 'exitCode': code})
                else:
                    tail = ' '.join((err or '').split())[-300:]
                    what = 'no output' if not text else 'output that is not its JSON'
                    exit_word = 'no exit: stopped' if code is None else f'exit {code}'
                    reply = (502, {'schemaVersion': SCHEMA, 'ok': False,
                                   'error': f'oc.sh desk explain --write-report --json gave {what} ({exit_word})' + (f': {tail}' if tail else '')})
            except Exception as error:  # noqa: BLE001 — every waiter gets the failed start's answer
                reply = (502, {'schemaVersion': SCHEMA, 'ok': False,
                               'error': f'Generate report could not run oc.sh: {error}'})
            finally:
                with self.lock:
                    job.reply = reply
                    self.explaining.pop(id, None)
                    self.generation += 1
                    self.kept.clear()
                    self.jobs.clear()
                    job.done.set()

        if new:
            try:
                self.start(run)
            except Exception as error:  # noqa: BLE001 — a failed thread start must not strand its waiters
                with self.lock:
                    job.reply = (502, {'schemaVersion': SCHEMA, 'ok': False,
                                       'error': f'Generate report could not start: {error}'})
                    self.explaining.pop(id, None)
                    self.generation += 1
                    self.kept.clear()
                    self.jobs.clear()
                    job.done.set()
        while not job.done.wait(wait):
            if gone is not None and gone():
                return None
        return job.reply

    def _read(self, since):
        id = since[3:] if since.startswith('id:') else None
        selection = {'since': 'one', 'id': id} if id else {'since': since}
        argv = ['bash', str(self.oc_sh), 'desk', 'history', '--json']
        argv += ['--id', id] if id else ['--since', SINCE[since]]
        code, out, err = self.runner(argv, self.cwd, self.child_seconds)
        read_at = int(self.clock() * 1000)
        text = (out or '').strip()
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        if code == 0 and isinstance(data, dict) and isinstance(data.get('rulings'), list):
            unreadable = data.get('unreadable') if isinstance(data.get('unreadable'), list) else []
            rulings = [slim(r) for r in data['rulings'] if isinstance(r, dict)]
            if id:
                rulings = [r for r in rulings if r.get('id') == id]
            return 200, {'schemaVersion': SCHEMA, **selection, 'ok': True, 'readAt': read_at,
                         'count': len(rulings), 'rulings': rulings, 'unreadable': unreadable}
        tail = ' '.join((err or '').split())[-300:]
        what = 'no output' if not text else 'output that is not its history JSON'
        exit_word = 'no exit: stopped' if code is None else f'exit {code}'
        return 502, {'schemaVersion': SCHEMA, **selection, 'ok': False, 'readAt': read_at,
                     'error': f'oc.sh desk history --json gave {what} ({exit_word})' + (f': {tail}' if tail else '')}
