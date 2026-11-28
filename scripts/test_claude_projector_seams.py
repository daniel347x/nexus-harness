"""Line R1 on line B's seams (contract [ap:8QQOSQ] R1.4, R1.5, R1.10; clarification [ap:BQKQDF] items 69, 72b, 73(3)):
a host started the real way (``claude_host.py start``) in file mode with the Reader on. The Projector is the fork
parent's second kind of child: forked from the core's own code with its own comm, restarted after a kill, listed in
``health.reader.children``. A held ``rows_changed`` stays held while the Projector is frozen, though the store has moved,
and wakes on the rows file's commit once it runs again. Every process is stopped by the exact pid its host names."""
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import time

from claude_headless import projector
from claude_headless.host import Host
from test_claude_headless_host import auth, builder
from test_claude_reader_kit import (alive, comm, framed, health, parent, read_reply, start_host, stop_host,
                                    until)

SID = '44444444-4444-4444-8444-444444444444'
EID = 'cc-' + SID


def frame_bytes(n):
    value = {'type': 'assistant', 'uuid': f'a-{n}', 'session_id': SID,
             'message': {'role': 'assistant', 'id': f'm-{n}', 'content': [{'type': 'text', 'text': f'line {n}'}]}}
    return (json.dumps(value) + '\n').encode()


def inline_store(base):
    """Three frames projected inline (the conversation's legacy set), then file mode stored for the next start."""
    from claude_headless.store import private_dir
    previous = projector.start_override('inline')
    try:
        host = Host(base / 'state', base / 'build.sock', builder, auth)
    finally:
        projector.start_override(previous)
    try:
        store = host.store
        for n in range(3):
            raw = frame_bytes(n)
            with store.batch():
                private_dir(store.path(SID, 1, 'stdout').parent)
                offset = store.append_bytes(SID, 1, 'stdout', raw)
                store.event(SID, 1, 'native_frame', {'type': 'assistant'}, 'stdout', offset, len(raw), time.time(),
                            _frame=raw)
        with store.batch():
            store.db.execute("INSERT OR REPLACE INTO meta VALUES ('rows_projection', 'file')")
    finally:
        host.store.db.close()
        os.close(host.host_lock)
    return base / 'state'


def append_frame(root, n):
    """One more frame, written the way the core writes one (raw bytes first, then its event), from outside the host."""
    raw = frame_bytes(n)
    path = root / SID / 'g000001' / 'stdout.bin'
    offset = path.stat().st_size
    with path.open('ab') as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    db = sqlite3.connect(root / 'host.sqlite3', timeout=10)
    try:
        db.execute("INSERT INTO events(sid,generation,time,kind,detail,stream,offset,length) "
                   "VALUES (?,1,?,'native_frame',?,'stdout',?,?)",
                   (SID, time.time(), json.dumps({'type': 'assistant', 'uuid': f'a-{n}'}), offset, len(raw)))
        db.commit()
    finally:
        db.close()


def test_the_projector_rides_the_fork_parent_and_a_held_rows_changed_wakes_on_its_commit(tmp_path):
    root = inline_store(tmp_path)
    sock = tmp_path / 'h.sock'
    start_host(root, sock, reader='on')
    projector_pids = []
    try:
        part = until(lambda: (lambda p: p if p['state'] == 'serving' and p['pid'] else None)(
            health(sock)['rows_projection']['projector']), 30)
        first = part['pid']
        projector_pids.append(first)
        facts = health(sock)
        assert facts['rows_projection']['mode'] == 'file' and part['by'] == 'fork_parent'
        assert comm(first) == 'claude-projecto' and parent(first) == facts['reader']['fork_parent_pid']
        assert facts['reader']['children']['projector']['pid'] == first

        # Killed, it comes back as the fork parent's child, with the Reader's backoff.
        os.kill(first, signal.SIGKILL)  # the child this host keeps, by its exact pid
        part = until(lambda: (lambda p: p if p['state'] == 'serving' and p['pid'] not in (None, first) else None)(
            health(sock)['rows_projection']['projector']), 30)
        second = part['pid']
        projector_pids.append(second)
        assert part['restarts'] == 1 and parent(second) == health(sock)['reader']['fork_parent_pid']

        # The legacy set answers until the conversation's first event in file mode: nothing past its last row yet.
        db = sqlite3.connect(f'file:{root / "host.sqlite3"}?mode=ro', uri=True)
        top, last = db.execute("SELECT MAX(changed), MAX(seq) FROM rows WHERE sid=? AND scope='main'", (SID,)).fetchone()
        db.close()
        with socket.socket(socket.AF_UNIX) as held:
            held.connect(str(sock))
            held.settimeout(30)
            held.sendall(framed({'method': 'rows_changed', 'params': {'execution_id': EID, 'scope': 'main',
                                                                      'since': top, 'after_seq': last, 'wait': 30}}))
            until(lambda: health(sock)['reader']['held'] == 1, 10)
            # Frozen Projector: the store moves, the Reader re-asks, and the rows are not there yet, so it stays held.
            os.kill(second, signal.SIGSTOP)
            try:
                append_frame(root, 3)
                time.sleep(1.0)
                assert health(sock)['reader']['held'] == 1
            finally:
                os.kill(second, signal.SIGCONT)
            thawed = time.monotonic()
            answer = json.loads(read_reply(held))
            woke = time.monotonic() - thawed
        assert answer['ok'], answer
        rows = answer['result']['rows']
        assert [row['changed'] > top for row in rows] == [True] * len(rows) and rows
        assert answer['result']['as_of'] == answer['result']['built_through'] >= rows[-1]['changed']
        assert woke < 3.0  # the rows file's commit woke it, not the deadline
    finally:
        stopped = stop_host(sock)
        until(lambda: not any(alive(pid) for pid in projector_pids), 30)  # each followed its core's end-of-file
        assert stopped
