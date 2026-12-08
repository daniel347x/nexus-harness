"""The Catalog's verbs through the Reader (line B, contract rev 1 §6, §7; rulings 30, 31, 48-50, 73): with the Reader on,
v1 ``list``, ``state``, ``program_activity`` and the six questions are answered by the Reader byte for byte as the core
answers them from its Catalog, apart from the live writer decoration checked separately below; every page and every
refusal is compared. The ``session`` and ``changes`` holds wake on cards; the
switch is ``catalog_meta.reader``, read at start and applied at once; a fork parent that fails shows in ``health``.

The store is line A's random store (``test_claude_catalog_v1.build``): tombstones, records with no timestamp,
undecodable rows, every ownership shape, quota frames on three logins (``test_claude_catalog_questions.enrich``), its
cards built; the scratch core then gives some cards a core's live fields (resident, settled, collecting, attention).
The core runs in its own process, built exactly as ``claude_host.py serve`` builds it (its fork parent forked first,
before ``Host(...)``), with the Host's own ``clock`` and ``monotonic`` frozen, so two answers asked apart in time are
comparable byte for byte: the Reader answers with the core's context (clocks and cursor scope) handed over with each
request. Stopped only by the exact pids its health names.
"""
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import types
import uuid

import test_claude_catalog_questions as q
import test_claude_catalog_v1 as base
from claude_headless import catalog
from test_claude_reader_kit import call, exchange, framed, health, read_reply, serving, stop_host, until

SCRIPTS = Path(__file__).resolve().parent

DRIVER = r'''
import asyncio, os, random, sys, types
sys.path.insert(0, sys.argv[1])
import test_claude_catalog_v1 as base
from claude_headless import reader
from claude_headless.host import Host

root, sock, mode, seed = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
if mode == 'fail':  # the fork itself refused (as ENOMEM would): the host starts without a Reader
    def refuse():
        raise OSError(12, 'Cannot allocate memory')
    real, os.fork = os.fork, refuse
    try:
        reader.fork_parent(mode='on')
    except OSError:
        pass
    os.fork = real
else:
    reader.fork_parent(mode=None if mode == 'stored' else mode)
host = Host(root, sock, launch_builder=base.builder, auth_check=base.auth, clock=base.Clock(base.NOW),
            monotonic=base.Clock(base.MONO))
assert host.catalog.run_pending() and host.catalog.serving()
# A core's live fields on some cards: held sessions (resident, settled, collecting) and supervision attention, each
# written by the Catalog's own touch; the stand-in sessions leave before serving (no process is behind them).
rng = random.Random(seed)
sids = [sid for (sid,) in host.store.db.execute('SELECT sid FROM sessions ORDER BY sid')]

def decoded(sid):
    try:
        return host.store.get('sessions', sid)
    except (ValueError, UnicodeDecodeError):
        return None  # the store's undecodable rows: no card, never planted

records = {sid: decoded(sid) for sid in sids}
free = [sid for sid in sids if records[sid] is not None and not records[sid].get('archived') and sid not in host.sessions]
planted = rng.sample(free, min(8, len(free)))
for sid in planted:
    host.sessions[sid] = types.SimpleNamespace(sid=sid, record=records[sid], generation=records[sid].get('generation'),
        collection_in_progress=rng.random() < 0.4, settled_since=rng.choice([None, base.MONO - 30, base.MONO - 0.5]))
for sid in rng.sample([sid for sid in sids if records[sid] is not None], 5):
    host.supervisor.session_failure(sid, rng.choice(['silence', 'collection']), OSError())
    planted.append(sid)
for sid in planted:
    host.catalog.touch(sid)  # no loop yet: written at once
for sid in planted:
    if isinstance(host.sessions.get(sid), types.SimpleNamespace):
        del host.sessions[sid]
asyncio.run(host.serve())
'''


class Core:
    """A frozen-clock scratch core in its own process (``mode``: on, off, stored, fail)."""

    def __init__(self, base_dir, mode, seed=7):
        self.base_dir, self.mode, self.sock = Path(base_dir), mode, Path(base_dir) / 'h.sock'
        self.log = open(self.base_dir / f'core-{mode}-{time.monotonic_ns()}.log', 'wb')
        self.proc = subprocess.Popen([sys.executable, '-c', DRIVER, str(SCRIPTS), str(self.base_dir / 'state'),
                                      str(self.sock), mode, str(seed)], stdout=self.log, stderr=subprocess.STDOUT)
        self.health = until(self._ready, timeout=60)

    def _ready(self):
        if self.proc.poll() is not None:
            raise AssertionError(f'the scratch core exited: {Path(self.log.name).read_text(errors="replace")[-3000:]}')
        answer = health(self.sock)
        if answer['host_pid'] != self.proc.pid:
            return None
        if self.mode == 'on' and (answer.get('reader') or {}).get('state') != 'serving':
            return None
        return answer

    def stop(self):
        stop_host(self.sock, pid=self.proc.pid)  # stopped by its pid even if its health does not answer
        self.proc.wait(30)
        self.log.close()


def _store(tmp_path, seed, n):
    """Line A's random store with quota frames, its cards built, and the in-process host that built it closed."""
    host, rng, records = base.build(tmp_path, seed, n=n, enrich=q.enrich)
    host.store.db.close()
    os.close(host.host_lock)
    return rng, records


def _requests(rng, records):
    """Every Catalog verb, its pages walked and its refusals: (method, params) of each first request."""
    eids = [r['execution_id'] for r in records]
    some = rng.sample(eids, 12)
    tombstone = next(r['execution_id'] for r in records if r.get('archived'))
    unknown = 'cc-' + str(uuid.UUID(int=rng.getrandbits(128), version=4))
    prefix = some[0][3:11]
    walks = [('list', {}), ('list', {'all': True, 'summary': True}), ('list', {'live': True})]
    for params in ({'limit': 9}, {'all': True, 'summary': True, 'limit': 13}, {'role': 'worker', 'limit': 5},
                   {'socket': '[ap:SOCK01]', 'limit': 3}, {'programs': ['AAAAAA', '[ap:BBBBBB]'], 'limit': 4},
                   {'window_days': 30, 'limit': 6}, {'live': True, 'limit': 4}, {'execution_ids': some[:7], 'limit': 2},
                   {'all': True, 'role': 'Manager', 'summary': True}, {'cursor': 'not-a-cursor'}):
        walks.append(('list', {**params, 'paged': True}))
    walks += [('list', {**base.random_params(rng, records), 'paged': True}) for _ in range(6)]
    walks += [('state', {'execution_id': eid}) for eid in some + [tombstone]]
    walks += [('state', {'execution_id': unknown}), ('state', {'execution_id': 'cc-not-a-uuid'}), ('state', {})]
    walks += [('program_activity', {}), ('program_activity', {'since': int((base.NOW - 86400) * 1000)}),
              ('program_activity', {'since': 'x'})]
    for eid in some[:6] + [tombstone]:
        walks += [('session', {'id': eid}), ('session', {'id': eid, 'fields': 'summary'}),
                  ('session', {'id': eid, 'fields': 'record', 'include': ['recovery', 'last_receipt', 'synthetic'],
                               'window_for': 'claude-opus-5-5'})]
    walks += [('session', {'id': unknown}), ('session', {'id': 7}), ('session', {}),
              ('session', {'id': some[0], 'fields': 'everything'}), ('session', {'id': some[0], 'include': ['x']})]
    walks += [('live', {'limit': 3}), ('live', {'fields': 'summary', 'limit': 2}), ('live', {'role': 'worker'}),
              ('live', {'fields': 'record'}), ('live', {'cursor': 'junk'}), ('live', {'role': 7})]
    for by, value in (('role', 'worker'), ('program', 'AAAAAA'), ('socket', '[ap:SOCK01]'), ('parent', 'cc-parent'),
                      ('launched_by', 'cc-a'), ('title', 'session 3'), ('ids', some), ('prefix', prefix),
                      ('window', 7 * 86400)):
        walks += [('inventory', {'by': by, 'value': value, 'limit': 4}),
                  ('inventory', {'by': by, 'value': value, 'fields': 'summary', 'limit': 3}),
                  ('inventory', {'by': by, 'value': value, 'newest': 5})]
    walks += [('inventory', {'by': 'all', 'purpose': 'maintenance', 'limit': 50}), ('inventory', {'by': 'fault'}),
              ('inventory', {'by': 'all'}), ('inventory', {'by': 'nope', 'value': 1}), ('inventory', {}),
              ('inventory', {'by': 'role', 'value': 'worker', 'newest': 5, 'cursor': 'x'})]
    walks += [('changes', {'since': 0, 'limit': 25}), ('changes', {'since': 0, 'fields': 'summary', 'limit': 10}),
              ('changes', {'since': 0, 'program': 'AAAAAA'}), ('changes', {'since': 0, 'role': 'worker', 'limit': 6}),
              ('changes', {'since': 0, 'socket': '[ap:SOCK01]'}), ('changes', {'since': 0, 'ids': some[:5]}),
              ('changes', {'since': -1}), ('changes', {'since': 0, 'role': 'worker', 'program': 'AAAAAA'})]
    walks += [('quota', {}), ('quota', {'identity': q.LOGINS[0][1]}), ('quota', {'identity': q.LOGINS[2][1]}),
              ('quota', {'annual': {'label': 'personal', 'revision': q.REVISION}}), ('quota', {'identity': 7})]
    walks += [('seat_facts', {'socket': '[ap:SOCK01]', 'title': 'session 3'}), ('seat_facts', {'socket': 'plain'}),
              ('seat_facts', {})]
    return walks


def _walk(sock, method, params):
    """One request and every page after it, as a caller walks it: the replies' exact bytes."""
    replies = []
    for _ in range(400):
        reply = exchange(sock, {'method': method, 'params': params})
        replies.append(reply)
        answer = json.loads(reply)
        result = answer.get('result') if answer['ok'] else None
        if not isinstance(result, dict) or not result.get('has_more'):
            return replies
        params = {**params, 'since': result['version']} if method == 'changes' else {**params, 'cursor': result['cursor']}
    raise AssertionError(f'{method} {params}: more than 400 pages')


def _answers(sock, walks):
    return [_walk(sock, method, params) for method, params in walks]


def _without_writer(reply):
    """Compare every stored field while checking the answer-time writer shape separately."""
    def strip(value):
        if isinstance(value, dict):
            carrier = isinstance(value.get('card1'), dict)
            card = value.get('format') == 'card/1'
            if 'writer' in value and (carrier or card or 'rows' in value or 'changed' in value):
                writer = value.pop('writer')
                assert isinstance(writer, dict)
                assert {'tick_age_ms', 'stalled'} <= writer.keys() <= {'tick_age_ms', 'stalled', 'behind'}
                age = writer['tick_age_ms']
                assert (age is None and card) or (type(age) in (int, float) and age >= 0)
                assert type(writer['stalled']) is bool
                if 'behind' in writer:
                    assert type(writer['behind']) is bool
                if carrier:
                    assert value['card1']['writer']['tick_age_ms'] == age
                    assert value['card1']['writer']['stalled'] == writer['stalled']
            for child in value.values():
                strip(child)
        elif isinstance(value, list):
            for child in value:
                strip(child)
    answer = json.loads(reply)
    strip(answer)
    return json.dumps(answer, ensure_ascii=False, separators=(',', ':')).encode()


def _switch(sock, to):
    answer = call(sock, 'reader_switch', to=to)
    until(lambda: health(sock)['reader']['state'] == ('serving' if to == 'on' else 'off'), timeout=10)
    return answer


def test_catalog_verbs_are_byte_identical_with_the_reader_on_and_off(tmp_path):
    """Reader off (the core answers from its Catalog), Reader on through the door (DECISION [ap:QEPPTB]: the core's
    process stopped meanwhile, so the door takes every connection and the context is the one it computes from the
    core's anchors) and Reader on through the core's own hand-off (the door stopped meanwhile): every page and every
    refusal byte for byte the same after removing the separately checked live writer decoration."""
    rng, records = _store(tmp_path, 23, 260)
    core = Core(tmp_path, 'off')
    sock = core.sock
    try:
        assert health(sock)['questions'] == 1 and 'since_wait' not in health(sock)
        walks = _requests(rng, records)
        before = _answers(sock, walks)
        _switch(sock, 'on')
        until(lambda: serving(health(sock)['reader']), timeout=10)  # the door listening, attached to the front
        link = health(sock)['reader']
        handed, door = link['handed_off'], link['door']
        os.kill(core.proc.pid, signal.SIGSTOP)  # the door's alone: no Reader verb needs the core's process
        try:
            with_reader = _answers(sock, walks)
        finally:
            os.kill(core.proc.pid, signal.SIGCONT)
        pages = sum(len(replies) for replies in with_reader)
        link = health(sock)['reader']
        assert link['door']['to_reader'] == door['to_reader'] + pages  # every page went to the Reader by the door
        assert link['handed_off'] == handed + pages
        os.kill(door['pid'], signal.SIGSTOP)  # the core's own hand-off: it accepts every connection itself
        try:
            by_core = _answers(sock, walks)
            assert health(sock)['reader']['handed_off'] == handed + 2 * pages
        finally:
            os.kill(door['pid'], signal.SIGCONT)
        assert health(sock)['reader']['door']['to_reader'] == door['to_reader'] + pages
        _switch(sock, 'off')
        after = _answers(sock, walks)
        assert before == after  # the frozen core answers the same twice: nothing moved between the passes
        for (method, params), off, on, cored in zip(walks, before, with_reader, by_core):
            assert list(map(_without_writer, on)) == list(map(_without_writer, off)), (
                method, params, [page[:400] for page in on], [page[:400] for page in off])
            assert list(map(_without_writer, cored)) == list(map(_without_writer, off)), (
                method, params, [page[:400] for page in cored], [page[:400] for page in off])
        decoded = [json.loads(page) for replies in with_reader for page in replies]
        assert pages > len(walks) + 60  # the walks really paged
        assert {answer['error'] for answer in decoded if not answer['ok']} >= {'QuestionRefused', 'ValueError',
                                                                                 'TypeError'}
        rows = [row for answer in decoded if answer['ok'] and isinstance(answer['result'], list)
                for row in answer['result']]
        assert any(row.get('settled_age_seconds') is not None for row in rows)  # live fields were compared too
        print(json.dumps({'compared': {'walks': len(walks), 'pages': pages,
                                       'refusals': sum(1 for answer in decoded if not answer['ok']),
                                       'bytes': sum(len(page) for replies in with_reader for page in replies),
                                       'by_verb': {m: sum(len(r) for (mm, _), r in zip(walks, with_reader) if mm == m)
                                                   for m in sorted({m for m, _ in walks})}}}))
    finally:
        core.stop()


def _reinstate(sock, **fields):
    """One new record written through the core (``reinstate`` of a record it never held): a new card."""
    sid = str(uuid.uuid4())
    record = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'cwd': '/w', 'role': 'worker',
              'labels': {'title': 'held test'}, **fields}
    call(sock, 'reinstate', execution_id='cc-' + sid, record=record, transcript_path=None)
    return 'cc-' + sid


def _held(sock, method, params):
    held = socket.socket(socket.AF_UNIX)
    held.connect(str(sock))
    held.settimeout(30)
    held.sendall(framed({'method': method, 'params': params}))
    return held


def test_session_and_changes_holds_wake_on_cards(tmp_path):
    rng, records = _store(tmp_path, 31, 60)
    core = Core(tmp_path, 'off')
    sock = core.sock
    try:
        eid = _reinstate(sock, program='[ap:BBBBBB]')
        # The Reader off: a hold is refused, as before phase 4 (ruling 31); changes with since and no wait is the
        # ordinary question (clarification 17).
        for params in ({'id': eid, 'since': 0}, {'id': eid, 'since': 0, 'wait': 1}):
            refused = json.loads(exchange(sock, {'method': 'session', 'params': params}))
            assert refused['error'] == 'QuestionRefused'
        assert json.loads(exchange(sock, {'method': 'changes', 'params': {'since': 0, 'wait': 1}}))['error'] == \
            'QuestionRefused'
        assert call(sock, 'changes', since=0, limit=1)['rows']
        _switch(sock, 'on')
        assert health(sock)['since_wait'] == 1
        ordinary = exchange(sock, {'method': 'session', 'params': {'id': eid}})
        version = json.loads(ordinary)['result']['version']
        # Something past V already: the ordinary answer, apart from live writer age (P2 §3.6; ruling 49).
        assert _without_writer(exchange(sock, {
            'method': 'session', 'params': {'id': eid, 'since': 0, 'wait': 5}})) == _without_writer(ordinary)
        # Nothing past V: the deadline answer carries the version the answer is complete through.
        started = time.monotonic()
        unchanged = json.loads(exchange(sock, {'method': 'session', 'params': {'id': eid, 'since': version,
                                                                                  'wait': 1}}))
        assert unchanged == {'ok': True, 'result': {'changed': False, 'version': version}}
        assert 0.9 <= time.monotonic() - started < 3.0
        # A malformed hold is refused at once, never held.
        started = time.monotonic()
        assert json.loads(exchange(sock, {'method': 'session', 'params': {'id': 'cc-nope', 'since': 0, 'wait': 30}}))[
            'error'] == 'ValueError'
        assert time.monotonic() - started < 2.0
        # A held session wakes when its own card changes, not when another does.
        held = _held(sock, 'session', {'id': eid, 'since': version, 'wait': 30})
        until(lambda: health(sock)['reader']['held'] == 1, timeout=10)
        _reinstate(sock, program='[ap:CCCCCC]')        # another card: the store's version moves, this one's does not
        time.sleep(0.5)
        assert health(sock)['reader']['held'] == 1
        call(sock, 'forget', execution_ids=[eid])        # its own card changes (a tombstone)
        woke = time.monotonic()
        answer = json.loads(read_reply(held))
        held.close()
        assert time.monotonic() - woke < 1.0
        assert answer['ok'] and 'changed' not in answer['result'] and answer['result']['row']['archived']
        assert answer['result']['version'] > version
        # The forget worker writes the record once more when it is done: wait for it, so versions stand still.
        until(lambda: not call(sock, 'state', execution_id=eid).get('forget_pending'), timeout=20)
        # changes with one stable key and wait: only a matching card wakes it (ruling 50).
        head = call(sock, 'changes', since=0, limit=500)
        while head['has_more']:
            head = call(sock, 'changes', since=head['version'], limit=500)
        v = head['version']
        keyed = _held(sock, 'changes', {'since': v, 'wait': 30, 'program': 'AAAAAA'})
        anything = _held(sock, 'changes', {'since': v, 'wait': 30})
        until(lambda: health(sock)['reader']['held'] == 2, timeout=10)
        other = _reinstate(sock, program='[ap:BBBBBB]')
        first = json.loads(read_reply(anything))           # any card wakes the unkeyed hold
        anything.close()
        assert [row['id'] for row in first['result']['rows']] == [other]
        time.sleep(0.5)
        assert health(sock)['reader']['held'] == 1          # the keyed hold is still held
        mine = _reinstate(sock, program='[ap:AAAAAA]')
        second = json.loads(read_reply(keyed))
        keyed.close()
        assert [row['id'] for row in second['result']['rows']] == [mine] and 'changed' not in second['result']
        # The keyed deadline: {changed: false} at the store's version, the caller's next since (item 43).
        last = call(sock, 'changes', since=0, limit=500)
        while last['has_more']:
            last = call(sock, 'changes', since=last['version'], limit=500)
        deadline = json.loads(exchange(sock, {'method': 'changes', 'params': {'since': last['version'], 'wait': 1,
                                                                               'program': 'AAAAAA'}}))
        assert _without_writer(json.dumps(deadline)) == _without_writer(json.dumps({
            'ok': True, 'result': {'changed': False, 'version': last['version']}}))
    finally:
        core.stop()


def _stored_switch(root):
    db = sqlite3.connect(f'file:{root / "host.sqlite3"}?mode=ro', uri=True)
    try:
        return catalog.reader_mode(types.SimpleNamespace(store=types.SimpleNamespace(db=db)))
    finally:
        db.close()


def test_the_switch_is_stored_read_at_start_and_applied_at_once(tmp_path):
    _store(tmp_path, 41, 20)
    root = tmp_path / 'state'
    core = Core(tmp_path, 'stored')
    try:
        assert health(core.sock)['reader']['mode'] == 'off' and _stored_switch(root) == 'off'
        assert _switch(core.sock, 'on')['stored'] is True and _stored_switch(root) == 'on'  # applied at once
    finally:
        core.stop()
    core = Core(tmp_path, 'stored')
    try:
        # Read at start, and up before the public socket bound: the very first health that answers already shows the
        # Reader serving, so the restart's readiness pair (health, then one list page; restart.py asks it once, with
        # no retry) gets the Reader's answer, never ReaderUnavailable.
        assert core.health['reader']['mode'] == 'on' and core.health['reader']['state'] == 'serving'
        page = call(core.sock, 'list', all=True, summary=True, paged=True, limit=1)
        assert page['records'] and health(core.sock)['reader']['handed_off'] == 1
        _switch(core.sock, 'off')
        assert _stored_switch(root) == 'off'
    finally:
        core.stop()
    core = Core(tmp_path, 'stored')
    try:
        assert health(core.sock)['reader']['mode'] == 'off' and health(core.sock)['reader']['pid'] is None
    finally:
        core.stop()


def test_a_fork_parent_that_failed_says_so_in_health(tmp_path):
    _store(tmp_path, 43, 20)
    core = Core(tmp_path, 'fail')
    sock = core.sock
    try:
        answer = health(sock)
        assert answer['reader_handoff'] == 1 and 'since_wait' not in answer
        assert answer['reader']['state'] == 'failed'
        assert answer['reader']['error'] == 'OSError: [Errno 12] Cannot allocate memory'
        assert call(sock, 'reader_switch', to='status')['state'] == 'failed'
        switched = call(sock, 'reader_switch', to='on')               # stored for the next start, still failed now
        assert switched['stored'] is True and switched['mode'] == 'on' and switched['state'] == 'failed'
        assert call(sock, 'list', all=True, paged=True, limit=1)['records']  # every verb is the core's
        assert call(sock, 'live')['rows'] is not None and health(sock)['reader']['handed_off'] == 0
    finally:
        core.stop()
