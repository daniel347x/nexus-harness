"""💥 Boom in the Manager App: the off-request owner behind POST /api/boom.

    server.Handler._boom_route  →  BoomBridge.answer(body, gone=…)  →  one `bash scripts/oc.sh view --json …` child

The existing list and program snapshot bodies remain unchanged. Additive modes read every stored question
(`questions`, --asked --limit 0 --json), one whole stored answer (`answer`, --answer RUN with its program),
or start a program's `rebuild` / `ask` with an operationId. `operation` observes that request without resending:
the first child returns without --wait; later children re-observe update.runId with --wait-on, never the selector.
An ask pipes its question to --hint-file -. Company-facing builds use the CLI's own identity rule and --no-chinese.
The bridge maps each body to fixed argv through this checkout's own scripts/oc.sh, never a browser path,
flag, provider or model, and runs it on a worker thread as a child in its own process group: every CLI and Workflowy
read stays in that child, never in a request thread. The child's one JSON object comes back unchanged, with servedAt
(the pane's clock, ms) and cacheHit beside it; status ok or partial (exit 0 or 2) is data, anything unusable is a plain
error envelope (502), never an empty list.

Reuse: a program's usable payload is held in memory for REUSE_SECONDS by its canonical handle, so switching back and
forth answers the very same snapshot (its asOf and summary.at) without a new child; refresh: true skips that reuse and
collects again (the CLI's own context-keyed summary cache still decides whether a model runs). The list is never
reused: it is model-free, so every list request collects. Identical requests in flight share one child; different
programs never wait on each other. No poller, no store, no deadline: a child runs to its end, the pane's quiet restart
waits for each child (PaneActivity), and it publishes only its own result. Detached boom owners remain the CLI's.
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
BODY_LIMIT = 8 * 1024 * 1024  # the existing pane wire convention; a dictated question is text, not a short selector
ACTIVITY = '/api/boom'       # PaneActivity's key while a child runs: start.sh restart waits for it
SPAN = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,3})?[mhd]?')
PROGRAM = re.compile(r'\[ap:([A-Za-z0-9]{6})\]')
RUN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}')  # oc_view_cache.RECORD_ID
OPERATION = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')


class BoomError(Exception):
    """A refused Boom request (the body), answered with its HTTP code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def plan(body):
    """Map one typed Boom request to the existing CLI, never a browser-supplied command or model."""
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
    if mode in ('questions', 'answer', 'ask', 'rebuild', 'operation'):
        allowed = {'schemaVersion', 'mode', 'handle'}
        allowed |= {'run'} if mode == 'answer' else {'question', 'operationId'} if mode == 'ask' else {'operationId'} if mode in ('rebuild', 'operation') else set()
        if set(body) - allowed:
            raise BoomError(400, 'unexpected fields for a Boom ' + mode + ' request')
        match = PROGRAM.fullmatch(str(body.get('handle', '')).strip())
        if not match:
            raise BoomError(400, 'a Boom program handle is [ap:CORE]')
        handle = f'[ap:{match[1].upper()}]'
        if mode == 'questions':
            return (mode, handle), ['view', handle, '--asked', '--limit', '0', '--json'], mode, False
        if mode == 'answer':
            run = body.get('run')
            if not isinstance(run, str) or not RUN.fullmatch(run):
                raise BoomError(400, 'give the stored answer’s run id')
            return (mode, handle, run), ['view', handle, '--answer', run, '--json'], mode, False
        operation = body.get('operationId')
        if not isinstance(operation, str) or not OPERATION.fullmatch(operation):
            raise BoomError(400, 'give this request’s operation id')
        if mode == 'operation':
            return (mode, handle, operation), [], mode, False
        args = ['view', '--json', '-v', handle]
        if mode == 'ask':
            if not isinstance(body.get('question'), str) or not body['question'].strip():
                raise BoomError(400, 'a question needs some words')
            args += ['--hint-file', '-']
        else:
            args += ['--refresh']
        return (mode, handle, operation), args, mode, True
    raise BoomError(400, 'unknown Boom mode')


def run_child(argv, cwd, input_text=None):
    """One oc.sh child in its own process group → (returncode, stdout, stderr), both pipes drained and the child reaped.
    No deadline: it runs to its end. An exception while it runs (never a normal return) kills its group and reaps it."""
    child = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                             start_new_session=True)
    try:
        out, err = child.communicate(input_text) if input_text is not None else child.communicate()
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
        self.request = None
        self.run_id = None


# @beacon[
#   id=opc-pane@BoomBridge,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=POST /api/boom's owner: fixed CLI routes for list and program snapshots, all stored questions and exact stored answers, plus asynchronous standing-account rebuilds and tool questions. Questions go on stdin, never argv. Stable operation ids join the same request and polling never resends it. Children run off the request thread in their own process group and hold PaneActivity. Ordinary program reuse and last-good behavior stay separate from question answers and deliberate rebuilds.,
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
        self.operations = {}  # operation id → its own request and child result; CLI run receipts own the durable work

    def argv(self, args):
        return ['bash', str(self.oc_sh), *args]

    def answer(self, body, gone=None, wait=0.5):
        """One request → (HTTP code, payload), or None when the page went away while it waited (its child goes on)."""
        key, args, mode, refresh = plan(body)
        if mode in ('ask', 'rebuild', 'operation'):
            return self._operation(body, key, args, mode)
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

    def _operation(self, body, key, args, mode):
        """Start once and observe by id: no long HTTP request and no second question on a lost response."""
        operation_id, handle = body['operationId'], key[1]
        new, observe = False, False
        result = None
        with self.lock:
            job = self.operations.get(operation_id)
            if mode == 'operation':
                if job is None or job.request['handle'] != handle:
                    raise BoomError(404, 'This request is no longer in the pane server; fetch the latest account or question list.')
            elif job is not None:
                if job.request != {**body, 'handle': handle}:
                    raise BoomError(400, 'this operation id already belongs to another request')
            else:
                job, new = _Job(), True
                job.request = {**body, 'handle': handle}
                self.operations[operation_id] = job
                self.jobs[key] = job
            if job.done.is_set():
                code, data = job.reply
                entry = next((row for row in data.get('entries', []) if row.get('handle') == handle), {})
                summary = (entry.get('detail') or {}).get('summary') or {}
                update = summary.get('update') or {}
                failed = update.get('state') == 'failed' or (summary.get('status') == 'unavailable' and summary.get('error'))
                if failed:
                    result = {'code': 502, 'data': self._failure(job.request['mode'], str(update.get('error') or summary.get('error') or 'The boom failed.'))}
                elif code != 200:
                    result = {'code': code, 'data': data}
                elif update.get('runId') and update.get('state') not in ('ready', 'failed'):
                    job.run_id = update['runId']
                    if mode == 'operation':
                        # Re-observe this exact receipt, never repeat the question selector or the deliberate refresh.
                        job.done.clear()
                        job.reply = None
                        key = (job.request['mode'], handle, operation_id)
                        self.jobs[key] = job
                        observe = True
                else:
                    result = {'code': code, 'data': data}
        if new:
            self.start(lambda: self._run(key, self.argv(args), mode, job, body.get('question')))
        elif observe:
            self.start(lambda: self._run(key, self.argv(['view', '--json', '--wait-on', job.run_id, '--wait', '0']), 'observe', job))
        payload = {'schemaVersion': SCHEMA, 'status': 'ok', 'mode': mode, 'handle': handle,
                   'operationId': operation_id, 'state': 'done' if result else 'running'}
        if job.run_id:
            payload['runId'] = job.run_id
        if mode == 'operation' and result:
            payload['result'] = result
        return (200 if mode == 'operation' else 202), self._served(payload, False)

    def _served(self, payload, hit):
        return {**payload, 'servedAt': int(self.clock() * 1000), 'cacheHit': hit}

    def _run(self, key, argv, mode, job, input_text=None):
        reply = None
        try:
            if self.activity is not None:
                self.activity.begin(ACTIVITY)
            try:
                if mode in ('program', 'ask', 'rebuild'):
                    # Reuse the CLI's company-facing identity rule, not a title match or a second program list.
                    from oc_view_research import company_facing
                    if company_facing(None, key[1]):
                        argv = [*argv, '--no-chinese']
                code, out, err = self.runner(argv, self.cwd, input_text) if input_text is not None else self.runner(argv, self.cwd)
            finally:
                if self.activity is not None:
                    self.activity.end(ACTIVITY)
            reply = self._judge('program' if mode in ('ask', 'rebuild', 'observe') else mode, code, out, err)
        except Exception as error:  # noqa: BLE001 — a failed child is answered, never kept
            reply = (502, self._failure(mode, f'Boom could not run oc.sh view: {error}'))
        finally:
            with self.lock:
                if reply and reply[0] == 200 and mode == 'program':
                    self.kept[key] = (self.clock(), reply[1])
                if mode in ('ask', 'rebuild', 'observe'):
                    self.kept.pop(('program', key[1]), None)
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
        if mode == 'questions' and code == 0 and isinstance(data, list):
            return 200, {'schemaVersion': SCHEMA, 'mode': mode, 'status': 'ok', 'questions': data}
        if mode == 'answer' and code == 0 and isinstance(data, dict) and isinstance(data.get('answer'), str):
            return 200, {'schemaVersion': SCHEMA, 'mode': mode, 'status': 'ok', 'record': data}
        if (not isinstance(data, dict) or data.get('schemaVersion') != SCHEMA or data.get('mode') != mode
                or data.get('status') not in ('ok', 'partial', 'error') or not isinstance(data.get('entries'), list)):
            tail = ' '.join((err or '').split())[-300:]
            what = 'no output' if not text else 'output that is not Boom JSON (schemaVersion 1, mode ' + mode + ')'
            return 502, self._failure(mode, f'oc.sh view --json gave {what} (exit {code})' + (f': {tail}' if tail else ''))
        return (502 if data['status'] == 'error' else 200), data

    @staticmethod
    def _failure(mode, message):
        return {'schemaVersion': SCHEMA, 'mode': mode, 'status': 'error', 'error': message}
