"""💥 Boom in the Manager App: the off-request owner behind POST /api/boom (`oc.sh view --json`, U56-Boom-v1).

    server.Handler._boom_route  →  BoomBridge.answer(body, gone=…)  →  one `bash scripts/oc.sh view --json …` child

The browser names nothing but the frozen body: {schemaVersion 1, mode list, since?, all?, refresh?} or
{schemaVersion 1, mode program, handle, refresh?}. The bridge maps it to one fixed argv through this checkout's own
scripts/oc.sh (list: `view --json [--since SPAN] [--all]`; program: `view --json -v HANDLE`), never a browser path,
flag, provider or model, and runs it on a worker thread as a child in its own process group: every CLI and Workflowy
read stays in that child, never in a request thread. The child's one JSON object comes back unchanged, with servedAt
(the pane's clock, ms) and cacheHit beside it; status ok or partial (exit 0 or 2) is data, anything unusable is a plain
error envelope (502), never an empty list.

Reuse: a program's usable payload is held in memory for REUSE_SECONDS by its canonical handle, so switching back and
forth answers the very same snapshot (its asOf and summary.at) without a new child; refresh: true skips that reuse and
collects again (the CLI's own context-keyed summary cache still decides whether a model runs). The list is never
reused: it is model-free, so every list request collects. Identical requests in flight share one child; different
programs never wait on each other. No poller, no store, no deadline: a child runs to its end, the pane's quiet restart
waits for it (PaneActivity), and it publishes only its own result.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time

REPO = Path(__file__).resolve().parents[1]
OC_SH = REPO / 'scripts' / 'oc.sh'
SCHEMA = 1
WINDOW = '48h'               # the CLI's own default list window: no --since is passed for it
REUSE_SECONDS = 600.0        # a program's usable payload answers again for this long (U56-Boom-v1)
BODY_LIMIT = 4096
ACTIVITY = '/api/boom'       # PaneActivity's key while a child runs: start.sh restart waits for it
SPAN = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,3})?[mhd]?')
PROGRAM = re.compile(r'\[ap:([A-Za-z0-9]{6})\]')


class BoomError(Exception):
    """A refused Boom request (the body), answered with its HTTP code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def plan(body):
    """The browser's body → (key, argv after oc.sh, mode, refresh); anything else is a 400."""
    if not isinstance(body, dict) or type(body.get('schemaVersion')) is not int or body['schemaVersion'] != SCHEMA:
        raise BoomError(400, 'Boom takes schemaVersion 1')
    mode, refresh = body.get('mode'), body.get('refresh', False)
    if type(refresh) is not bool:
        raise BoomError(400, 'refresh is true or false')
    if mode == 'list':
        if set(body) - {'schemaVersion', 'mode', 'since', 'all', 'refresh'}:
            raise BoomError(400, 'a Boom list takes only since, all and refresh')
        since, show_all = body.get('since', WINDOW), body.get('all', False)
        if not isinstance(since, str) or not SPAN.fullmatch(since.strip().lower()) or type(show_all) is not bool:
            raise BoomError(400, 'since is a span such as 48h, 6h or 7d; all is true or false')
        since = since.strip().lower()
        argv = ['view', '--json'] + (['--since', since] if since != WINDOW else []) + (['--all'] if show_all else [])
        return ('list', since, show_all), argv, mode, refresh
    if mode == 'program':
        if set(body) - {'schemaVersion', 'mode', 'handle', 'refresh'} or not isinstance(body.get('handle'), str):
            raise BoomError(400, 'a Boom program takes one handle such as [ap:ABC123], and refresh')
        match = PROGRAM.fullmatch(body['handle'].strip())
        if not match:
            raise BoomError(400, 'a Boom program handle is [ap:CORE]')
        handle = f'[ap:{match[1].upper()}]'
        return ('program', handle), ['view', '--json', '-v', handle], mode, refresh
    raise BoomError(400, 'mode is list or program')


def run_child(argv, cwd):
    """One oc.sh child in its own process group → (returncode, stdout, stderr), both pipes drained and the child reaped.
    No deadline: it runs to its end. An exception while it runs (never a normal return) kills its group and reaps it."""
    child = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                             start_new_session=True)
    try:
        out, err = child.communicate()
        return child.returncode, out, err
    finally:
        if child.returncode is None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
            child.wait()


class _Job:
    def __init__(self):
        self.done = threading.Event()
        self.reply = None    # (HTTP code, payload) once the child has answered


# @beacon[
#   id=opc-pane@BoomBridge,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=POST /api/boom's owner: the frozen U56-Boom-v1 body mapped to one fixed oc.sh view --json argv run as an own-process-group child on a worker thread (no Workflowy or CLI work in the request thread), counted in PaneActivity while it runs. Usable program payloads (ok/partial) are reused for 600 s by canonical handle; refresh skips the reuse; identical requests in flight share one child and unrelated ones never wait; the list is never reused. Answers the envelope unchanged plus servedAt/cacheHit, or a plain 502 error envelope; a gone page stops waiting while its child finishes.,
# ]
class BoomBridge:
    def __init__(self, *, runner=None, clock=time.time, activity=None, start=None, oc_sh=OC_SH, cwd=REPO,
                 reuse=REUSE_SECONDS):
        self.runner = runner or run_child
        self.clock, self.activity, self.reuse = clock, activity, reuse
        self.start = start or (lambda work: threading.Thread(target=work, name='boom-child', daemon=True).start())
        self.oc_sh, self.cwd = Path(oc_sh), Path(cwd)
        self.lock = threading.Lock()
        self.jobs = {}       # key → the _Job in flight for it
        self.kept = {}       # program key → (kept_at, payload): its last usable payload, for REUSE_SECONDS

    def argv(self, args):
        return ['bash', str(self.oc_sh), *args]

    def answer(self, body, gone=None, wait=0.5):
        """One request → (HTTP code, payload), or None when the page went away while it waited (its child goes on)."""
        key, args, mode, refresh = plan(body)
        with self.lock:
            now = self.clock()
            for old in [k for k, (at, _) in self.kept.items() if now - at >= self.reuse]:
                del self.kept[old]
            kept = None if refresh or mode != 'program' else self.kept.get(key)
            if kept:
                return 200, self._served(kept[1], True)
            job, new = self.jobs.get(key), False
            if job is None:
                job, new = _Job(), True
                self.jobs[key] = job
        if new:  # outside the lock: the worker takes it again to publish
            self.start(lambda: self._run(key, self.argv(args), mode, job))
        while not job.done.wait(wait):
            if gone is not None and gone():
                return None
        code, payload = job.reply
        return code, self._served(payload, False)

    def _served(self, payload, hit):
        return {**payload, 'servedAt': int(self.clock() * 1000), 'cacheHit': hit}

    def _run(self, key, argv, mode, job):
        reply = None
        try:
            if self.activity is not None:
                self.activity.begin(ACTIVITY)
            try:
                code, out, err = self.runner(argv, self.cwd)
            finally:
                if self.activity is not None:
                    self.activity.end(ACTIVITY)
            reply = self._judge(mode, code, out, err)
        except Exception as error:  # noqa: BLE001 — a failed child is answered, never kept
            reply = (502, self._failure(mode, f'Boom could not run oc.sh view: {error}'))
        finally:
            with self.lock:
                if reply and reply[0] == 200 and mode == 'program':
                    self.kept[key] = (self.clock(), reply[1])
                if self.jobs.get(key) is job:
                    del self.jobs[key]
            job.reply = reply or (502, self._failure(mode, 'Boom stopped before oc.sh view answered'))
            job.done.set()

    def _judge(self, mode, code, out, err):
        """The child's stdout as the one Boom JSON object: ok/partial is 200 data, its own status error or anything
        else unusable a 502 (with the CLI's stderr tail when it gave no Boom JSON)."""
        text = (out or '').strip()
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        if (not isinstance(data, dict) or data.get('schemaVersion') != SCHEMA or data.get('mode') != mode
                or data.get('status') not in ('ok', 'partial', 'error') or not isinstance(data.get('entries'), list)):
            tail = ' '.join((err or '').split())[-300:]
            what = 'no output' if not text else 'output that is not Boom JSON (schemaVersion 1, mode ' + mode + ')'
            return 502, self._failure(mode, f'oc.sh view --json gave {what} (exit {code})' + (f': {tail}' if tail else ''))
        return (502 if data['status'] == 'error' else 200), data

    @staticmethod
    def _failure(mode, message):
        return {'schemaVersion': SCHEMA, 'mode': mode, 'status': 'error', 'error': message}
