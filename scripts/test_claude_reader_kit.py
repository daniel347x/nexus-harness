"""Shared fixtures for the Reader's tests (line B, contract rev 1 §6): scratch hosts started the real way
(``claude_host.py start`` on their own socket and ext4 state root), raw one-connection exchanges, a store populated by
a real fixture session, and process facts read from /proc. No test lives here.

Scratch processes are stopped only by the exact pids their own health names; nothing is killed by pattern.
"""
import asyncio
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import time

from claude_headless.client import Client

CLAUDE_HOST = Path(__file__).resolve().parent / 'claude_host.py'


def recv_exact(sock, length):
    data = bytearray()
    while len(data) < length:
        chunk = sock.recv(min(1 << 20, length - len(data)))
        if not chunk:
            raise ConnectionError('connection closed before the reply ended')
        data.extend(chunk)
    return bytes(data)


def framed(packet):
    body = json.dumps(packet, ensure_ascii=False).encode('utf-8')
    return struct.pack('!Q', len(body)) + body


def read_reply(sock):
    """One framed reply's exact payload bytes."""
    return recv_exact(sock, struct.unpack('!Q', recv_exact(sock, 8))[0])


def exchange(socket_path, packet, timeout=30):
    """One request on its own connection, as every client sends it: the reply's exact payload bytes. The connect
    blocks (a full listen backlog queues the caller, as the client library's connect does)."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(socket_path))
        sock.settimeout(timeout)
        sock.sendall(framed(packet))
        return read_reply(sock)


class Background:
    """A kit function run in its own process (its own interpreter lock), so a measurement never waits on the test's
    threads. ``stop()`` closes its stdin (the ``*_until_eof`` functions end on that); ``result()`` is its answer."""
    def __init__(self, name, *args):
        code = ('import json, sys; sys.path.insert(0, sys.argv[3]); import test_claude_reader_kit as kit; '
                'print(json.dumps(getattr(kit, sys.argv[1])(*json.loads(sys.argv[2]))))')
        self.proc = subprocess.Popen([sys.executable, '-c', code, name, json.dumps([str(a) if isinstance(a, Path)
                                      else a for a in args]), str(Path(__file__).resolve().parent)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def stop(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass

    def result(self, timeout=600):
        out = self.proc.stdout.read()  # the child prints its answer and exits
        self.proc.wait(timeout)
        self.stop()
        assert self.proc.returncode == 0, out
        return json.loads(out.strip().splitlines()[-1])


def _until_eof():
    import threading
    done = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), done.set()), daemon=True).start()
    return done


def storm_until_eof(socket_path, packet, threads=32):
    """A continuing read storm until stdin closes: ``threads`` callers sending ``packet`` on fresh connections in a
    loop. Answers the replies by outcome (ok, the error's type, lost), and what the callers waited: ``max_ms``, and
    ``over_5s``, each caller's request that took 5 s or more as ``[outcome, ms]`` (a stranded one waits its holder's
    freeze out, or is lost with it)."""
    import collections
    import threading
    done, counts, lock = _until_eof(), collections.Counter(), threading.Lock()
    waited = {'max_ms': 0.0, 'over_5s': []}

    def run():
        while not done.is_set():
            started = time.monotonic()
            try:
                reply = json.loads(exchange(socket_path, packet, timeout=90))
                outcome = 'ok' if reply['ok'] else reply['error']
            except (OSError, ConnectionError, ValueError):
                outcome = 'lost'
            ms = (time.monotonic() - started) * 1000
            with lock:
                counts[outcome] += 1
                waited['max_ms'] = max(waited['max_ms'], ms)
                if ms >= 5000:
                    waited['over_5s'].append([outcome, round(ms)])
    workers = [threading.Thread(target=run, daemon=True) for _ in range(threads)]
    for worker in workers:
        worker.start()
    done.wait()
    for worker in workers:
        worker.join(120)
    return {**dict(counts), 'max_ms': round(waited['max_ms'], 1), 'over_5s': waited['over_5s']}


def write_until_eof(root, rate=200):
    """A continuing writer beside the core (a scratch stand-in for its commit load) until stdin closes: FULL-sync
    commits of one small event each, ``rate`` a second. Answers its commits and its slowest commit."""
    import sqlite3
    done = _until_eof()
    db = sqlite3.connect(Path(root) / 'host.sqlite3', timeout=5)
    db.execute('PRAGMA synchronous=FULL')
    commits, slowest, every = 0, 0.0, 1.0 / rate
    while not done.is_set():
        started = time.monotonic()
        db.execute("INSERT INTO events(sid,generation,time,kind,detail) VALUES ('',1,?,'fixture_write','{}')",
                   (time.time(),))
        db.commit()
        commits += 1
        spent = time.monotonic() - started
        slowest = max(slowest, spent)
        time.sleep(max(0.0, every - spent))
    db.close()
    return {'commits': commits, 'slowest_ms': round(slowest * 1000, 2)}


def call(socket_path, method, **params):
    reply = json.loads(exchange(socket_path, {'method': method, 'params': params}))
    if not reply['ok']:
        raise RuntimeError(f"{reply['error']}: {reply.get('message')}")
    return reply['result']


def health(socket_path):
    return call(socket_path, 'health')


def until(predicate, timeout=30.0, every=0.02, why=None):
    """Poll ``predicate`` (a fixture budget, never host policy); answer its first true value. ``why()`` names the
    state when it is not reached."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            value = predicate()
        except (OSError, RuntimeError, ValueError, KeyError):
            value = None
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError('condition not reached within the fixture budget'
                                 + (f': {why()}' if why is not None else ''))
        time.sleep(every)


_STARTED = {}  # socket path -> the host pid its start answered: stop_host's way in when health no longer answers


def serving(link):
    """A Reader whose every process serves, whose workers and door are attached to its front, and whose door (if it
    has one) has the listening socket (health.reader)."""
    link = link or {}
    door = link.get('door')
    return link.get('state') == 'serving' and (door is None or door.get('listening')) and all(
        row['state'] == 'serving' and (row['role'] == 'front' or row['attached']) for row in link.get('processes') or ())


def start_host(root, socket_path, reader='on', timeout=60.0, queries=None, door=True):
    """``claude_host.py start`` on a scratch root and socket; answers its first health once it answers (and, with the
    Reader on, once every Reader process serves). ``queries`` is the Reader's number of query processes
    (``CLAUDE_HOST_READER_QUERIES``); ``door=False`` starts the Reader without its door (``CLAUDE_HOST_READER_DOOR``:
    the core accepts every connection itself)."""
    argv = [sys.executable, str(CLAUDE_HOST), '--socket-path', str(socket_path), '--state-root', str(root)]
    if reader is not None:
        argv += ['--_reader', reader]
    env = dict(os.environ)
    env.pop('CLAUDE_HOST_READER_QUERIES', None)
    env.pop('CLAUDE_HOST_READER_DOOR', None)
    if queries is not None:
        env['CLAUDE_HOST_READER_QUERIES'] = str(queries)
    if not door:
        env['CLAUDE_HOST_READER_DOOR'] = 'off'
    started = subprocess.run(argv + ['start'], capture_output=True, text=True, timeout=timeout, env=env)
    assert started.returncode == 0, started.stderr
    pid = json.loads(started.stdout)['host_pid']
    _STARTED[str(socket_path)] = pid

    def ready():
        answer = health(socket_path)
        if answer['host_pid'] != pid:
            return None
        if reader == 'on' and not serving(answer.get('reader')):
            return None
        return answer
    return until(ready, timeout)


def reader_pids(link):
    """Every Reader process's pid in one health.reader: the front first, then each worker (query, then bulk)."""
    link = link or {}
    return [row['pid'] for row in link.get('processes') or () if row.get('pid')] or (
        [link['pid']] if link.get('pid') else [])


def alive(pid):
    """A process that exists and is not a zombie."""
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat[stat.rfind(')') + 2:].split()[0] != 'Z'


def comm(pid):
    return Path(f'/proc/{pid}/comm').read_text().strip()


def parent(pid):
    stat = Path(f'/proc/{pid}/stat').read_text()
    return int(stat[stat.rfind(')') + 2:].split()[1])


def descriptors(pid):
    """``{fd: target}`` from /proc: what the process holds open now."""
    found = {}
    for name in os.listdir(f'/proc/{pid}/fd'):
        try:
            found[int(name)] = os.readlink(f'/proc/{pid}/fd/{name}')
        except OSError:
            pass
    return found


def descendants(pid):
    """Every live process under ``pid`` by its /proc parent chain (exact pids, never a pattern), read before a stop:
    a start runs its host in a session of its own, so nothing but these pids reaches its fork parent and Readers."""
    children = {}
    for name in os.listdir('/proc'):
        if name.isdigit():
            try:
                children.setdefault(parent(int(name)), []).append(int(name))
            except (OSError, IndexError, ValueError):
                pass
    found, todo = [], [pid]
    while todo:
        for child in children.get(todo.pop(), ()):
            found.append(child)
            todo.append(child)
    return found


def _signal(pids, number):
    for pid in pids:
        try:
            os.kill(pid, number)
        except OSError:
            pass


def stop_host(socket_path, timeout=30.0, pid=None):
    """SIGTERM the exact core its health names (a warm stop: drain, then os._exit) and wait for the core, its fork
    parent and every Reader process to be gone. Answers the pids it stopped. ``pid``: the core's own, for a core a test
    started itself (not by ``start_host``), so it is stopped even when its health does not answer. A warm stop that has
    not ended them within ``timeout`` is finished with SIGKILL on those exact pids and the core's /proc descendants,
    then reported as a failure: a scratch host never outlives its test."""
    try:
        answer = health(socket_path)
    except (OSError, RuntimeError, ValueError):
        pid = _STARTED.pop(str(socket_path), None) or pid  # a host whose health fails is still stopped, by its pid
        if not (pid and alive(pid)):
            return []
        pids = [pid]
    else:
        _STARTED.pop(str(socket_path), None)
        link = answer.get('reader') or {}
        pids = [answer['host_pid'], link.get('fork_parent_pid'), *reader_pids(link)]
        pids = [pid for pid in pids if pid]
    family = [*pids, *(child for child in descendants(pids[0]) if child not in pids)]
    _signal(family[1:], signal.SIGCONT)  # a Reader process a case left frozen still ends on the core's end-of-file
    os.kill(pids[0], signal.SIGTERM)
    try:
        until(lambda: not any(alive(pid) for pid in pids), timeout)
    except AssertionError:
        left = [pid for pid in family if alive(pid)]
        _signal(left, signal.SIGKILL)
        until(lambda: not any(alive(pid) for pid in left), 10)
        raise AssertionError(f'the warm stop left {left} running after {timeout} s; killed them') from None
    return pids


def seed_events(root, count, detail_bytes=0, kind='fixture_event', sid=''):
    """A scratch store (created by the Store itself, no host running) with ``count`` plain events in one transaction;
    ``detail_bytes`` pads each detail, so a replay page is megabytes."""
    import sqlite3
    from claude_headless.store import Store
    Store(root).db.close()
    db = sqlite3.connect(Path(root) / 'host.sqlite3')
    detail = json.dumps({'pad': 'x' * detail_bytes})
    db.executemany('INSERT INTO events(sid,generation,time,kind,detail) VALUES (?,?,?,?,?)',
                   ((sid, 1, 1800000000.0 + n, kind, detail) for n in range(count)))
    db.commit()
    db.close()


def wal_state(root):
    """The write-ahead log's bytes, and from one passive checkpoint its frames against frames checkpointed."""
    import sqlite3
    db = sqlite3.connect(Path(root) / 'host.sqlite3', timeout=5)
    try:
        busy, frames, done = db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
    finally:
        db.close()
    try:
        size = os.stat(Path(root) / 'host.sqlite3-wal').st_size
    except FileNotFoundError:
        size = 0
    return {'wal_bytes': size, 'frames': frames, 'checkpointed': done, 'busy': busy}


def probe_core(socket_path, seconds, every=0.05):
    """The core's own answer time while something else happens: ``health`` (a core verb, standing in for B1 and B2's
    callbacks and Sends) every ``every`` seconds for ``seconds``; percentiles in ms. A probe whose connection was lost
    (one a stopped door held) is counted in ``lost``, never timed."""
    samples, lost = [], 0
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        started = time.monotonic()
        try:
            exchange(socket_path, {'method': 'health', 'params': {}}, timeout=30)
        except (OSError, ConnectionError, ValueError):
            lost += 1
        else:
            samples.append((time.monotonic() - started) * 1000)
        time.sleep(every)
    samples.sort()
    pick = lambda q: round(samples[min(len(samples) - 1, int(q * len(samples)))], 2) if samples else None
    return {'n': len(samples), 'p50_ms': pick(.5), 'p99_ms': pick(.99), 'max_ms': pick(1.0), 'lost': lost}


def loop_lag(socket_path):
    """The core's longest single step in the last 60 s (its own measurement: health.load), standing in for B6."""
    return health(socket_path)['load']['loop_lag_ms_max_60s']


# The failure cases of B10, as functions line F's rig calls against a running scratch host (ruling 36). Each acts only
# on the exact pids that host's health names, and answers what it did, its name first ('case'). "The Reader" is every
# Reader process (its front, each query process, the bulk one: §6 as amended), stopped or frozen together; the door
# (DECISION [ap:QEPPTB]) has its own two cases, which a scratch run's CLAUDE_KIT_B10=door puts in the stopped and
# frozen phases' place (the rig's b10 calls case_stopped and case_frozen: line B leg 5's one run of the door cases).
KIT_B10 = 'CLAUDE_KIT_B10'


def _reader_only(link):
    """The Reader's own processes, the door left out (it has its own cases)."""
    link = link or {}
    pids = [row['pid'] for row in link.get('processes') or () if row.get('pid') and row.get('role') != 'door']
    return pids or ([link['pid']] if link.get('pid') else [])


def case_stopped(socket_path):
    """The whole Reader killed (SIGKILL, every process at once) and restarted by the core, each process with its own
    backoff; answers once every process serves again, each worker attached to the new front. With
    ``CLAUDE_KIT_B10=door`` in the environment it is :func:`case_door_stopped`."""
    if os.environ.get(KIT_B10) == 'door':
        return case_door_stopped(socket_path)
    before = health(socket_path)['reader']
    pids = _reader_only(before)
    for pid in pids:
        os.kill(pid, signal.SIGKILL)
    killed = time.monotonic()

    def back():
        link = health(socket_path)['reader']
        return link if serving(link) and not set(_reader_only(link)) & set(pids) else None
    after = until(back, timeout=60)
    return {'case': 'stopped', 'killed_pid': before['pid'], 'new_pid': after['pid'], 'killed_pids': pids,
            'new_pids': _reader_only(after), 'back_after_s': round(time.monotonic() - killed, 3)}


def case_frozen(socket_path, seconds=60.0, during=None):
    """The whole Reader frozen (SIGSTOP, every process) for ``seconds``, then let go (SIGCONT); ``during`` runs while
    it is frozen. With ``CLAUDE_KIT_B10=door`` in the environment it is :func:`case_door_frozen`."""
    if os.environ.get(KIT_B10) == 'door':
        return case_door_frozen(socket_path, seconds, during)
    link = health(socket_path)['reader']
    pids = _reader_only(link)
    for pid in pids:
        os.kill(pid, signal.SIGSTOP)
    measured = None
    try:
        measured = during() if during is not None else time.sleep(seconds)
    finally:
        for pid in pids:
            os.kill(pid, signal.SIGCONT)
    return {'case': 'frozen', 'frozen_pid': link['pid'], 'frozen_pids': pids, 'seconds': seconds, 'during': measured}


def case_door_stopped(socket_path):
    """The door killed (SIGKILL at its exact pid) and restarted by the core with its backoff, while the core accepts
    every connection itself; answers once a new door serves with the listener, attached to the front, and how many
    connections the killed one held at that instant (``stranded``: their callers saw their connection closed)."""
    before = health(socket_path)['reader']
    door = before['door']
    os.kill(door['pid'], signal.SIGKILL)
    killed = time.monotonic()

    def back():
        link = health(socket_path)['reader']
        now = link.get('door') or {}
        return link if (now.get('state') == 'serving' and now.get('pid') != door['pid'] and now.get('listening')
                        and now.get('attached')) else None
    after = until(back, timeout=60)
    return {'case': 'door_stopped', 'killed_pid': door['pid'], 'new_pid': after['door']['pid'],
            'killed_pids': [door['pid']], 'new_pids': [after['door']['pid']],
            'back_after_s': round(time.monotonic() - killed, 3),
            'stranded': after['door']['stranded'] - door['stranded'], 'restarts': after['door']['restarts']}


def case_door_frozen(socket_path, seconds=60.0, during=None):
    """The door frozen (SIGSTOP at its exact pid) for ``seconds``, then let go (SIGCONT); ``during`` runs while it is
    frozen. The core accepts everything meanwhile; what the frozen door held at that instant (``held``) waits the
    freeze out, then goes on. Answers that, and the door's numbers on both sides of the freeze."""
    link = health(socket_path)['reader']
    door = link['door']
    os.kill(door['pid'], signal.SIGSTOP)
    measured = held = None
    try:
        measured = during() if during is not None else time.sleep(seconds)
        held = (health(socket_path)['reader'].get('door') or {}).get('held')  # stranded while it is frozen
    finally:
        os.kill(door['pid'], signal.SIGCONT)
    after = (health(socket_path)['reader'].get('door') or {})
    return {'case': 'door_frozen', 'frozen_pid': door['pid'], 'frozen_pids': [door['pid']], 'seconds': seconds,
            'during': measured, 'held_while_frozen': held,
            'door_before': {key: door.get(key) for key in ('accepted', 'to_reader', 'to_core', 'stranded')},
            'door_after': {key: after.get(key) for key in ('accepted', 'to_reader', 'to_core', 'stranded', 'held')}}


def case_query_killed(socket_path, slot=0):
    """One query process killed (SIGKILL at its exact pid) while the rest of the Reader runs: answers its pid, the
    pid that replaced it, and how long until it served again, attached to the front."""
    before = health(socket_path)['reader']
    row = next(row for row in before['processes'] if row['role'] == 'query' and row['slot'] == slot)
    os.kill(row['pid'], signal.SIGKILL)
    killed = time.monotonic()

    def back():
        link = health(socket_path)['reader']
        now = next(found for found in link['processes'] if found['role'] == 'query' and found['slot'] == slot)
        return now if now['state'] == 'serving' and now['attached'] and now['pid'] != row['pid'] else None
    after = until(back, timeout=60)
    return {'killed_pid': row['pid'], 'new_pid': after['pid'], 'back_after_s': round(time.monotonic() - killed, 3)}


def case_flooded(socket_path, packet, callers=600):
    """``callers`` requests at once, past the Reader's queue of 256: how many were answered, and how many were told
    ReaderUnavailable at once (by the Reader's busy or the core's refusal)."""
    import collections
    import threading
    counts, lock = collections.Counter(), threading.Lock()
    gate = threading.Barrier(callers)

    def one():
        gate.wait()
        try:
            reply = json.loads(exchange(socket_path, packet, timeout=120))
            outcome = 'ok' if reply['ok'] else f"{reply['error']}: {reply.get('message')}"
        except (OSError, ConnectionError, ValueError):
            outcome = 'lost'
        with lock:
            counts[outcome] += 1
    threads = [threading.Thread(target=one, daemon=True) for _ in range(callers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(180)
    return dict(counts)


def case_slow_and_abandoned(socket_path, packet, slow=16, abandoned=64):
    """``slow`` callers that send and never read a large reply (their sockets stay open: the caller closes them), and
    ``abandoned`` ones that hang up right after sending. Answers the open slow sockets."""
    held = []
    for _ in range(slow):
        sock = socket.socket(socket.AF_UNIX)
        sock.connect(str(socket_path))
        sock.sendall(framed(packet))
        held.append(sock)
    for _ in range(abandoned):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(str(socket_path))
            sock.sendall(framed(packet))
    return held


def populate(base):
    """A store with a real fixture session's events, raw frames, rows and receipts (an in-process host and the
    fixture CLI, torn down), plus an open escalation, a recovery and a quota check written through the Store.
    Answers the facts the tests ask about."""
    from test_claude_headless_host import send, setup, teardown, until as host_until
    from claude_headless.store import Store

    async def run():
        host, serving, client, row, session = await setup(base)
        mids = []
        try:
            for text in ('first question', 'second question'):
                mid, _ = await send(client, row, text)
                await host_until(lambda: (host.store.get('receipts', session.sid, mid) or {}).get('completed'))
                mids.append(mid)
        finally:
            await teardown(host, serving)
        return row, mids, session.sid
    row, mids, sid = asyncio.run(run())
    root = Path(base) / 'state'
    store = Store(root)
    try:
        generation = row['generation']
        store.put('escalations', sid, {'incident_id': 'inc-1', 'execution_id': row['execution_id'],
                                       'native_uuid': sid, 'generation': generation, 'time': 1.0,
                                       'category': 'fixture', 'handler': 'retain', 'source_cursor': None,
                                       'message_uuids': [], 'detail': {}, 'task_acceptance': 'unjudged',
                                       'escalation': None}, key='inc-1')
        store.event(sid, generation, 'incident', {'incident_id': 'inc-1', 'category': 'fixture'})
        store.put('recoveries', sid, {'recovery_id': 'rec-1', 'status': 'blocked', 'reason': 'fixture'},
                  key='rec-1')
        store.put('quota_checks', sid, {'check_id': 'q-1', 'state': 'fixture'}, key='q-1')
        frames = [item['cursor'] for item in store.replay(sid=sid, limit=500)['events'] if item['stream']]
    finally:
        store.db.close()
    return {'root': root, 'execution_id': row['execution_id'], 'sid': sid, 'generation': row['generation'],
            'mids': mids, 'frames': frames}
