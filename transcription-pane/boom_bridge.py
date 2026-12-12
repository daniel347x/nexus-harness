"""💥 Boom in the Manager App: the off-request owner behind POST /api/boom.

    server.Handler._boom_route  →  BoomBridge.answer(body, gone=…)  →  AppRoomHub reads, or one `bash scripts/oc.sh view --json` child

Every request first checks the Engine Room cutover gate (`prog_boom_meta['migrated_v2_at']`) through the Manager App's
one Room hub; before it, every mode answers HTTP 503 with `Retry-After: 5` and `boom_migration_pending`, with no child
and no store write. After it, `program`, `operation`, `questions` and `answer` are served strictly in-process through
that hub's five closed reads (`boom_migrated`, `boom_program`, `boom_questions`, `boom_run`, `boom_answer_meta`), with
zero raw `prog_boom_*` SQL and zero direct Room opens here: an answer is resolved by the hub in SQLite only and then
verified by `Boom.verify_and_load_answer` strictly after the hub returned (its store and I/O lock already released), so
the standing `blobs/<run_id>.md` body and cut, or the permanent `questions/<record_id>.json` history (which outlives
reclaimed account rows), is SHA-256-checked off-lock. The durable `prog_boom_operations` mapping lets an operation id
survive a Manager App restart. Only the temporary standalone branch (`hub=None`, before the W5-B.1 hub merges) reads
through one read-only Room helper, and a broken or unavailable hub never falls back to it: it answers a typed 503. `rebuild` and `ask`
deduplicate and conflict-check that operation id against SQLite, then run one `oc.sh view` child (fixed argv in this
checkout, `--operation-id` included) under PaneActivity('/api/boom'); the child's JSON comes back unchanged with
servedAt and cacheHit beside it, and an unusable answer is a plain 502. Polling a just-dispatched operation id is never
a 404: while its child is still starting or running SQLite has no row yet and the in-flight job answers `running`, and a
child that dies before admitting its row leaves one bounded, short-lived pre-claim fault that answers `done` with a
plain 502. `list` keeps its `oc.sh view --json` child, now
gated; the read-only `cast` mode answers one program's permitted question-boom cast, computed fresh per request from
the CLI's own registry and Dan's standing model rulings — never a browser-supplied model: every registered quick agent
that is neither GPT-6.2 ([ap:TP7NN2], through gpt62_launch_guard.gpt61_twin) nor retired (its own description markers),
with its provider/model, thinking level and non-Chinese flag (Chinese-provider entries left out for a company-facing
program), plus each role's environment-aware resolved default and whether it may run. Every choice and every resolved
default passes the same permitted-agent predicate before any child starts; a forbidden or retired one is refused in
plain words, never silently swapped. Company-facing builds use the CLI's own identity rule and --no-chinese.
Mode='answer' is the one write path: on a non-standing question account whose last open is an hour or more old, it
dispatches ONE off-thread, debounced Boom.touch (never on the request thread, never for a standing account), so the
question history is spared the reclaim sweep. No poller, no RAM payload cache, no deadline: a child runs to its end,
the pane's quiet restart waits for each child, and it publishes only its own result. Detached boom owners remain the
CLI's.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import threading
import time

import pane_room  # its import puts scripts/ on sys.path, before the engine imports below
from engine.prog.boom import Boom, BoomAnswerError, BoomNotMigrated
from engine.store import Store, StoreError

REPO = Path(__file__).resolve().parents[1]
OC_SH = REPO / 'scripts' / 'oc.sh'
SCHEMA = 1
WINDOW = '48h'               # the CLI's own default list window: no --since is passed for it
TOUCH_SECONDS = 3600.0       # Boom.touch's own debounce: an explicit answer open bumps a non-standing row once an hour
PRECLAIM_FAULT_TTL = 300.0   # bounded retention for a child that fails before admitting prog_boom_operations
PRECLAIM_FAULT_LIMIT = 64    # cap on retained pre-claim child errors
BODY_LIMIT = 8 * 1024 * 1024  # the existing pane wire convention; a dictated question is text, not a short selector
ACTIVITY = '/api/boom'       # PaneActivity's key while a child runs: start.sh restart waits for it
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


def _answer_error(code, message):
    """One typed Boom answer failure as this bridge's own refusal, its code kept for the page."""
    code = code or 'store_unavailable'
    words = message or 'The stored Boom answer could not be read and verified.'
    if code in ('boom_not_migrated', 'boom_migration_pending'):
        return BoomMigrationPending(words, detail_code=code)
    return BoomError(ANSWER_STATUS.get(code, 502), words, detail_code=code)


def _hub_unavailable_error():
    """W5-B.1's hub exception when its module is present; this standalone branch carries no app_room_hub."""
    try:
        from app_room_hub import HubUnavailableError
    except ImportError:
        return None
    return HubUnavailableError


def _touch_bg(db_path, program_uuid, account_key, at, clock):
    """One debounced last_used_at bump off the request thread: best-effort, never a failed request."""
    try:
        with Store.open(db_path) as store:
            Boom(store, clock=clock).touch(program_uuid, account_key, at=at)
    except Exception:  # noqa: BLE001 — the answer already stands; a lost touch only risks one idle sweep later
        pass


def _description_pointer(path):
    """The agent file's `description:` front-matter value, quotes stripped, or None. Those markers are the only
    machine-readable record of retirement: `[NOT FOR USE …` (Dan's GPT-6.2 ruling) or `retired: …` (the file's
    own replacement pointer)."""
    try:
        text = path.read_text(encoding='utf-8')[:2000]
    except OSError:
        return None
    match = re.search(r'^description:\s*(.+)$', text, re.M)
    return match[1].strip().strip('"\'').strip() if match else None


def _agent_spec(agent):
    """(provider/model, level) for a host-only native alias or an agent file; never requires a .md file for native."""
    import oc_backend
    import oc_seat as seat
    native = oc_backend.native_quick_worker(agent)
    if native:
        return f"{native['backend']}/{native['model']}", native.get('effort')
    return seat.agent_model(agent), seat.agent_variant(agent)


def _env_agent(role):
    """Explicit registered quick agent from the role's environment override, or None when left to the run owner."""
    from oc_view_research import BOOM_ROLES, _registered_quick
    _, _, env_name, _ = BOOM_ROLES[role]
    value = (os.environ.get(env_name) or '').strip()
    return value if value and _registered_quick(value) else None


def _cast_problem(agent, *, chinese_ok):
    """Why this registered quick agent may not run in the question boom, or None when it may. Only Dan's standing
    model rulings refuse anything: GPT-6.2 for every role ([ap:TP7NN2], named by gpt62_launch_guard.gpt61_twin —
    the guard's own function, never a re-derived pattern), retired agent files (their own description markers),
    and — on a company-facing program — a Chinese-provider model. Nothing else is filtered and there is no second
    approval list; one predicate serves the offered entries, host-only native aliases, and explicit overrides alike."""
    import oc_seat as seat
    from gpt62_launch_guard import gpt61_twin
    from oc_view_research import _registered_quick, non_chinese_agent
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
    described = _description_pointer(seat.REPO / 'agents' / 'agent' / f'{agent}.md')
    if described:
        if described.startswith('[NOT FOR USE'):
            return f'{agent} is marked not for use in its agent file: {described[:200]}'
        if described.startswith('retired:'):
            return f'{agent} is retired — its agent file says: {described.split(". ", 1)[0]}.'
    if not chinese_ok and not non_chinese_agent(agent):
        return (f'{agent} runs a Chinese-provider model ({model}); a company-facing program never runs one '
                '(the no-Chinese rule).')
    return None


def _cast_pair(field, agent):
    """The ask's one argv pair for a chosen role: the receipt's own field names, the CLI's own flags."""
    return ['--answer-agent' if field == 'answerAgent' else '--research-agent', agent]


def _ask_agent(body, field, handle):
    """Validate one ask's optional cast choice — or, when omitted, any explicit environment override — and return the
    CLI's flag pair, or None when the role stays on Default (deferring live ladder/posture choice to the run owner).
    A choice is never silently dropped or swapped: a forbidden or retired explicit choice or environment override is
    refused in plain words before any child."""
    from oc_view_research import company_facing
    role_key = 'answerer' if field == 'answerAgent' else 'gatherer'
    role = 'answering agent' if field == 'answerAgent' else 'question gatherer'
    company = company_facing(None, handle)
    if field not in body:  # absent means Default: validate an env override if set, else defer ladder choice to the owner
        agent = _env_agent(role_key)
        if agent:
            problem = _cast_problem(agent, chinese_ok=not company)
            if problem:
                raise BoomError(400, f'The {role} default resolves to {agent}, which is not permitted: {problem} '
                                     'No question was started; pick a permitted agent for it in the question window.')
        return None
    value = body[field]
    if not isinstance(value, str) or not value.strip():
        raise BoomError(400, f'{field} is a registered quick agent name, or leave it out for the boom default')
    agent = value.strip()
    problem = _cast_problem(agent, chinese_ok=not company)
    if problem:
        raise BoomError(400, f'The {role} {agent} is not permitted for this question boom: {problem}')
    return _cast_pair(field, agent)


def plan(body):
    """Map one typed Boom request to the existing CLI: fixed argv only, agent names chosen from the CLI's own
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
        return ('program', handle), ['view', '--json', '-v', handle], mode, refresh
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
            answer_pair = _ask_agent(body, 'answerAgent', handle)
            research_pair = _ask_agent(body, 'researchAgent', handle)
            args += (answer_pair or []) + (research_pair or []) + ['--hint-file', '-', '--operation-id', operation]
        else:
            args += ['--refresh', '--operation-id', operation]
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
#   comment=POST /api/boom's owner: a fail-closed boom_migrated gate returns HTTP 503 with Retry-After 5 for every mode before the cutover; after it, program, operation, questions and answer read strictly in-process through the five-method AppRoomHub (boom_migrated, boom_program, boom_questions, boom_run, boom_answer_meta: zero raw prog_boom_* SQL and zero direct Room opens here), and an answer is SHA-256-verified by Boom.verify_and_load_answer strictly after the hub released its store and I/O lock, with typed 404/409/502/503 refusals (boom_answer_not_found, ambiguous_boom_answer_key, blob_missing/blob_corrupt/question_sha_mismatch, store_unavailable) and never a Room fallback from a broken hub. The same typed mapping covers non-raising Room/Hub envelopes: every typed answer code keeps its status, unknown_coverage with store coverage silent is store_unavailable, and only a real not_found may continue an operation poll or start a child. Only the temporary hub=None standalone branch reads through one read-only Room helper (marked for removal at the W5-B join). rebuild and ask deduplicate by the durable SQLite operation id and run one fixed-argv oc.sh view child per new request under PaneActivity, and mode='operation' checks SQLite first, then an active in-flight child of that id (state running) and a bounded short-lived pre-claim child error (state done, result.code 502) before any 404; mode='answer' dispatches the 1-hour debounced non-standing Boom.touch off the request thread only for a verified question open. List and the read-only cast keep their existing contracts, no RAM payload or operation map survives a restart, and BoomBridge keeps zero self.kept, self.operations and REUSE_SECONDS state.,
# ]
class BoomBridge:
    def __init__(self, *, runner=None, clock=time.time, activity=None, start=None, oc_sh=OC_SH, cwd=REPO, hub=None):
        self.runner = runner or run_child
        self.clock, self.activity, self.hub = clock, activity, hub
        self.start = start or (lambda work: threading.Thread(target=work, name='boom-child', daemon=True).start())
        self.oc_sh, self.cwd = Path(oc_sh), Path(cwd)
        self.lock = threading.Lock()
        self.jobs = {}       # key → the _Job in flight for it
        self._preclaim_faults = {}   # (handle, operation) → (recorded_at, (code, payload)) for pre-claim failures only
        self._completed_seq = 0      # incremented under self.lock whenever a rebuild/ask job leaves self.jobs

    def argv(self, args):
        return ['bash', str(self.oc_sh), *args]

    def answer(self, body, gone=None, wait=0.5):
        """One request → (HTTP code, payload), or None when the page went away while it waited (its child goes on)."""
        self._require_migrated()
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
            return self._dispatch(body, key, args, mode)
        with self.lock:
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

    # ------------------------------------------------------------------ the cutover gate

    def _hub_call(self, method, *args):
        """One AppRoomHub read. A missing method or an unavailable hub is a typed 503, never a Room fallback, and
        the engine's own typed Boom failures keep their codes through the same closed mapping."""
        call = getattr(self.hub, method, None)
        if not callable(call):
            raise BoomMigrationPending(f'The Manager App Room hub is unavailable (no {method}()); retry shortly.')
        try:
            return call(*args)
        except BoomNotMigrated as error:
            raise _answer_error('boom_not_migrated', str(error)) from None
        except BoomAnswerError as error:
            raise _answer_error(error.code, str(error)) from None
        except (StoreError, sqlite3.Error) as error:
            raise _answer_error('store_unavailable',
                                f'The Engine Room store is unavailable. ({type(error).__name__})') from None
        except Exception as error:
            unavailable = _hub_unavailable_error()
            if unavailable is not None and isinstance(error, unavailable):
                raise BoomMigrationPending('The Manager App Room hub is unavailable; retry shortly.') from None
            raise

    def _require_migrated(self):
        """Fail closed before any mode: a readable store whose prog_boom_meta carries migrated_v2_at."""
        if self.hub is not None:
            try:
                migrated = self._hub_call('boom_migrated')
            except BoomError:
                raise
            except Exception as error:  # noqa: BLE001 — an unreadable gate is a pending migration, never an empty answer
                raise BoomMigrationPending(
                    f'Boom SQLite migration is pending; retry shortly. ({type(error).__name__})') from None
        else:
            migrated = self._standalone_room(self._room_migrated)
        if not migrated:
            raise BoomMigrationPending()

    @staticmethod
    def _room_migrated(room):
        """The cutover gate read from the one temporary standalone Room."""
        try:
            return bool(Boom.is_migrated(room.store))
        except Exception as error:  # noqa: BLE001 — an unreadable gate is a pending migration, never an empty answer
            raise BoomMigrationPending(
                f'Boom SQLite migration is pending; retry shortly. ({type(error).__name__})') from None

    @staticmethod
    def _pending(res):
        """Raise the typed refusal for a Room/Hub envelope that reports an error instead of usable data: either
        cutover gate, one of the closed answer-read codes, or an untrustworthy store (unknown_coverage while the
        store coverage is silent). A plain not_found is left to the caller's own contract."""
        error = res.get('error') or {}
        code = error.get('code')
        if code is None:
            return
        if code in ('boom_migration_pending', 'boom_not_migrated'):
            raise BoomMigrationPending(
                error.get('message') or 'Boom SQLite migration is pending; retry shortly.', detail_code=code)
        if code == 'unknown_coverage' and (res.get('coverage') or {}).get('store') == 'silent':
            raise _answer_error('store_unavailable',
                                error.get('message') or 'The Engine Room store is unavailable.')
        if code in ANSWER_STATUS:
            raise _answer_error(code, error.get('message'))

    @staticmethod
    def _operation_row(res):
        """The durable run from one boom_run envelope, or None for a genuine not_found. Every other envelope error
        is raised typed, so a poll or a dispatch never mistakes an unreadable store for a lost operation or for
        permission to start a child."""
        error = res.get('error') or {}
        if res.get('ok') and res.get('data') and not error.get('code'):
            return res['data']
        BoomBridge._pending(res)
        if error.get('code') in (None, 'not_found'):
            return None
        raise BoomError(502, 'The Boom operation state could not be read from SQLite.')

    # W5-B join: remove self.hub is None Room fallback once merged with W5-B.1 AppRoomHub
    def _standalone_room(self, read):
        """The standalone branch's one read-only Room open, before the W5-B.1 hub merges. Every hub=None path routes
        through here, so deleting this helper at the join leaves zero Room opens in this module."""
        room = pane_room.open_room()
        if room is None:
            raise BoomMigrationPending('Engine Room store unavailable or unmigrated.')
        try:
            return read(room)
        finally:
            pane_room.close_room(room)

    # ------------------------------------------------------------------ read-only modes (in-process, zero children)

    def _program(self, handle):
        """One standing account, built from the hub's read-only program and verified-body reads; never a child."""
        if self.hub is not None:
            res, page = self._hub_call('boom_program', handle)
        else:
            res, page = self._standalone_room(
                lambda room: (room.boom(handle, include_runs=True, body=True),
                              room.program(handle, index_only=True)))
        error = res.get('error') or {}
        if not res.get('ok') or error.get('code'):
            self._pending(res)
            if error.get('code') == 'not_found':
                raise BoomError(404, 'No Boom program matches this handle; fetch the latest list.')
            if not res.get('ok'):
                raise BoomError(502, 'The Boom state could not be read from SQLite.')
        data = res.get('data') or {}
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
        if page.get('ok') and isinstance(page.get('data'), dict):
            title = page['data'].get('name') or handle
        return {'schemaVersion': SCHEMA, 'mode': 'program', 'status': 'ok', 'asOf': int(self.clock() * 1000),
                'entries': [{'handle': handle, 'title': title, 'detail': {'summary': summary}}]}

    def _questions(self, handle):
        """The program's permanent question history from the hub's read (disk records), never a child."""
        if self.hub is not None:
            res = self._hub_call('boom_questions', handle)
        else:
            res = self._standalone_room(lambda room: room.boom(handle, include_questions=True))
        error = res.get('error') or {}
        if not res.get('ok') or error.get('code'):
            self._pending(res)
            if error.get('code') == 'not_found':
                return {'schemaVersion': SCHEMA, 'mode': 'questions', 'status': 'ok', 'questions': []}
            if not res.get('ok'):
                raise BoomError(502, 'The stored Boom questions could not be read.')
        questions = (res.get('data') or {}).get('questions')
        if not isinstance(questions, list):
            questions = []
        return {'schemaVersion': SCHEMA, 'mode': 'questions', 'status': 'ok', 'questions': questions}

    def _answer_record(self, handle, run):
        """One SHA-256-verified permanent answer (the standing body/cut or the question record) plus the one
        explicit-open touch of a stale non-standing account. Metadata is resolved by the hub in SQLite only; the
        disk read and verification run strictly after the hub returned, its store and I/O lock already released."""
        if self.hub is not None:
            meta = self._hub_call('boom_answer_meta', handle, run)
            try:
                answer = Boom.verify_and_load_answer(meta)
            except BoomAnswerError as error:
                raise _answer_error(error.code, str(error)) from None
        else:
            res = self._standalone_room(lambda room: room.boom_answer(handle, run))
            if not res.get('ok'):
                self._pending(res)
                error = res.get('error') or {}
                raise _answer_error(error.get('code'), error.get('message'))
            answer = res.get('data') or {}
        if not answer.get('is_standing'):
            now = float(self.clock())
            last_used_at = answer.get('last_used_at')
            if last_used_at is None or now - float(last_used_at) >= TOUCH_SECONDS:
                identity = pane_room.store_identity()
                if identity is not None:
                    db_path, account_key = identity[0], answer['account_key']
                    program_uuid = answer['program_uuid']
                    self.start(lambda: _touch_bg(db_path, program_uuid, account_key, now, self.clock))
        return {'schemaVersion': SCHEMA, 'mode': 'answer', 'status': 'ok', **answer}

    def _prune_preclaim_faults(self, now):
        """Drop expired or excess pre-claim child errors; caller holds self.lock."""
        expired = [k for k, (at, _reply) in self._preclaim_faults.items() if now - at > PRECLAIM_FAULT_TTL]
        for k in expired:
            del self._preclaim_faults[k]
        if len(self._preclaim_faults) > PRECLAIM_FAULT_LIMIT:
            oldest = sorted(self._preclaim_faults.items(), key=lambda item: item[1][0])
            for k, _ in oldest[:len(self._preclaim_faults) - PRECLAIM_FAULT_LIMIT]:
                del self._preclaim_faults[k]

    def _read_operation_row(self, operation):
        """One read-only hub boom_run lookup for operation_id."""
        if self.hub is not None:
            return self._hub_call('boom_run', operation)
        return self._standalone_room(lambda room: room.boom_run(operation))

    def _operation_payload(self, handle, operation, run):
        if run.get('program') != handle:
            raise BoomError(404, 'No Boom operation matches this operationId; fetch the latest account or question list.')
        state = 'done' if run.get('state') in ('ready', 'failed', 'cancelled') else 'running'
        payload = {'schemaVersion': SCHEMA, 'status': 'ok', 'mode': 'operation', 'handle': handle,
                   'operationId': operation, 'runId': run.get('run_id'), 'run_id': run.get('run_id'), 'state': state}
        if state == 'done':
            if run.get('state') == 'ready':
                payload['result'] = {'code': 200, 'data': self._program(handle)}
            else:
                reason = run.get('error_detail') or (
                    'The boom was cancelled.' if run.get('state') == 'cancelled' else 'The boom failed.')
                payload['result'] = {'code': 502, 'data': self._failure(run.get('mode') or 'program', reason)}
        return 200, self._served(payload, False)

    def _operation(self, handle, operation):
        """One durable request by id: SQLite first, then an in-flight child or a bounded pre-claim fault; 404 last."""
        with self.lock:
            seq_before = self._completed_seq
        res = self._read_operation_row(operation)
        run = self._operation_row(res)
        if run is not None:
            return self._operation_payload(handle, operation, run)
        with self.lock:
            self._prune_preclaim_faults(float(self.clock()))
            in_flight = (self.jobs.get(('rebuild', handle, operation))
                         or self.jobs.get(('ask', handle, operation)))
            if in_flight is not None:
                payload = {'schemaVersion': SCHEMA, 'status': 'ok', 'mode': 'operation', 'handle': handle,
                           'operationId': operation, 'runId': None, 'run_id': None, 'state': 'running'}
                return 200, self._served(payload, False)
            fault = self._preclaim_faults.get((handle, operation))
            if fault is not None:
                _, (fault_code, fault_data) = fault
                payload = {'schemaVersion': SCHEMA, 'status': 'ok', 'mode': 'operation', 'handle': handle,
                           'operationId': operation, 'runId': None, 'run_id': None, 'state': 'done',
                           'result': {'code': fault_code, 'data': fault_data}}
                return 200, self._served(payload, False)
            seq_after = self._completed_seq
        if seq_after != seq_before:
            run = self._operation_row(self._read_operation_row(operation))
            if run is not None:
                return self._operation_payload(handle, operation, run)
        raise BoomError(404, 'No Boom operation matches this operationId; fetch the latest account or question list.')

    # ------------------------------------------------------------------ deliberate builds

    def _dispatch(self, body, key, args, mode):
        """Join an identical operation, refuse a changed one, or start one child for a new operation id."""
        handle, operation = key[1], key[2]
        expected = 'summary' if mode == 'rebuild' else 'tools'
        run = self._operation_row(self._read_operation_row(operation))
        if run is not None:
            if run.get('program') != handle or run.get('mode') != expected:
                raise BoomError(400, 'this operation id already belongs to another request')
            detail = run.get('detail') if isinstance(run.get('detail'), dict) else {}
            if mode == 'ask':
                if isinstance(detail.get('hint'), str):
                    from oc_view_cache import normalize_hint
                    if normalize_hint(detail['hint']) != normalize_hint(body.get('question')):
                        raise BoomError(400, 'this operation id already belongs to another request')
                for field in ('answerAgent', 'researchAgent'):
                    if field in detail and detail.get(field) != (body.get(field) or None):
                        raise BoomError(400, 'this operation id already belongs to another request')
            return 202, self._served({'schemaVersion': SCHEMA, 'status': 'ok', 'mode': mode, 'handle': handle,
                                      'operationId': operation, 'runId': run.get('run_id'), 'state': 'running'}, False)
        request_meta = {'mode': mode, 'handle': handle, 'question': body.get('question'),
                        'answerAgent': body.get('answerAgent') or None,
                        'researchAgent': body.get('researchAgent') or None}
        with self.lock:
            for existing_key, existing_job in self.jobs.items():
                if existing_key[0] in ('rebuild', 'ask') and existing_key[2] == operation:
                    prior = existing_job.request or {}
                    conflict = (existing_key[0] != mode or existing_key[1] != handle)
                    if not conflict and mode == 'ask':
                        from oc_view_cache import normalize_hint
                        if normalize_hint(prior.get('question')) != normalize_hint(body.get('question')):
                            conflict = True
                        elif (prior.get('answerAgent') != request_meta['answerAgent']
                              or prior.get('researchAgent') != request_meta['researchAgent']):
                            conflict = True
                    if conflict:
                        raise BoomError(400, 'this operation id already belongs to another request')
            job, new = self.jobs.get(key), False
            if job is None:
                job, new = _Job(), True
                job.request = request_meta
                self.jobs[key] = job
                self._preclaim_faults.pop((handle, operation), None)
        if new:
            self.start(lambda: self._run(key, self.argv(args), mode, job, body.get('question')))
        return 202, self._served({'schemaVersion': SCHEMA, 'status': 'ok', 'mode': mode, 'handle': handle,
                                  'operationId': operation, 'state': 'running'}, False)

    # ------------------------------------------------------------------ the cast (no child, ever)

    def _cast(self, handle):
        """One program's permitted question-boom cast, computed fresh per request in its worker thread: file-backed
        and host-only native quick aliases read through the same predicates that guard a start, plus each role's
        environment override, the crunch file's first seat or built-in default without running live posture or
        Workflowy (actual ladder selection belongs to the run owner)."""
        import oc_backend
        import oc_seat as seat
        from oc_view_research import BOOM_ROLES, _registered_quick, company_facing, crunch_first, non_chinese_agent
        company = company_facing(None, handle)
        candidates = [path.stem for path in sorted((seat.REPO / 'agents' / 'agent').glob('quick-*.md'))]
        for agent in sorted(oc_backend.native_quick_workers()):
            if agent not in candidates:
                candidates.append(agent)
        entries = []
        for agent in candidates:
            if not _registered_quick(agent) or _cast_problem(agent, chinese_ok=True):
                continue
            try:
                model, level = _agent_spec(agent)
            except SystemExit:
                continue
            allowed = non_chinese_agent(agent)
            if company and not allowed:
                continue  # a company-facing program is offered no Chinese-provider entry at all
            entries.append({'agent': agent, 'model': model, 'level': level, 'nonChinese': allowed})
        entries.sort(key=lambda row: (row['model'], row['level'] or '', row['agent']))
        defaults = {}
        for role in ('answerer', 'gatherer'):
            agent = _env_agent(role) or crunch_first(role, no_chinese=company) or BOOM_ROLES[role][3]
            problem = _cast_problem(agent, chinese_ok=not company)
            row = {'agent': agent, 'model': None, 'level': None, 'nonChinese': None,
                   'runnable': problem is None, 'reason': problem}
            if problem is None:
                row['model'], row['level'] = _agent_spec(agent)
                row['nonChinese'] = non_chinese_agent(agent)
            defaults[role] = row
        return {'schemaVersion': SCHEMA, 'mode': 'cast', 'status': 'ok', 'handle': handle,
                'companyFacing': company, 'entries': entries, 'defaults': defaults}

    def _served(self, payload, hit):
        return {**payload, 'servedAt': int(self.clock() * 1000), 'cacheHit': hit}

    def _run(self, key, argv, mode, job, input_text=None):
        reply = None
        try:
            if self.activity is not None:
                self.activity.begin(ACTIVITY)
            try:
                if mode == 'cast':
                    # The one mode with no child: the permitted cast, computed fresh in this worker thread.
                    reply = (200, self._cast(key[1]))
                else:
                    if mode in ('ask', 'rebuild'):
                        # Reuse the CLI's company-facing identity rule, not a title match or a second program list.
                        from oc_view_research import company_facing
                        if company_facing(None, key[1]):
                            argv = [*argv, '--no-chinese']
                    code, out, err = self.runner(argv, self.cwd, input_text) if input_text is not None else self.runner(argv, self.cwd)
            finally:
                if self.activity is not None:
                    self.activity.end(ACTIVITY)
            if mode != 'cast':
                reply = self._judge('program' if mode in ('ask', 'rebuild') else mode, code, out, err)
        except Exception as error:  # noqa: BLE001 — a failed child is answered, never kept
            what = 'Boom could not build the agent list' if mode == 'cast' else 'Boom could not run oc.sh view'
            reply = (502, self._failure(mode, f'{what}: {error}'))
        finally:
            final_reply = reply or (502, self._failure(mode, 'Boom stopped before oc.sh view answered'))
            with self.lock:
                if mode in ('ask', 'rebuild') and final_reply[0] != 200:
                    now = float(self.clock())
                    self._preclaim_faults[(key[1], key[2])] = (now, final_reply)
                    self._prune_preclaim_faults(now)
                if self.jobs.get(key) is job:
                    del self.jobs[key]
                    if mode in ('ask', 'rebuild'):
                        self._completed_seq += 1
            job.reply = final_reply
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
