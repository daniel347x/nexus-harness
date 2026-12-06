"""How the Reader fails (line B, contract rev 1 §6, §11 B10): the 200 ms cut, the queue of 256 and busy, slow and
abandoned callers, held subscribers dropped at once on hang-up and woken by the data_version watcher; then B10 itself:
the Reader killed, frozen for 60 s, flooded and fed slow and abandoned callers under a continuing read storm and a
continuing writer, while the core keeps answering.

B1, B2 and B6 need line F's rig (live sessions answering callbacks and Sends). Until its b10 mode runs these cases,
the stand-ins here are the latency of a core verb (``health``, probed from its own process) for B1 and B2 and the
core's own longest step (``health.load.loop_lag_ms_max_60s``) for B6. With CLAUDE_READER_RECEIPTS naming a folder, the
B10 run writes its numbers there.
"""
import json
import os
from pathlib import Path
import signal
import sqlite3
import socket
import time

import pytest

from test_claude_reader_kit import (_STARTED, Background, call, case_door_frozen, case_door_stopped, case_flooded,
                                    case_frozen, case_slow_and_abandoned, case_stopped, exchange, framed, health,
                                    loop_lag, read_reply, seed_events, start_host, stop_host, until, wal_state)

SLOW_SID = '22222222-2222-4222-8222-222222222222'
CUT = {'ok': False, 'error': 'StatementCut',
       'message': 'a read statement ran past its 200 ms cut; ask a narrower question',
       'code': 'operation_failed'}
# The B6 stand-in's bound: the core's loop must stay free while the Reader/door is killed, frozen,
# flooded and fed slow callers. A loop the Reader actually blocks shows the 60 s freeze itself (tens
# of thousands of ms); machine load alone measured 62 ms at load average 20, so a 50 ms bound tripped
# on load, not on a block. One second stays far above load and far below a real block.
LOOP_LAG_BLOCKED_MS = 1000


def _cut_short(number, frame):
    raise KeyboardInterrupt(f'signal {number}: run cut short')


@pytest.fixture(autouse=True)
def _no_host_outlives_its_test():
    """A start runs its host in a session of its own, so a timeout or a runner that kills this process group never
    reaches it, and a plain SIGTERM ends pytest without running a ``finally``. For each test here SIGTERM and SIGHUP
    raise KeyboardInterrupt instead (the test's ``finally`` and this teardown run, then pytest stops), and teardown
    stops every host a start recorded that no stop ended: a failed start, a failed test, or a cut-short run."""
    previous = {number: signal.signal(number, _cut_short) for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        try:
            for path in list(_STARTED):
                stop_host(path, timeout=10)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)


def _seed_slow_statement(root, rows=600_000):
    """One conversation with a complete row set and many diagnostics: row_diagnostics' sort over them is one statement
    far past 200 ms. The row set is needed: a conversation without one answers at once and reads no diagnostics."""
    from claude_headless.rows import SqliteRows
    seed_events(root, 10)
    db = sqlite3.connect(Path(root) / 'host.sqlite3')
    db.execute('INSERT INTO row_sets(sid,body) VALUES (?,?)', (SLOW_SID, json.dumps(SqliteRows.empty('complete'))))
    db.executemany('INSERT INTO row_diagnostics(sid,scope,n,body) VALUES (?,?,?,?)',
                   ((SLOW_SID, 'main', n, json.dumps({'revision': rows - n, 'pad': 'x' * 40})) for n in range(rows)))
    db.commit()
    db.close()


def _probe(sock, seconds):
    return Background('probe_core', sock, seconds)


def test_the_cut_stops_a_long_statement_and_a_flood_past_the_queue_is_told_busy(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    _seed_slow_statement(root)
    slow = {'method': 'row_diagnostics', 'params': {'execution_id': 'cc-' + SLOW_SID, 'limit': 1}}
    start_host(root, sock, reader='off')
    try:
        started = time.monotonic()
        by_core = json.loads(exchange(sock, slow, timeout=120))
        core_ms = (time.monotonic() - started) * 1000
        assert by_core['ok'] and core_ms > 250  # the core answers it, on its own thread, however long it takes
        call(sock, 'reader_switch', to='on')
        until(lambda: health(sock)['reader']['state'] == 'serving', timeout=10)
        started = time.monotonic()
        assert json.loads(exchange(sock, slow, timeout=60)) == CUT
        assert (time.monotonic() - started) * 1000 < 1500
        probe = _probe(sock, 6)
        flood = case_flooded(sock, slow, callers=600)
        during = probe.result()
        busy = sum(n for k, n in flood.items() if k.startswith('ReaderUnavailable'))
        assert sum(flood.values()) == 600 and flood.get('lost', 0) == 0, flood
        assert busy >= 200 and flood.get(f"StatementCut: {CUT['message']}", 0) >= 16, flood
        link = health(sock)['reader']
        assert link['busy'] >= 1 and link['state'] == 'serving'
        assert during['p99_ms'] <= 50, during  # the core answers its own verbs while the Reader drowns
    finally:
        stop_host(sock)


def test_slow_abandoned_and_held_callers(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    seed_events(root, 600, detail_bytes=8000)          # a 500-event replay page is about 4 MB
    start_host(root, sock)
    big = {'method': 'replay', 'params': {'limit': 500}}
    try:
        slow = case_slow_and_abandoned(sock, big, slow=8, abandoned=32)
        until(lambda: health(sock)['reader']['sending'] == 8, timeout=30, why=lambda: health(sock)['reader'])
        # A held subscriber that hangs up is dropped at once; a held one is woken by a new event.
        head = call(sock, 'replay', limit=500)
        while head['has_more']:
            head = call(sock, 'replay', cursor=head['cursor'], limit=500)
        with socket.socket(socket.AF_UNIX) as gone:
            gone.connect(str(sock))
            gone.sendall(framed({'method': 'subscribe', 'params': {'cursor': head['cursor']}}))
            until(lambda: health(sock)['reader']['held'] == 1, timeout=10)
        hung_up = time.monotonic()
        until(lambda: health(sock)['reader']['held'] == 0, timeout=5)
        assert time.monotonic() - hung_up < 1.5
        with socket.socket(socket.AF_UNIX) as waiting:
            waiting.connect(str(sock))
            waiting.settimeout(30)
            waiting.sendall(framed({'method': 'subscribe', 'params': {'cursor': head['cursor'], 'limit': 5}}))
            until(lambda: health(sock)['reader']['held'] == 1, timeout=10)
            db = sqlite3.connect(root / 'host.sqlite3')
            db.execute("INSERT INTO events(sid,generation,time,kind,detail) VALUES ('',1,?,'fixture_write','{}')",
                       (time.time(),))
            db.commit()
            db.close()
            written = time.monotonic()
            page = json.loads(read_reply(waiting))
            assert page['ok'] and [e['kind'] for e in page['result']['events']] == ['fixture_write']
            assert time.monotonic() - written < 1.0
        # The slow callers never read: dropped after 30 s, and the abandoned ones are gone already.
        until(lambda: health(sock)['reader']['dropped']['slow'] == 8, timeout=45, why=lambda: health(sock)['reader'])
        link = health(sock)['reader']
        assert link['dropped']['gone'] >= 32 and link['sending'] == 0 and link['held'] == 0
        for conn in slow:
            conn.close()
    finally:
        stop_host(sock)


def test_b10_the_reader_killed_frozen_flooded_and_slow_leaves_the_core_answering(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    seed_events(root, 3000, detail_bytes=2000)
    start_host(root, sock)
    numbers = {'started_at': time.time()}
    storm_packet = {'method': 'replay', 'params': {'limit': 100}}
    slow = []
    try:
        writer = Background('write_until_eof', root, 200)
        storm = Background('storm_until_eof', sock, storm_packet, 32)
        try:
            time.sleep(2)
            numbers['wal_before'] = wal_state(root)
            numbers['baseline'] = {'health': _probe(sock, 5).result(), 'loop_lag_ms': loop_lag(sock),
                                   'slow_steps': health(sock).get('slow_steps')}
            probe = _probe(sock, 4)
            numbers['stopped'] = case_stopped(sock)
            numbers['stopped']['health'] = probe.result()
            frozen = case_frozen(sock, 60, during=lambda: {'health': _probe(sock, 60).result(),
                                                           'wal_worst': wal_state(root)})
            numbers['frozen'] = {**frozen['during'], 'pid': frozen['frozen_pid'], 'loop_lag_ms': loop_lag(sock),
                                 'slow_steps': health(sock).get('slow_steps')}  # which core step, if one was long
            until(lambda: health(sock)['reader']['in_flight'] < 32, timeout=60)
            probe = _probe(sock, 8)
            numbers['flooded'] = case_flooded(sock, storm_packet, callers=600)
            numbers['flooded_health'] = probe.result()
            probe = _probe(sock, 5)
            slow = case_slow_and_abandoned(sock, {'method': 'replay', 'params': {'limit': 500}}, slow=16,
                                           abandoned=64)
            numbers['slow_and_abandoned'] = {'health': probe.result(), 'loop_lag_ms': loop_lag(sock),
                                             'slow_steps': health(sock).get('slow_steps')}  # the flood's included
        finally:
            storm.stop()
            writer.stop()
        numbers['storm'], numbers['writer'] = storm.result(), writer.result()
        # The run is over (storm and writer stopped): 30 s later every frame is checkpointed and the log is still.
        time.sleep(20)
        early = wal_state(root)
        time.sleep(10)
        numbers['wal_after_30s'] = late = wal_state(root)
        numbers['wal_growing'] = late['wal_bytes'] > early['wal_bytes']
        numbers['reader'] = health(sock)['reader']
        numbers['loop_lag_ms_end'] = loop_lag(sock)
        receipts = os.environ.get('CLAUDE_READER_RECEIPTS')
        if receipts:
            Path(receipts, f'b10-{int(numbers["started_at"])}.json').write_text(json.dumps(numbers, indent=1))
        for phase in ('baseline', 'frozen', 'slow_and_abandoned'):
            assert numbers[phase]['health']['p99_ms'] <= 50, (phase, numbers[phase])   # B1/B2 stand-in
            assert numbers[phase]['loop_lag_ms'] <= LOOP_LAG_BLOCKED_MS, (phase, numbers[phase])  # B6 stand-in
        assert numbers['stopped']['health']['p99_ms'] <= 50, numbers['stopped']
        assert numbers['flooded_health']['p99_ms'] <= 50, numbers['flooded_health']
        assert late['frames'] == late['checkpointed'] and not numbers['wal_growing'], numbers
        assert numbers['reader']['state'] == 'serving' and numbers['reader']['restarts'] == 1
        # The Reader keeps answering through all of it (its capacity is the receipt's to report, not a budget here).
        assert sum(numbers['flooded'].values()) == 600 and numbers['storm'].get('ok', 0) > 0, numbers
    finally:
        for conn in slow:
            conn.close()
        stop_host(sock)


def test_b10_the_door_stopped_and_frozen_leaves_the_core_answering(tmp_path):
    """DECISION [ap:QEPPTB] postcondition 5 on the B10 stand-ins: the door killed, then frozen for 60 s, under a
    continuing read storm and a continuing writer. The core accepts whatever the door does not, so its own answers
    (B1 and B2's stand-in) and its longest step (B6's) hold; what the door held at that instant is counted (stranded
    when killed, held while frozen) beside what each storm caller saw (lost, or a wait through the freeze)."""
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    seed_events(root, 3000, detail_bytes=2000)
    start_host(root, sock)
    numbers = {'started_at': time.time()}
    storm_packet = {'method': 'replay', 'params': {'limit': 100}}
    try:
        writer = Background('write_until_eof', root, 200)
        storm = Background('storm_until_eof', sock, storm_packet, 32)
        try:
            time.sleep(2)
            numbers['baseline'] = {'health': _probe(sock, 5).result(), 'loop_lag_ms': loop_lag(sock)}
            probe = _probe(sock, 4)
            numbers['door_stopped'] = case_door_stopped(sock)
            numbers['door_stopped'].update(health=probe.result(), loop_lag_ms=loop_lag(sock))
            frozen = case_door_frozen(sock, 60, during=lambda: {'health': _probe(sock, 60).result()})
            numbers['door_frozen'] = {**frozen, 'loop_lag_ms': loop_lag(sock),
                                      'slow_steps': health(sock).get('slow_steps')}
            time.sleep(2)
        finally:
            storm.stop()
            writer.stop()
        numbers['storm'], numbers['writer'] = storm.result(), writer.result()
        numbers['reader'] = health(sock)['reader']
        receipts = os.environ.get('CLAUDE_READER_RECEIPTS')
        if receipts:
            Path(receipts, f'b10-door-{int(numbers["started_at"])}.json').write_text(json.dumps(numbers, indent=1))
        stopped, frozen = numbers['door_stopped'], numbers['door_frozen']
        for phase in (numbers['baseline'], stopped, frozen['during']):
            assert phase['health']['p99_ms'] <= 50, numbers  # B1/B2 stand-in: the core answers its own verbs
        for phase in (numbers['baseline'], stopped, frozen):
            assert phase['loop_lag_ms'] <= LOOP_LAG_BLOCKED_MS, numbers  # B6 stand-in: the loop is never blocked
        door = numbers['reader']['door']
        assert stopped['case'] == 'door_stopped' and frozen['case'] == 'door_frozen'
        assert door['state'] == 'serving' and door['restarts'] == 1 and door['stranded'] == stopped['stranded']
        assert numbers['reader']['state'] == 'serving' and numbers['reader']['restarts'] == 0  # the Reader untouched
        # What each caller saw: a connection the killed door held was closed under its caller (lost); one the frozen
        # door held waited the freeze out, then was answered; nobody else noticed either.
        storm_lost = numbers['storm'].get('lost', 0) + stopped['health']['lost']
        assert storm_lost <= stopped['stranded'] + frozen['during']['health']['lost'], numbers
        waited = [entry for entry in numbers['storm']['over_5s'] if entry[0] == 'ok' and entry[1] >= 50_000]
        assert len(waited) + frozen['during']['health']['lost'] <= max(1, frozen['held_while_frozen'] or 0) + 1, numbers
        assert numbers['storm'].get('ok', 0) > 0 and door['held'] == 0, numbers
    finally:
        stop_host(sock)
