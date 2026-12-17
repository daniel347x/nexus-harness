"""💥 Boom in the Manager App: POST /api/boom, served by the one core.

    server.Handler._boom_route  →  BoomBridge.answer(body)  →  Room reads + Boom's own acts, or one `oc.sh view --json` list read

Every read is a Room read at the request (`Room.boom`, `Room.boom_run`, `Room.boom_answer`, `Room.program`,
`Room.resolve_boom_program`): the standing account and its verified body/cut, the permanent question history through its
one owner (`oc_view_cache.Cache.questions`), one answer by its stored key (SHA-256 verified off the store), and one run
by run id or operation id. `program`, `questions`, `answer`, `operation` and `cast` spawn no child. The App's Boom press
(`ask`, `rebuild`) hands the request to Unit 8's `Boom.enqueue_run` in the request and answers the queued run's id;
`oc-boom.service` drives it — an absent `enqueue_run` refuses by name, never a substitute owner. `list` runs one
`oc.sh view --json` read child synchronously, because that CLI owns the list view.

Every open of a non-standing answer records the use through `Boom.touch` itself, once per open, and a failed touch is
reported by name, never swallowed. There is no worker thread, no detached Boom owner, no pre-claim fault cache, no
deadline, no poll loop: each call ends by its own answer, its typed refusal or its transport error. A missing store, an
absent Boom table or a corrupt blob is a typed HTTP answer, never an empty list.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import time
from contextlib import contextmanager

import agent_catalog  # the one config/agents.toml reader for registered agent identity and status
import oc_view_cache  # Boom's permanent question files (questions/<record>.json), loaded by its one verifier
from engine.prog.boom import Boom, BoomAnswerError
from engine.room import Room
from engine.store import StaleBuildError, Store, StoreError

REPO = Path(__file__).resolve().parents[1]
OC_SH = REPO / 'scripts' / 'oc.sh'
SCHEMA = 1
WINDOW = '48h'               # the CLI's own default list window: no --since is passed for it
BODY_LIMIT = 8 * 1024 * 1024  # the existing pane wire convention; a dictated question is text, not a short selector
SPAN = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,3})?[mhd]?')
PROGRAM = re.compile(r'\[ap:([A-Za-z0-9]{6})\]')
RUN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}')  # oc_view_cache.RECORD_ID
OPERATION = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')


class BoomError(Exception):
    """A refused Boom request (the body), answered with its HTTP code and the typed code when it has one."""

    def __init__(self, code, message, detail_code=None):
        super().__init__(message)
        self.code = code
        self.detail_code = detail_code


class BoomMigrationPending(BoomError):
    """Boom state is not migrated yet (or the Engine Room store is unreadable): HTTP 503, retry shortly."""

    def __init__(self, message='Boom SQLite migration is pending; retry shortly.',
                 detail_code='boom_migration_pending'):
        super().__init__(503, message, detail_code)


# The closed W5-B.2 answer-read vocabulary and its HTTP status; a typed code is preserved, never parsed from prose.
ANSWER_STATUS = {
    'boom_answer_not_found': 404,
    'ambiguous_boom_answer_key': 409,
    'blob_missing': 502,
    'blob_corrupt': 502,
    'question_sha_mismatch': 502,
    'store_unavailable': 503,
}


def _agent_spec(agent):
    """(provider/model, level) for a host-only native quick alias or a catalog-registered agent; never requires a .md file
    for native."""
    import oc_backend
    native = oc_backend.native_quick_worker(agent)
    if native:
        return f"{native['backend']}/{native['model']}", native.get('effort')
    spec = agent_catalog.get_agent(agent)
    if spec is None:
        return None, None
    return spec.model, spec.effort


# @beacon[
#   id=boom-bridge@_cast_problem,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Displays the declared quick-agent catalog status and Dan's model ruling, without deciding program admission or filtering a press; the run owner's core start owns policy.,
# ]
def _cast_problem(agent):
    """Display the catalog's own reason; actual start admission belongs to the run owner."""
    from gpt62_launch_guard import gpt61_twin
    from oc_view_research import _registered_quick
    if not _registered_quick(agent):
        return f'{agent} is not a registered quick agent.'
    try:
        model, _ = _agent_spec(agent)
    except SystemExit as error:
        return f'{agent} cannot be started: {error}'
    twin = gpt61_twin(model)
    if twin is not None:
        return (f"{agent} runs GPT-6.2 ({model}): Dan's ruling [ap:TP7NN2] is “We're not going to be using GPT-6.2 "
                f'under any circumstances, for any role, period.” Use its permitted twin {twin}.')
    permitted, reason = agent_catalog.is_permitted_status(agent)
    if not permitted:
        spec = agent_catalog.get_agent(agent)
        state = 'retired' if spec is not None and spec.status == 'retired' else 'not for use'
        return f'{agent} is {state}: {spec.status_reason if spec is not None else reason}'
    return None


def _cast_pair(field, agent):
    """The ask's one argv pair for a chosen role: the receipt's own field names, the CLI's own flags."""
    return ['--answer-agent' if field == 'answerAgent' else '--research-agent', agent]


def _ask_agent(body, field):
    """Pass an explicit cast choice unchanged; the run owner alone applies admission and ladder policy."""
    if field not in body:
        return None
    value = body[field]
    if not isinstance(value, str) or not value.strip():
        raise BoomError(400, f'{field} is a registered quick agent name, or leave it out for the boom default')
    agent = value.strip()
    return _cast_pair(field, agent)


def plan(body):
    """Map one typed Boom request to its key: fixed argv for the list read only, agent names chosen from the CLI's own
    registry against Dan's standing model rulings — never a browser-supplied command or model."""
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
        return ('program', handle), [], mode, refresh
    if mode in ('questions', 'answer', 'ask', 'rebuild', 'operation', 'cast'):
        allowed = {'schemaVersion', 'mode', 'handle'}
        allowed |= {'run'} if mode == 'answer' else \
            {'question', 'operationId', 'answerAgent', 'researchAgent'} if mode == 'ask' else \
            {'operationId'} if mode in ('rebuild', 'operation') else set()
        if set(body) - allowed:
            raise BoomError(400, 'unexpected fields for a Boom ' + mode + ' request')
        match = PROGRAM.fullmatch(str(body.get('handle', '')).strip())
        if not match:
            raise BoomError(400, 'a Boom program handle is [ap:CORE]')
        handle = f'[ap:{match[1].upper()}]'
        if mode == 'cast':
            return ('cast', handle), [], mode, False
        if mode == 'questions':
            return (mode, handle), [], mode, False
        if mode == 'answer':
            run = body.get('run')
            if not isinstance(run, str) or not RUN.fullmatch(run):
                raise BoomError(400, 'give the stored answer’s run id')
            return (mode, handle, run), [], mode, False
        operation = body.get('operationId')
        if not isinstance(operation, str) or not OPERATION.fullmatch(operation):
            raise BoomError(400, 'give this request’s operation id')
        if mode == 'operation':
            return (mode, handle, operation), [], mode, False
        args = []
        if mode == 'ask':
            if not isinstance(body.get('question'), str) or not body['question'].strip():
                raise BoomError(400, 'a question needs some words')
            args = (_ask_agent(body, 'answerAgent') or []) + (_ask_agent(body, 'researchAgent') or [])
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


# @beacon[
#   id=opc-pane@BoomBridge,
#   slice_labels=opc-pane,opc-boom,
#   kind=ast,
#   comment=POST /api/boom's owner: every read is a Room read at the request (standing account and verified body, permanent questions through oc_view_cache, one SHA-verified answer, one run by run id or operation id, the display-only cast), with Boom.touch recorded on each non-standing answer open and a failed touch named. ask/rebuild hand the request to Unit 8's Boom.enqueue_run in the request and answer the queued run's id, refusing by name when that producer is absent; list runs one synchronous oc.sh view --json read child. No worker thread, detached owner, pre-claim cache, poll loop or deadline.,
# ]
class BoomBridge:
    def __init__(self, *, runner=None, clock=time.time, oc_sh=OC_SH, cwd=REPO, room=None, store=None):
        self.runner = runner or run_child
        self.clock = clock
        self.oc_sh, self.cwd = Path(oc_sh), Path(cwd)
        self._room_source = room   # tests inject a Room (or a factory); the App passes nothing and opens one per read
        self._store_source = store  # tests inject a Store (or a factory); the App passes nothing and opens one per act

    def argv(self, args):
        return ['bash', str(self.oc_sh), *args]

    @contextmanager
    def _room(self):
        """One read-only Room for this read, never shared, never kept."""
        if self._room_source is not None:
            yield self._room_source() if callable(self._room_source) else self._room_source
            return
        with Store.reader() as store:
            yield Room.over(store, clock=self.clock)

    @contextmanager
    def _store(self):
        """One writer Store for this act, never shared, never kept."""
        if self._store_source is not None:
            yield self._store_source() if callable(self._store_source) else self._store_source
            return
        with Store.open() as store:
            yield store

    def answer(self, body):
        """One request → (HTTP code, payload)."""
        key, args, mode, refresh = plan(body)
        if mode == 'program':
            return 200, self._served(self._program(key[1]), False)
        if mode == 'questions':
            return 200, self._served(self._questions(key[1]), False)
        if mode == 'answer':
            return 200, self._served(self._answer_record(key[1], key[2]), False)
        if mode == 'operation':
            return self._operation(key[1], key[2])
        if mode in ('rebuild', 'ask'):
            return self._enqueue(body, key, mode)
        if mode == 'cast':
            return 200, self._served(self._cast(key[1]), False)
        code, data = self._judge('list', *self.runner(self.argv(args), self.cwd))
        return code, self._served(data, False)

    # ------------------------------------------------------------------ Room's own typed errors

    @staticmethod
    def _error(message):
        text = message or 'The Boom state could not be read from the Engine Room.'
        return BoomError(502, text)

    def _refusal(self, answer):
        """One Room envelope's typed error as this bridge's own refusal, its code kept for the page."""
        code = (answer or {}).get('code')
        message = (answer or {}).get('message') or 'The Boom state could not be read from the Engine Room.'
        if code in ('boom_not_migrated', 'boom_migration_pending'):
            return BoomMigrationPending(message, detail_code=code)
        if code in ('unknown_coverage', 'store_unavailable'):
            return BoomError(503, message, detail_code='store_unavailable')
        if code in ANSWER_STATUS:
            return BoomError(ANSWER_STATUS[code], message, detail_code=code)
        if code == 'not_found':
            return BoomError(404, message, detail_code='not_found')
        if code == 'invalid_argument':
            return BoomError(400, message, detail_code='invalid_argument')
        return BoomError(502, message, detail_code=code or 'room_error')

    def _read(self, method, *args, **kwargs):
        """One Room read's data, or its typed refusal."""
        try:
            with self._room() as room:
                answer = getattr(room, method)(*args, **kwargs)
        except StaleBuildError as error:
            raise BoomMigrationPending(str(error), detail_code='store_unavailable') from None
        except (StoreError, sqlite3.Error, OSError) as error:
            raise BoomError(503, f'The Engine Room store is unavailable. ({type(error).__name__}: {error})',
                            detail_code='store_unavailable') from None
        if not isinstance(answer, dict) or not answer.get('ok'):
            raise self._refusal(answer)
        return answer

    def _read_optional(self, method, *args, **kwargs):
        """One Room read's data, or None for Room's own not_found; every other refusal is raised typed."""
        try:
            return self._read(method, *args, **kwargs)
        except BoomError as error:
            if error.code == 404:
                return None
            raise

    # ------------------------------------------------------------------ read-only modes (in-process, zero children)

    def _program(self, handle):
        """One standing account from Room's own read (its verified body and cut included), never a child."""
        data = self._read('boom', handle, include_runs=True, body=True).get('data') or {}
        account = data.get('account') or {}
        latest = data.get('latest_run') or None
        body_text = data.get('body')
        published = bool(account.get('published_run_id')) and body_text is not None
        if published:
            status = 'ready'
        elif latest is not None and latest.get('state') in ('failed', 'cancelled') and latest.get('error_detail'):
            status = 'unavailable'
        else:
            status = 'skipped'
        summary = {'status': status}
        if status == 'ready':
            summary.update(text=body_text, cached=True)
            if account.get('published_at') is not None:
                summary['at'] = int(float(account['published_at']) * 1000)
            for field, name in (('published_model', 'model'), ('published_effort', 'effort'),
                                ('published_seconds', 'seconds')):
                if account.get(field) is not None:
                    summary[name] = account[field]
        elif status == 'unavailable':
            summary['error'] = latest.get('error_detail') or 'The latest account build failed.'
        eligibility = data.get('retry_eligibility')
        if isinstance(eligibility, dict):
            retry_at = eligibility.get('retry_eligible_at')
            summary['retryEligibility'] = {
                'automaticEligible': bool(eligibility.get('automatic_eligible')),
                'retryEligibleAt': int(float(retry_at) * 1000) if retry_at is not None else None,
                'failedCooldownActive': bool(eligibility.get('failed_cooldown_active')),
                'explicitRefreshAllowed': bool(eligibility.get('explicit_refresh_allowed')),
            }
        if latest is not None:
            update = {'runId': latest.get('run_id'), 'state': latest.get('state')}
            for field, name in (('error_detail', 'error'), ('failed_stage', 'failedStage'),
                                ('error_code', 'errorCode'), ('gatherer_state', 'gathererState'),
                                ('writer_state', 'writerState'), ('publication_state', 'publicationState')):
                if latest.get(field) is not None:
                    update[name] = latest[field]
            summary['update'] = update
        title = handle
        try:
            page = self._read('program', handle, live=False).get('data')
        except BoomError:
            page = None
        if isinstance(page, dict) and page.get('title'):
            title = page['title']
        return {'schemaVersion': SCHEMA, 'mode': 'program', 'status': 'ok', 'asOf': int(self.clock() * 1000),
                'entries': [{'handle': handle, 'title': title, 'detail': {'summary': summary}}]}

    def _questions(self, handle):
        """The program's permanent question history from its one owner (oc_view_cache), never a child."""
        try:
            data = self._read('boom', handle).get('data') or {}
        except BoomError as error:
            if error.code == 404:
                return {'schemaVersion': SCHEMA, 'mode': 'questions', 'status': 'ok', 'questions': []}
            raise
        program_uuid = data.get('program_uuid')
        try:
            questions = oc_view_cache.Cache(program_uuid).questions()
        except BoomAnswerError as error:
            raise BoomError(502, str(error), detail_code=error.code or 'blob_corrupt') from None
        except (OSError, ValueError) as error:
            raise BoomError(502, f'the permanent question history could not be read: {type(error).__name__}: {error}',
                            detail_code='blob_corrupt') from None
        return {'schemaVersion': SCHEMA, 'mode': 'questions', 'status': 'ok', 'questions': questions}

    def _answer_record(self, handle, run):
        """One SHA-256-verified permanent answer (the standing body/cut or the question record) plus the one explicit-open
        touch of a non-standing account; Room's metadata read and store are finished before the content read."""
        answer = self._read('boom_answer', handle, run).get('data') or {}
        self._touch(answer)
        return {'schemaVersion': SCHEMA, 'mode': 'answer', 'status': 'ok', **answer}

    def _touch(self, answer):
        """An explicit open of a non-standing answer records its use through Boom.touch at the act, once per open. A
        standing account is never swept, so it is not touched; a failed touch is reported by name, never swallowed."""
        if answer.get('is_standing'):
            return
        try:
            with self._store() as store:
                Boom(store, clock=self.clock).touch(answer['program_uuid'], answer['account_key'],
                                                   at=float(self.clock()))
        except StaleBuildError as error:
            raise BoomError(503, f'the Boom answer was read, but Boom.touch could not run: {error}',
                            detail_code='store_unavailable') from None
        except (BoomAnswerError, StoreError, sqlite3.Error, OSError, RuntimeError) as error:
            raise BoomError(502, f'the Boom answer was read, but Boom.touch failed: {type(error).__name__}: {error}',
                            detail_code='store_unavailable') from None

    def _operation_payload(self, handle, operation, run):
        if run.get('program') != handle:
            raise BoomError(404, 'No Boom operation matches this operationId; fetch the latest account or question list.')
        recorded = run.get('state')
        if recorded in ('ready', 'failed', 'cancelled'):
            state = 'done'
        elif isinstance(recorded, str) and recorded:
            state = recorded          # the owner's own recorded state, never reclassified by the App
        else:
            state = 'not known'
        payload = {'schemaVersion': SCHEMA, 'status': 'ok', 'mode': 'operation', 'handle': handle,
                   'operationId': operation, 'runId': run.get('run_id'), 'run_id': run.get('run_id'), 'state': state,
                   'runState': recorded}
        if state == 'done':
            if recorded == 'ready':
                payload['result'] = {'code': 200, 'data': self._program(handle)}
            else:
                reason = run.get('error_detail') or (
                    'The boom was cancelled.' if recorded == 'cancelled' else 'The boom failed.')
                payload['result'] = {'code': 502, 'data': self._failure(run.get('mode') or 'program', reason)}
        return 200, self._served(payload, False)

    def _operation(self, handle, operation):
        """One durable request by id, read through Room at the request; a real not_found is 404."""
        return self._operation_payload(handle, operation, self._read('boom_run', operation).get('data') or {})

    # ------------------------------------------------------------------ deliberate builds

    def _enqueue(self, body, key, mode):
        """Hand one ask or rebuild to Unit 8's Boom.enqueue_run in this request and answer the queued run.

        The state in the answer is the owner's own: the row `enqueue_run` returned, else the run row Room holds, else
        `not known`. The App never calls a queued run running by itself. An absent producer refuses by name."""
        handle, operation = key[1], key[2]
        program = self._read('resolve_boom_program', handle).get('data') or {}
        try:
            with self._store() as store:
                boom = Boom(store, clock=self.clock)
                enqueue = getattr(boom, 'enqueue_run', None)
                if not callable(enqueue):
                    raise BoomError(
                        503, 'Boom.enqueue_run is not available: Unit 8\'s producer (scripts/engine/prog/boom.py) is '
                             'not built yet, so no question or rebuild was started.', detail_code='boom_enqueue_unavailable')
                run = enqueue(program_uuid=program.get('program_uuid'), program=program.get('program'),
                              mode='summary' if mode == 'rebuild' else 'tools',
                              hint=body.get('question') if mode == 'ask' else None,
                              answer_agent=body.get('answerAgent') or None,
                              research_agent=body.get('researchAgent') or None,
                              operation_id=operation)
        except StaleBuildError as error:
            raise BoomMigrationPending(str(error), detail_code='store_unavailable') from None
        except (BoomAnswerError, StoreError, sqlite3.Error, OSError) as error:
            raise BoomError(503, f'Boom could not queue this request: {type(error).__name__}: {error}',
                            detail_code='store_unavailable') from None
        row = dict(run) if isinstance(run, dict) else {}
        run_id = row.get('run_id') or row.get('runId') or (run if isinstance(run, str) else None)
        if not isinstance(run_id, str) or not run_id:
            raise BoomError(502, 'Boom.enqueue_run answered without a run id', detail_code='boom_enqueue_unavailable')
        if not isinstance(row.get('state'), str) or not row.get('state'):
            found = self._read_optional('boom_run', run_id) or {}
            data = found.get('data') if isinstance(found, dict) else None
            row = dict(data) if isinstance(data, dict) else {}   # the owner's own run row, never an assumption
        state = row.get('state') if isinstance(row.get('state'), str) and row.get('state') else 'not known'
        return 202, self._served({'schemaVersion': SCHEMA, 'status': 'ok', 'mode': mode, 'handle': handle,
                                  'operationId': operation, 'runId': run_id, 'state': state}, False)

    # ------------------------------------------------------------------ the cast (no child, ever)

    def _cast(self, handle):
        """Display the static cast and declared defaults; the run owner alone applies program policy."""
        import oc_backend
        from oc_view_research import STAGE_LADDERS, _registered_quick
        candidates = [spec.name for spec in agent_catalog.load_catalog().values() if spec.name.startswith('quick-')]
        for agent in sorted(oc_backend.native_quick_workers()):
            if agent not in candidates:
                candidates.append(agent)
        entries = []
        for agent in candidates:
            if not _registered_quick(agent):
                continue
            try:
                model, level = _agent_spec(agent)
            except SystemExit:
                continue
            problem = _cast_problem(agent)
            entries.append({'agent': agent, 'model': model, 'level': level, 'nonChinese': None,
                            'runnable': problem is None, 'reason': problem})
        entries.sort(key=lambda row: (row['model'], row['level'] or '', row['agent']))
        defaults = {}
        for role in ('answerer', 'gatherer'):
            agent = STAGE_LADDERS[role][2]
            problem = _cast_problem(agent)
            row = {'agent': agent, 'model': None, 'level': None, 'nonChinese': None,
                   'runnable': problem is None, 'reason': problem}
            if problem is None:
                row['model'], row['level'] = _agent_spec(agent)
            defaults[role] = row
        return {'schemaVersion': SCHEMA, 'mode': 'cast', 'status': 'ok', 'handle': handle,
                 'companyFacing': None, 'entries': entries, 'defaults': defaults}

    def _served(self, payload, hit):
        return {**payload, 'servedAt': int(self.clock() * 1000), 'cacheHit': hit}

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
