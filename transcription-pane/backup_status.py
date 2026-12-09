"""💾 The WSL backup's warning box: one bounded, cached reading of `oc.sh backup status --json` for the page.

    GET /api/backup/status    {schemaVersion, ok, readAt, backup {ok, state, problems, ...}, history {ok, captureState, ...}}

server.Handler._backup_status_route → BackupStatus.status() → two `bash scripts/oc.sh …` children at once
(`backup status --json`, and `history status` for History's 15-minute capture), each in its own process group on a
worker thread (standing_agents.run_child), never in a request thread, stopped after CHILD_SECONDS. A good reading
answers again for STATUS_SECONDS, so the desktop and the phone polling together start one pair; reads in flight are
shared; a failed read is answered (ok false) and never kept. The answer is a projection of the CLI's own status
(its three-state verdict, plain-sentence problems, notices and unaccounted count, a few ages computed live): nothing
is stored. When to show a box is the page's (static/backup-warning.js: five unbroken minutes of red; degraded and
unaccounted keep it quiet; a failed or late read never shows one by itself).
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path
import threading
import time

import standing_agents

REPO = Path(__file__).resolve().parents[1]
OC_SH = REPO / 'scripts' / 'oc.sh'
SCHEMA = 1
STATUS_SECONDS = 45.0   # a good reading answers again for this long (the pages poll once a minute)
CHILD_SECONDS = 60.0    # a status child that has not answered by then is stopped, and the read is a failed one
CAPTURE_WORDS = ('ok', 'failed', 'stale', 'never')


def _tail(text):
    return ' '.join((text or '').split())[-300:]


def _count(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


# @beacon[
#   id=opc-pane@BackupStatus,
#   slice_labels=opc-pane,opc-backup,
#   kind=ast,
#   comment=GET /api/backup/status's owner, for the 💾 backup warning box: `oc.sh backup status --json` (exit 0 ok or 1 red, with its JSON, is a reading) and `oc.sh history status` (capture_state) as two own-process-group children at once on a worker thread, stopped after 60 s. Answers the three-state verdict (ok | degraded | red), problems (the CLI's own sentences), notices capped at 12 and unaccountedCount beside last good run, alarm and verify, and History's capture state beside readAt/servedAt/cacheHit; lastSuccessAgeMinutes is recomputed live from last_success.finished_at against the clock and never read from the stored age; a good reading is reused 45 s, reads in flight share one pair, a failed read is answered ok false and never kept.,
# ]
class BackupStatus:
    def __init__(self, *, runner=None, clock=time.time, start=None, oc_sh=OC_SH, cwd=REPO,
                 status_seconds=STATUS_SECONDS, child_seconds=CHILD_SECONDS):
        self.runner = runner or standing_agents.run_child
        self.clock = clock
        self.start = start or (lambda work: threading.Thread(target=work, name='backup-status', daemon=True).start())
        self.oc_sh, self.cwd = Path(oc_sh), Path(cwd)
        self.status_seconds, self.child_seconds = status_seconds, child_seconds
        self.lock = threading.Lock()
        self.job = None     # the read in flight
        self.kept = None    # (kept_at, payload): the last good reading, while it still answers

    def status(self, *, gone=None, wait=0.25):
        """(HTTP code, payload), or None when the page went away while it waited."""
        with self.lock:
            now = self.clock()
            if self.kept is not None and now - self.kept[0] < self.status_seconds:
                return 200, self._served(self.kept[1], True)
            job, new = self.job, False
            if job is None:
                job, new = standing_agents._Job(), True
                self.job = job
        if new:
            self.start(lambda: self._run(job))
        while not job.done.wait(wait):
            if gone is not None and gone():
                return None
        return 200, self._served(job.reply, False)

    def _served(self, payload, hit):
        return {**payload, 'servedAt': int(self.clock() * 1000), 'cacheHit': hit}

    def _run(self, job):
        payload = None
        try:
            payload = self._read()
        except Exception as error:  # noqa: BLE001 - a failed read is answered, never kept
            payload = {'schemaVersion': SCHEMA, 'ok': False, 'readAt': int(self.clock() * 1000),
                       'error': f'the backup status could not be read: {error}'[:300]}
        finally:
            with self.lock:
                if payload is not None and payload.get('ok') is True:
                    self.kept = (self.clock(), payload)
                if self.job is job:
                    self.job = None
            job.reply = payload or {'schemaVersion': SCHEMA, 'ok': False, 'error': 'stopped before oc.sh answered'}
            job.done.set()

    def _read(self):
        found = {}
        threads = [threading.Thread(target=lambda key=key, fn=fn: found.__setitem__(key, fn()), daemon=True,
                                    name=f'backup-status-{key}') for key, fn in (('backup', self._backup),
                                                                                  ('history', self._history))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        backup = found.get('backup') or {'ok': False, 'error': 'no answer'}
        return {'schemaVersion': SCHEMA, 'ok': backup.get('ok') is True, 'readAt': int(self.clock() * 1000),
                'backup': backup, 'history': found.get('history') or {'ok': False, 'error': 'no answer'}}

    def _child(self, args):
        try:
            code, out, err = self.runner(['bash', str(self.oc_sh), *args], self.cwd, self.child_seconds)
        except Exception as error:  # noqa: BLE001 - a child that could not start is a failed read, answered
            return None, None, '', f'{type(error).__name__}: {error}'
        text = (out or '').strip()
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        return code, data, text, err

    def _age_minutes(self, value):
        """Live minutes from an immutable UTC timestamp; None when it is missing or cannot be parsed."""
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            stamp = datetime.datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=datetime.timezone.utc)
        return (datetime.datetime.fromtimestamp(self.clock(), datetime.timezone.utc) - stamp).total_seconds() / 60.0

    def _backup(self):
        code, data, text, err = self._child(['backup', 'status', '--json'])
        if code in (0, 1) and isinstance(data, dict) and data.get('state') in ('ok', 'degraded', 'red'):
            verify = data.get('verify') or {}
            good = verify.get('last_ok') or {}
            last = data.get('last_success') or {}
            return {'ok': True, 'state': data['state'],
                    'problems': [str(p)[:400] for p in (data.get('problems') or [])][:12],
                    'notices': list(data.get('notices') or [])[:12],
                    'unaccountedCount': _count(data.get('unaccounted_count')),
                    'lastSuccessAt': last.get('finished_at'),
                    'lastSuccessAgeMinutes': self._age_minutes(last.get('finished_at')),
                    'alarm': bool(data.get('alarm')),
                    'verifyOkAt': good.get('finished_at'), 'checkedAt': data.get('checked_at')}
        what = 'no output' if not text else 'output that is not its status JSON'
        return {'ok': False, 'exit': code, 'error': f'oc.sh backup status --json gave {what} '
                f"({'no exit: stopped' if code is None else f'exit {code}'})" + (f': {_tail(err)}' if _tail(err) else '')}

    def _history(self):
        code, data, text, err = self._child(['history', 'status'])
        if code == 0 and isinstance(data, dict) and data.get('capture_state') in CAPTURE_WORDS:
            return {'ok': True, 'captureState': data['capture_state'],
                    'captureAgeMinutes': data.get('capture_age_minutes')}
        what = 'no output' if not text else 'output without capture_state'
        return {'ok': False, 'exit': code, 'error': f'oc.sh history status gave {what} '
                f"({'no exit: stopped' if code is None else f'exit {code}'})"}
