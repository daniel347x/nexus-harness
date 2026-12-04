"""The Reader as several processes (contract rev 1 §6 as amended by DECISION [ap:SH1LT7]; line B leg 3): no two query
workers ever share an interpreter, and a query process that crashes or freezes costs only the request it holds,
never the other processes, the held callers or the core.

Scratch hosts run on their own socket and ext4 state root, started the real way and stopped by exact pid.
"""
import json
import os
import signal
import socket
import sqlite3
import threading
import time

from test_claude_reader_kit import (Background, alive, call, exchange, framed, health, read_reply, reader_pids,
                                    seed_events, serving, start_host, stop_host, until)

LOST = {'ok': False, 'error': 'ReaderUnavailable', 'message': 'the read process answering this request ended'}


def _threads(pid):
    return len(os.listdir(f'/proc/{pid}/task'))


def _row(link, role, slot):
    return next(row for row in link['processes'] if row['role'] == role and row['slot'] == slot)


def _asking(sock, packet, callers):
    """``callers`` threads asking ``packet``, each on fresh connections, until ``stop`` is set: their replies."""
    stop, replies, lock = threading.Event(), [], threading.Lock()

    def ask():
        while not stop.is_set():
            reply = json.loads(exchange(sock, packet, timeout=60))
            with lock:
                replies.append(reply)
    threads = [threading.Thread(target=ask, daemon=True) for _ in range(callers)]
    for thread in threads:
        thread.start()

    def end():
        stop.set()
        for thread in threads:
            thread.join(60)
        return replies
    return end


def test_no_two_query_workers_ever_share_a_process(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    seed_events(root, 2000, detail_bytes=1000)
    first = start_host(root, sock, queries=3)
    try:
        link = first['reader']
        assert link['query_processes'] == 3
        assert [(row['role'], row['slot']) for row in link['processes']] == [
            ('front', 0), ('query', 0), ('query', 1), ('query', 2), ('bulk', 0), ('door', 0)]
        pids = reader_pids(link)
        assert len(set(pids)) == 6 and first['host_pid'] not in pids
        # Under a concurrent storm every Reader process stays single-threaded (the front's loop, one worker, or the
        # door's selector: DECISION [ap:QEPPTB]) and
        # every query process answers its share.
        end = _asking(sock, {'method': 'replay', 'params': {'limit': 100}}, 12)
        # At least 3 s and more than 20 samples, all taken under the storm. The pace of this loop is the test
        # process's own (a loaded or long-running pytest process samples slowly), so the window stretches to its
        # sample count, up to a 60 s ceiling, rather than judging the Reader on whatever 3 s happened to collect.
        samples, started = [], time.monotonic()
        try:
            while (time.monotonic() - started < 3 or len(samples) <= 20) and time.monotonic() - started < 60:
                samples.append({pid: _threads(pid) for pid in pids})
                time.sleep(.05)
        finally:
            replies = end()
        assert len(samples) > 20 and all(count == 1 for sample in samples for count in sample.values()), samples[:3]
        assert replies and all(reply['ok'] for reply in replies), [r for r in replies if not r['ok']][:3]
        def shares():
            counts = [_row(health(sock)['reader'], 'query', slot)['answered'] for slot in range(3)]
            return counts if all(counts) and sum(counts) >= len(replies) else None
        assert until(shares, timeout=5)  # each query process's own count (its status, once a second)
        assert reader_pids(health(sock)['reader']) == pids  # none restarted
    finally:
        stop_host(sock)


def test_a_crashed_query_process_leaves_the_others_answering_and_the_core_untouched(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    seed_events(root, 2000, detail_bytes=1000)
    first = start_host(root, sock, queries=2)
    try:
        core, front, victim, other = (first['host_pid'], first['reader']['pid'], _row(first['reader'], 'query', 0),
                                      _row(first['reader'], 'query', 1))
        # The victim is frozen, then given a request (the front cannot tell), then killed while it holds it.
        os.kill(victim['pid'], signal.SIGSTOP)
        end = _asking(sock, {'method': 'replay', 'params': {'limit': 50}}, 6)
        until(lambda: _row(health(sock)['reader'], 'query', 0)['busy'], timeout=10)
        probe = Background('probe_core', str(sock), 4, 0.05)
        time.sleep(1)
        os.kill(victim['pid'], signal.SIGKILL)
        killed = time.monotonic()
        back = until(lambda: (lambda link: link if serving(link) and _row(link, 'query', 0)['pid'] != victim['pid']
                              else None)(health(sock)['reader']), timeout=10)
        back_s = time.monotonic() - killed
        time.sleep(1)  # the restarted process answers its share again
        replies = end()
        during = probe.result()
        # Exactly the request the victim held went unanswered, told so at once; every other one was answered.
        assert [reply for reply in replies if not reply['ok']] == [LOST], [r for r in replies if not r['ok']][:3]
        assert sum(reply['ok'] for reply in replies) > 20
        # The victim restarted on its own backoff; the front and the other query process never noticed.
        assert _row(back, 'query', 0)['restarts'] == 1 and 0.9 <= back_s < 4, back_s
        assert back['pid'] == front and back['restarts'] == 0 and not alive(victim['pid'])
        assert _row(back, 'query', 1)['pid'] == other['pid'] and _row(back, 'query', 1)['restarts'] == 0
        after = health(sock)
        assert after['host_pid'] == core and after['reader']['lost'] == 1
        assert during['p99_ms'] <= 50, during  # the core answered its own verbs throughout
        assert until(lambda: _row(health(sock)['reader'], 'query', 0)['answered'], timeout=5)
    finally:
        stop_host(sock)


def test_a_frozen_query_process_never_holds_back_the_held_callers(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    seed_events(root, 10)
    first = start_host(root, sock, queries=2)
    try:
        pids = [_row(first['reader'], 'query', slot)['pid'] for slot in (0, 1)]
        head = call(sock, 'replay', limit=500)
        with socket.socket(socket.AF_UNIX) as waiting:
            waiting.connect(str(sock))
            waiting.settimeout(30)
            waiting.sendall(framed({'method': 'subscribe', 'params': {'cursor': head['cursor'], 'limit': 5}}))
            until(lambda: health(sock)['reader']['held'] == 1, timeout=10)
            # Both query processes frozen: a new event's wake goes to one of them (the front cannot tell) ...
            for pid in pids:
                os.kill(pid, signal.SIGSTOP)
            db = sqlite3.connect(root / 'host.sqlite3')
            db.execute("INSERT INTO events(sid,generation,time,kind,detail) VALUES ('',1,?,'fixture_write','{}')",
                       (time.time(),))
            db.commit()
            db.close()
            written = time.monotonic()
            stuck = until(lambda: next((row for row in health(sock)['reader']['processes'] if row['busy']), None),
                          timeout=5)
            # ... and only the other one is let go: the wake it never answers is given to that one after 1 s.
            let_go = next(pid for pid in pids if pid != stuck['pid'])
            os.kill(let_go, signal.SIGCONT)
            page = json.loads(read_reply(waiting))
            woke_s = time.monotonic() - written
        assert page['ok'] and [event['kind'] for event in page['result']['events']] == ['fixture_write']
        assert woke_s < 3.0, woke_s
        assert alive(stuck['pid']) and health(sock)['reader']['state'] == 'serving'
    finally:
        stop_host(sock)
