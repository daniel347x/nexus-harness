"""The scale rig through the companion's test launcher, only when asked (contract rev 1 §11). In the background:

    CLAUDE_RIG=w1 CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh scripts/claude_rig/test_rig.py
    CLAUDE_RIG=full CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh scripts/claude_rig/test_rig.py

W1 is ten minutes of streaming plus setup; the full rig about twenty-five minutes (a 100,000-record clone, 500
stand-ins, the quiet probes, a five-minute storm, a warm restart). The ordinary suite skips both. Overrides:
``CLAUDE_RIG_STREAMING``, ``CLAUDE_RIG_IDLE``, ``CLAUDE_RIG_SECONDS`` (W1 600, full 300); for ``full`` also
``CLAUDE_RIG_RECORDS``, ``CLAUDE_RIG_SMALL``, ``CLAUDE_RIG_LIVE``, ``CLAUDE_RIG_CALLERS``. Which host:
``CLAUDE_RIG_HOST_REF`` (the git ref whose host is measured, default ``HEAD``: e.g. ``origin/host-architecture-r1``
after a ``git fetch``), ``CLAUDE_RIG_HOST_SCRIPTS`` (a checkout's ``scripts`` folder as it is on disk, instead of a
ref), ``CLAUDE_RIG_READER`` (``on``/``off``: line B's Reader switch for the scratch host) and ``CLAUDE_RIG_ROWS``
(``inline``/``file``: R1's rows mode for it), ``CLAUDE_RIG_SYNC`` (``inline``/``group``: R2's sync mode, which
sets ``CLAUDE_HOST_SYNC`` for the rig's host). ``CLAUDE_RIG_SPLIT=1`` times every core step and commit in wall and CPU
time (the commit/sync split in ``split``). ``CLAUDE_RIG=b10`` is B10 on the full rig with the Reader on (about twenty
minutes); its phases take ``CLAUDE_RIG_HOLD`` (30), ``CLAUDE_RIG_FREEZE`` (60), ``CLAUDE_RIG_FLOOD`` (600),
``CLAUDE_RIG_SLOW`` (16) and ``CLAUDE_RIG_ABANDONED`` (64). ``CLAUDE_RIG=reader`` profiles the Reader on the same rig
(clarification 122: the whole load for ``CLAUDE_RIG_SECONDS``, 240, then the callers alone for twice the hold, then the
same calls at 1, 8 and 50 callers and the App's live poll from 8 tabs against one, ``CLAUDE_RIG_SWEEP_SECONDS`` 30
each; about fifteen minutes). ``CLAUDE_RIG_CALLERS_SHAPE`` (``processes``, the default: each caller as the real one
runs; ``threads``: every caller a thread of the rig's process, the shape before) and ``CLAUDE_RIG_TRACE``
(``on``, the default for b10 and reader: the scratch host's trace and the accept probe, so B3-B5 are read at the host).

The other tests here are the rig's own guards, in the ordinary suite (no rig run): its reading of the host's stage
histograms equals line B's, its at-the-host judgment, the accept probe's matching to the host's trace, the callers'
processes against a stand-in host, and the door phases' run and skip paths with a stand-in kit.
"""
import json
import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
MODE = os.environ.get('CLAUDE_RIG')


def options():
    out = os.environ.get('CLAUDE_RIG_OUT') or str(Path(os.environ.get('TMPDIR', '/tmp')) / 'rig-out')
    argv = ['--out', out, '--streaming', os.environ.get('CLAUDE_RIG_STREAMING', '150'),
            '--idle', os.environ.get('CLAUDE_RIG_IDLE', '10'),
            '--seconds', os.environ.get('CLAUDE_RIG_SECONDS', {'w1': '600', 'full': '300', 'reader': '240'}.get(MODE, '60'))]
    for env, flag in (('CLAUDE_RIG_HOST_REF', '--host-ref'), ('CLAUDE_RIG_HOST_SCRIPTS', '--host-scripts'),
                      ('CLAUDE_RIG_READER', '--reader'), ('CLAUDE_RIG_RECORDS', '--records'),
                      ('CLAUDE_RIG_SMALL', '--small'), ('CLAUDE_RIG_LIVE', '--live'),
                      ('CLAUDE_RIG_CALLERS', '--callers'), ('CLAUDE_RIG_ROWS', '--rows'),
                      ('CLAUDE_RIG_SYNC', '--sync'), ('CLAUDE_RIG_KILL_AFTER', '--kill-after'),
                      ('CLAUDE_RIG_SENDERS', '--senders'),
                      ('CLAUDE_RIG_HOLD', '--hold'), ('CLAUDE_RIG_FREEZE', '--freeze'), ('CLAUDE_RIG_FLOOD', '--flood'),
                      ('CLAUDE_RIG_SLOW', '--slow'), ('CLAUDE_RIG_ABANDONED', '--abandoned'),
                      ('CLAUDE_RIG_SWEEP_SECONDS', '--sweep-seconds'), ('CLAUDE_RIG_CALLERS_SHAPE', '--callers-shape'),
                      ('CLAUDE_RIG_TRACE', '--trace')):
        if os.environ.get(env):
            argv += [flag, os.environ[env]]
    if os.environ.get('CLAUDE_RIG_SPLIT'):
        argv.append('--split')
    return argv


def rig_modules():
    for path in (str(HERE), str(HERE.parent)):
        if path not in sys.path:
            sys.path.insert(0, path)
    import callers
    import run
    return run, callers


@pytest.mark.skipif(MODE not in ('w1', 'full', 'crash', 'powercut', 'b10', 'reader'),
                    reason='the rig runs only when CLAUDE_RIG names a mode')
def test_rig():
    run, _ = rig_modules()
    assert run.main([MODE, *options()]) == 0  # the budgets are reported in <mode>.md / <mode>.json, never asserted


# --- the rig's own guards (the ordinary suite) -----------------------------------------------------------------------
def stages_view(by_kind):
    from claude_headless import reader
    return {'bounds_ms': list(reader.STAGE_BOUNDS_MS), 'order': list(reader.STAGES), 'answers': 0, 'held': 0,
            'by_kind': by_kind}


def test_the_rigs_stage_reading_is_line_bs():
    """``run.stage_delta`` reads ``health.reader.stages`` exactly as line B's ``reader.stage_summary`` does, whole
    and as a phase's delta, so the rig needs no import of the host's Reader to read any host's histograms."""
    from claude_headless import reader
    run, _ = rig_modules()
    before = stages_view({'state': {'answer': [0, 3, 5], 'drain': [9]}, 'list': {'answer': [0, 0, 0, 0, 0, 0, 0, 4]}})
    after = stages_view({'state': {'answer': [0, 3, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2],
                                   'drain': [9, 1, 1, 1]},
                         'list': {'answer': [0, 0, 0, 0, 0, 0, 0, 4]},
                         'live': {'answer': [0, 0, 0, 0, 0, 1, 99], 'queue': [100]}})
    for old in (None, before):
        assert run.stage_delta(after, old) == reader.stage_summary(after, old)
    delta = run.stage_delta(after, before)
    assert delta['state']['answer'] == {'n': 2, 'p50': '>10000', 'p99': '>10000'}
    assert 'list' not in delta  # nothing new in the phase
    assert delta['live']['answer'] == {'n': 100, 'p50': 7, 'p99': 7}
    assert run.stage_delta({'reader': 'no stages'}) is None and run.stage_delta(None) is None


def test_at_the_host_adds_the_accept_and_judges_each_budget():
    """B3-B5 at the host = the answer stage's p99 plus the probe's accept p99, against each kind's budget; an
    answer already over its budget misses whatever the accept; no accept measured leaves the rest unjudged; a host
    with no stages is judged at the callers, and says so."""
    run, _ = rig_modules()
    stages = {'state': {'answer': {'n': 50, 'p50': 1, 'p99': 3}, 'drain': {'n': 50, 'p50': 0.25, 'p99': 1}},
              'session': {'answer': {'n': 9, 'p50': 3, 'p99': 15}},
              'list': {'answer': {'n': 20, 'p50': 7, 'p99': 30}},
              'receipt': {'answer': {'n': 4, 'p50': 1, 'p99': 2}}}
    accept = {'accept_ms': {'n': 30, 'p50': 1.0, 'p99': 8.5, 'max': 9.0}, 'by_kind': {}, 'requests': 31, 'failed': 1}
    table = run.at_host(stages, {'state': {'n': 400, 'p99': 41.6}}, accept)
    rows = {row['kind']: row for row in table['rows']}
    assert rows['state']['at_host_p99'] == 11.5 and rows['state']['held'] is False  # 3 + 8.5 > 10: B3 missed
    assert rows['state']['callers_p99'] == 41.6 and rows['state']['drain_p99'] == 1
    assert rows['session']['held'] is False  # 15 > 10 alone
    assert rows['list']['at_host_p99'] == 38.5 and rows['list']['held'] is True  # B5: 30 + 8.5 <= 50
    assert rows['receipt']['budget'] is None and rows['receipt']['held'] is None  # shown, unjudged
    assert 'quota' not in rows  # nothing timed, nothing seen
    assert run.at_host_verdict(table) == 'missed: state 11.5, session 23.5'
    unmeasured = run.at_host({'list': {'answer': {'n': 3, 'p50': 7, 'p99': 30}}}, {}, {'accept_ms': {'n': 0}})
    assert unmeasured['rows'][0]['held'] is None and run.at_host_verdict(unmeasured) == 'unjudged'
    from claude_headless import reader
    edges = run.at_host({'state': {'answer': {'n': 80, 'p50': 3, 'p99': 10}},
                         'inventory': {'answer': {'n': 40, 'p50': 15, 'p99': 50}},
                         'quota': {'answer': {'n': 40, 'p50': 3, 'p99': 7}}},
                        {}, {'accept_ms': {'n': 30, 'p99': 0.41}}, reader.STAGE_BOUNDS_MS)
    edge = {row['kind']: row for row in edges['rows']}
    assert edge['state']['held'] is None and edge['state']['edge'] == [7.41, 10.41]  # its p99 in (7, 10]: unknown
    assert edge['inventory']['edge'] == [30.41, 50.41] and edge['quota']['held'] is True  # 7 + 0.41 <= 10
    assert run.at_host_verdict(edges) == 'a bucket straddles the budget: state 7.41–10.41, inventory 30.41–50.41'
    assert '| state | B3 10 | 80 | 3 / 10 | 0.41 | 10.41 | ≈ |' in run.at_host_md([{'name': 'tail', 'at_host': edges}], 'x')
    older = run.at_host(None, {'state': {'n': 5, 'p99': 9.0}, 'list': {'n': 5, 'p99': 80.0}}, None)
    assert older['source'].startswith('the callers')
    held = {row['kind']: row['held'] for row in older['rows']}
    assert held['state'] is True and held['list'] is False and held['quota'] is None
    assert '| state | B3 10 |' in run.at_host_md([{'name': 'baseline', 'seconds': 60, 'at_host': table}], 'x')


def test_the_accept_probe_is_matched_to_the_hosts_trace(tmp_path):
    """Each of the probe's requests is paired with the trace row whose peer is the probe's pid and whose take()
    falls inside that request (one thread, one request at a time); another caller's rows, a refusal the front never
    wrote and a core verb stay unmatched; the accept is the packet sent until take()."""
    run, _ = rig_modules()
    trace, probe = tmp_path / 'trace', tmp_path / 'probe.jsonl'
    trace.mkdir()
    rows = [{'front_pid': 7, 'wall_minus_monotonic': 0},
            {'kind': 'state', 'peer': 4242, 'took': 10.004, 'at': 10.005, 'written': 10.006, 'closed': 10.007},
            {'kind': 'state', 'peer': 42420, 'took': 10.0045, 'at': 10.005, 'written': 10.006, 'closed': 10.007},
            {'kind': 'list', 'peer': 4242, 'took': 20.010, 'at': 20.011, 'written': 20.020, 'closed': 20.021}]
    (trace / 'front-7.jsonl').write_text('\n'.join(json.dumps(row, separators=(',', ':')) for row in rows) + '\n')
    requests = [{'k': 'state', 'wall': 100.0, 't0': 10.000, 'ts': 10.001, 'tf': 10.0065, 'tx': 10.008, 'ok': True},
                {'k': 'session', 'wall': 101.0, 't0': 15.0, 'ts': 15.001, 'tx': 15.002, 'ok': False, 'e': 'ReaderUnavailable: busy'},
                {'k': 'get_context_usage', 'wall': 102.0, 't0': 16.0, 'ts': 16.001, 'tf': 16.004, 'tx': 16.005, 'ok': True},
                {'k': 'list', 'wall': 103.0, 't0': 20.000, 'ts': 20.002, 'tf': 20.0205, 'tx': 20.022, 'ok': True}]
    probe.write_text('\n'.join(json.dumps(row) for row in [{'probe_pid': 4242, 'wall_minus_monotonic': 90.0},
                                                            *requests]) + '\n')
    pid, matched = run.accept_matched(trace, probe)
    assert pid == 4242 and [entry['host'] and entry['host']['took'] for entry in matched] == [10.004, None, None, 20.010]
    window = run.accept_window(matched, 100.0, 104.0)
    assert window['matched'] == 2 and window['failed'] == 1 and window['accept_ms']['max'] == 8.0
    assert window['by_kind']['state']['host']['p99'] == 5.0  # sent until the last byte written: accept plus answer
    assert window['core_ms']['get_context_usage']['p99'] == 3.0
    assert run.accept_window(matched, 100.5, 102.5)['matched'] == 0


class StandInHost:
    """A Unix socket answering every request ``{'ok': True, ...}`` with empty pages, counting what it was asked."""

    def __init__(self, path):
        self.path, self.asked = str(path), []
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(self.path)
        self.server.listen(64)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with conn:
                head = conn.recv(8, socket.MSG_WAITALL)
                if len(head) < 8:
                    continue
                packet = json.loads(conn.recv(struct.unpack('!Q', head)[0], socket.MSG_WAITALL))
                self.asked.append(packet['method'])
                body = json.dumps({'ok': True, 'result': {'rows': [], 'records': [], 'has_more': False,
                                                          'state': 'ready'}}).encode()
                conn.sendall(struct.pack('!Q', len(body)) + body)

    def close(self):
        self.server.close()


def test_the_callers_processes_keep_the_mix_and_record_each_call(tmp_path):
    """Every kind of the mix runs in exactly one place (the App's process, or a script caller's own with its life),
    at the same counts as the threads' shape; a 'run' caller's process asks its unit and exits with its state; a
    'storm' caller's process asks at once and ends at its stdin's end-of-file, mid-cadence; the App's process warms
    its held rows, answers how long that took and how many threads were still in a call; every call is a record."""
    run, callers = rig_modules()
    assert set(callers.APP_KINDS) | set(callers.SCRIPT_LIFE) == {kind for kind, _, _, _ in callers.MIX}
    assert not set(callers.APP_KINDS) & set(callers.SCRIPT_LIFE)
    assert set(callers.SCRIPT_LIFE.values()) == {'run', 'wait', 'storm'}
    host = StandInHost(tmp_path / 'h.sock')
    try:
        sessions = [['e1', 1], ['e2', 1]]
        shape = callers.CallerProcesses(host.path, sessions, streaming=sessions, managers=[], programs=['P1'],
                                        sockets=['[ap:S1]'], scale=0.1, scratch=tmp_path / 'callers',
                                        paths=(HERE, HERE.parent))
        threads = callers.Callers(host.path, sessions, streaming=sessions, managers=[], programs=['P1'], scale=0.1)
        assert shape.counts() == threads.counts() and threads.describe()['shape'] == 'threads'
        seat = shape.spawn('caller_main', [str(shape.spec), 'seat_start', 0, 'run', {'turn': 0}, 0,
                                           str(shape.scratch / 'seat.jsonl')], 'seat')
        out, _ = seat.communicate(timeout=60)
        assert seat.returncode == 0 and json.loads(out.strip().splitlines()[-1]) == {'turn': 0}
        bell = shape.spawn('caller_main', [str(shape.spec), 'timer_bell', 0, 'storm', {}, 0,
                                           str(shape.scratch / 'bell.jsonl')], 'bell')
        deadline = time.monotonic() + 30
        while not (shape.scratch / 'bell.jsonl').exists() or not (shape.scratch / 'bell.jsonl').read_text():
            assert time.monotonic() < deadline and bell.poll() is None
            time.sleep(0.05)
        began = time.monotonic()
        shape.end_input(bell)  # mid-cadence (5 s): end-of-file ends it at once
        assert shape.finish(bell, time.monotonic() + 10) and bell.returncode == 0
        assert time.monotonic() - began < 4
        warmed = shape.warm()
        assert warmed and not warmed.get('error') and 'ms' in warmed
        assert shape.stop(join=10) == 0
        verbs = [(entry['kind'], entry['verb']) for entry in shape.calls]
        assert ('seat_start', 'quota') in verbs and ('seat_start', 'seat_facts') in verbs
        assert ('timer_bell', 'state') in verbs
        assert any(kind == 'app_programs_warm' for kind, _ in verbs)
        assert all(entry['ok'] for entry in shape.calls) and all('at' in entry and 'ms' in entry for entry in shape.calls)
        assert {'health', 'quota', 'seat_facts', 'state'} <= set(host.asked)
    finally:
        host.close()


def test_the_door_phases_run_with_a_door_and_both_cases_and_else_say_so():
    """Conductor -008's door phases: run only when the Reader kit has both door cases and the host's
    ``health.reader.door`` names a door, each case called as the Reader's own (``case_door_stopped(sock)``;
    ``case_door_frozen(sock, freeze, during=...)`` with the frozen phase's usual during), then one recovery; otherwise
    both recorded as "no door on this host", not run, and no case of the B10 verdict."""
    run, _ = rig_modules()
    calls = []

    def door_stopped(sock):
        calls.append(('case_door_stopped', sock))
        return {'case': 'door_stopped', 'stranded': 2}

    def door_frozen(sock, seconds=60.0, during=None):
        calls.append(('case_door_frozen', sock, seconds))
        return {'case': 'door_frozen', 'seconds': seconds, 'during': during(), 'stranded_connections': 1}
    kit = SimpleNamespace(case_door_stopped=door_stopped, case_door_frozen=door_frozen,
                          wal_state=lambda root: {'root': str(root), 'frames': 0})
    door = {'reader': {'door': {'state': 'serving', 'pid': 4321}}}
    assert run.door_skip(kit, door) is None
    assert run.door_skip(kit, {'reader': {'door': None}}) == 'no door on this host: health.reader.door names none'
    assert run.door_skip(SimpleNamespace(case_door_stopped=door_stopped), door).startswith('no door on this host: '
                                                                                          'the Reader kit has no')
    ran = run.door_phases(lambda name, work, probe_s: {'name': name, 'case': work(), 'probe_s': probe_s}, kit,
                          '/s.sock', '/root', 0, 0, lambda: {'recovered': True}, None)
    assert [phase['name'] for phase in ran] == ['door_stopped', 'door_frozen', 'door_recovered']
    assert calls == [('case_door_stopped', '/s.sock'), ('case_door_frozen', '/s.sock', 0)]
    assert ran[1]['case']['during'] == {'root': '/root', 'frames': 0} and ran[0]['case']['then_s'] == 0
    assert run.stranded_of(ran[0]['case']) == {'stranded': 2}
    assert run.stranded_of(ran[1]['case']) == {'stranded_connections': 1}
    skipped = run.door_phases(None, kit, '/s.sock', '/root', 0, 0, None, run.NO_DOOR)
    assert [(phase['name'], phase['skipped']) for phase in skipped] == [('door_stopped', run.NO_DOOR),
                                                                       ('door_frozen', run.NO_DOOR)]
    held = {'B1': True, 'B2': True, 'B6': True}
    phases = [{'name': name, 'numbers': {'held': held}} for name in run.B10_CASES]
    phases += [{'name': phase['name'], 'numbers': run.b10_numbers(phase, None, None, None)} for phase in skipped]
    budgets = run.b10_budgets({'storm': {'phases': phases, 'wal': {}}})
    assert budgets['B10']['B1_B2_B6_held_in_every_case'] is True
    assert budgets['B10']['door_phases'] == {'door_stopped': run.NO_DOOR, 'door_frozen': run.NO_DOOR}
    phases[-1] = {'name': 'door_frozen', 'numbers': {'held': {'B1': False, 'B2': True, 'B6': True}}}
    assert run.b10_budgets({'storm': {'phases': phases, 'wal': {}}})['B10']['B1_B2_B6_held_in_every_case'] is False
