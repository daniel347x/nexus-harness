"""⚖️ The Desk's decisions in the Manager App: every ruling the Desk has written, read-only.

    GET /api/desk/history?since=1h|6h|24h|7d|all[&refresh=1], or ?id=DR-YYYYMMDD-NNN

server.Handler._desk_history_route → DeskHistory.history(since) → one `bash scripts/oc.sh desk history --json --since …`
child (oc_desk.cmd_history over oc_desk.read_rulings: the one reader and parser of the ruling files in nexus-data), run in
its own process group on a worker thread, never in a request thread (standing_agents.run_child). The rulings come back as
the CLI parsed them, every outcome and state, newest first; only each one's `sent.receipt` (the steer's whole printout)
is left out, its length kept as `sent.receiptChars`. Nothing is written anywhere: the view never changes a ruling. A
window's reading answers again for KEEP_SECONDS (the desktop and the phone together start one child); identical reads in
flight share it; refresh=1 reads again. A single id reads only its dated ruling file, never the other rulings.
The browser names no path or command: only a window or a ruling id.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time

from standing_agents import REPO, OC_SH, run_child, _Job  # the same child runner and in-flight record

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
#   slice_labels=opc-pane,opc-memory,
#   kind=ast,
#   comment=GET /api/desk/history's owner: a fixed `oc.sh desk history --json --since 1h|6h|24h|7d|0` child per window, or --id DR-YYYYMMDD-NNN for only that exact ruling file. Uses the existing worker-thread child runner and its 90 s deadline. Answers schemaVersion, since (one for an id), optional id, ok, readAt, count, parsed rulings with receipt lengths and unreadable beside servedAt/cacheHit; unusable output is a plain 502. Each selection is reused 15 s unless refreshed and shares in-flight reads; nothing is written.,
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

    def history(self, since='24h', *, id=None, refresh=False, gone=None, wait=0.25):
        """One window or one exact ruling → (HTTP code, payload), or None when the page went away while it waited."""
        if id is not None:
            id = str(id).strip().upper()
            if not re.fullmatch(r'DR-\d{8}-\d+', id):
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
                if reply is not None and reply[0] == 200:
                    self.kept[since] = (self.clock(), reply)
                if self.jobs.get(since) is job:
                    del self.jobs[since]
            job.reply = reply or (502, {'schemaVersion': SCHEMA, 'since': since, 'ok': False,
                                        'error': 'The Desk\'s history stopped before oc.sh answered'})
            job.done.set()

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
