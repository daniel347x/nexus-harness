"""The rig's scratch host: a ``Host`` on its own state root and socket, launching stand-in agents.

Run only by ``scripts/claude_rig/run.py`` (never by hand, never on the live root or socket), from the run's own copy
of this file. ``--host-scripts`` names the ``scripts/`` folder whose ``claude_headless`` is measured: the run's
extract of a git ref (default ``HEAD``), so the same rig measures another branch's host (R1's, line B's) unchanged.
Before the host exists it cuts every path to anything live exactly as ``scripts/conftest.py`` does for the suite: its
own socket for every ``oc_*`` lookup, private ``engine.sqlite3`` (``OC_ENGINE_DIR``), doorbell, History, inbox,
allocator, meter-wake and archive state, no Workflowy daemon, no OpenCode prompt, no live Conductor resolution, no
account selection. The host is otherwise
unchanged: the stand-ins reach it through its ordinary launch path on the channels transport (FIFO stdin, appended
stdout/stderr files), as production processes do. A tree that has line B's Reader gets its fork parent started
before ``Host(...)``, exactly as ``scripts/claude_host.py serve`` does (``--reader`` is the scratch start override).
SIGTERM is the host's own drain-and-exit, so a second start on the same root measures adoption (a warm restart).
"""
import argparse
import asyncio
import json
import os
import pwd
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE_ROOT = Path.home() / '.local/state/opencode-companion/claude-headless'


def _path_is_under(path: Path, root: Path) -> bool:
    resolved = path.expanduser().resolve()
    target = root.expanduser().resolve()
    return resolved == target or target in resolved.parents


def _live_default_engine_dir(engine_store_mod=None) -> Path:
    """Resolve the live default engine store directory independent of any scratch OC_ENGINE_DIR."""
    if engine_store_mod is not None:
        prev = os.environ.pop('OC_ENGINE_DIR', None)
        try:
            return Path(engine_store_mod.default_path()).expanduser().resolve().parent
        finally:
            if prev is not None:
                os.environ['OC_ENGINE_DIR'] = prev
    state = os.environ.get('XDG_STATE_HOME') or str(Path.home() / '.local' / 'state')
    return (Path(state).expanduser() / 'opencode-companion' / 'engine').resolve()


def _live_forbidden_roots(engine_store_mod=None) -> tuple[Path, ...]:
    """Return every resolved live state/engine directory that the scratch rig must never touch."""
    roots: list[Path] = [
        LIVE_ROOT.expanduser().resolve(),
        (Path.home() / '.local' / 'state' / 'opencode-companion').resolve(),
        (Path(pwd.getpwuid(os.getuid()).pw_dir) / '.local' / 'state' / 'opencode-companion').resolve(),
    ]
    xdg_state = os.environ.get('XDG_STATE_HOME')
    if xdg_state:
        roots.append((Path(xdg_state).expanduser() / 'opencode-companion').resolve())
    roots.append(_live_default_engine_dir(engine_store_mod))
    if engine_store_mod is not None and hasattr(engine_store_mod, '_canonical_live_path'):
        roots.append(Path(engine_store_mod._canonical_live_path()).expanduser().resolve().parent)
    return tuple(dict.fromkeys(roots))


def _assert_scratch_engine_path(path: Path, *, label: str, engine_store_mod=None) -> Path:
    """Refuse loudly if ``path`` equals or lies under LIVE_ROOT or any live engine/state directory."""
    resolved = Path(path).expanduser().resolve()
    for forbidden in _live_forbidden_roots(engine_store_mod):
        if _path_is_under(resolved, forbidden):
            raise RuntimeError(
                f'refused: {label} ({resolved}) must stay strictly under scratch and never touch live path ({forbidden})'
            )
    return resolved


def _open_scratch_engine_store(engine_path: Path):
    """Open an isolated scratch ``engine.sqlite3`` with ``create=True`` and all required Destination 2 schemas."""
    import engine.store as engine_store_mod
    from engine.alloc import schema as alloc_schema
    from engine.app import schema as app_schema
    from engine.desk import schema as desk_schema
    from engine.login import schema as login_schema
    from engine.mark import schema as mark_schema
    from engine.neon_gate import schema as neon_gate_schema
    from engine.operations import ensure as operations_ensure
    from engine.purge import schema as purge_schema
    from engine.state import schema as state_schema
    from engine.supervision import schema as supervision_schema

    resolved = _assert_scratch_engine_path(
        engine_path,
        label='scratch engine_path',
        engine_store_mod=engine_store_mod,
    )
    store = engine_store_mod.Store.open(resolved, create=True)
    try:
        state_schema.ensure(store)
        alloc_schema.ensure(store)
        supervision_schema.ensure(store)
        purge_schema.ensure(store)
        mark_schema.ensure(store)
        desk_schema.ensure(store)
        login_schema.ensure(store)
        app_schema.ensure(store)
        operations_ensure(store)
        neon_gate_schema.ensure(store)
    except BaseException:
        store.close()
        raise
    return store


def isolate(scratch, socket_path, scripts):
    """Everything live cut off before any host or oc_* module runs (mirrors scripts/conftest.py)."""
    _ = socket_path
    scratch = Path(scratch).expanduser().resolve()
    scripts = Path(scripts).expanduser().resolve()
    engine_dir = _assert_scratch_engine_path(scratch / 'engine', label='scratch engine dir')
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import engine.store as engine_store_mod

    engine_dir = _assert_scratch_engine_path(
        engine_dir,
        label='scratch engine dir',
        engine_store_mod=engine_store_mod,
    )
    engine_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.environ.update({'OC_ENGINE_DIR': str(engine_dir),
                       'OC_DOORBELL_DIR': str(scratch / 'doorbells'),
                       'OC_SEAT_POSTURE': 'off',
                       'OC_ARCHIVE_LEDGER': str(scratch / 'archive' / 'cuts.jsonl')})
    history = scratch / 'history-settings.json'
    history.write_text(json.dumps({key: str(scratch / value) for key, value in (
        ('library_dir', 'library'), ('lock_dir', 'locks'), ('archive_path', 'history/archive.sqlite3'),
        ('export_dir', 'exports'))}), encoding='utf-8')
    os.environ['OC_SESSION_HISTORY_CONFIG'] = str(history)
    for name in ('CC_CONTEXT_EXECUTION_ID', 'CC_CONTEXT_BINDING', 'OPENCODE_SESSION_ID', 'CLAUDE_PID',
                 'OC_CLAUDE_BACKEND', 'WORKFLOWY_MCP_URL'):
        os.environ.pop(name, None)
    import oc_backend
    import oc_client
    import oc_inbox_agent
    import transport_routes
    import workflowy_endpoint

    transport_routes.opencode_base = lambda **_kw: 'http://127.0.0.1:9'

    def no_prompt(*args, **kwargs):
        raise RuntimeError('the rig never prompts OpenCode')

    workflowy_endpoint.DEFAULT_OPENCODE_CONFIG = scratch / 'no-workflowy-opencode.json'
    oc_client.oc_prompt = no_prompt
    oc_inbox_agent.STATE_DIR = scratch / 'inbox-agent'
    oc_backend._quota_usage = lambda account, now: {'ok': False}


class Split:
    """The rig host's step split (``--split``; rig hosts only, never the live host): every step of the serving
    loop timed in wall time and in its thread's CPU time (``time.thread_time``), and every store commit inside it
    the same way, through a ``sqlite3.Connection`` subclass injected at connect. No host or store code is edited.
    The host's own ``os.fsync``/``os.fdatasync`` calls (the raw bytes made durable before an index row names them)
    are timed the same way: they run outside SQLite's commits, whose own sync is inside ``commit``. ``view()`` rides
    ``health`` as ``rig_split``: totals (busy = commits + host syncs + everything else; off-CPU = wall - CPU),
    steps by duration bucket and the longest steps."""
    BUCKETS = (1, 5, 20, 50, 100)  # ms upper bounds; one more bucket beyond

    def __init__(self):
        self.loop, self.active = None, False
        self.steps = self.commits = self.commits_outside = 0
        self.wall = self.cpu = self.commit_wall = self.commit_cpu = self.sync_wall = 0.0
        self.step_commit_wall = self.step_commit_cpu = self.step_sync_wall = 0.0
        self.step_commits = self.syncs = self.syncs_outside = 0
        self.by_thread = {}  # thread name -> {fsync, fdatasync, wall_s}: the core's syncs apart from R2's Syncer
        # per bucket: steps, wall, cpu, commit wall, commit cpu, host sync wall
        self.by_bucket = [[0, 0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(len(self.BUCKETS) + 1)]
        # Read steps (a step that indexed at least one native frame), for R2.13's F + c x frames: sums for the
        # least-squares fit of a step's thread CPU on its frames, and its outermost Store.batch exit timed apart.
        self.step_frames = 0
        self.step_exit_wall = self.step_exit_cpu = 0.0
        self.step_exits = 0
        self.reads = {'n': 0, 'frames': 0, 'cpu': 0.0, 'wall': 0.0, 'ff': 0.0, 'fc': 0.0, 'cc': 0.0,
                      'exit_cpu': 0.0, 'exit_wall': 0.0, 'exits': 0}
        self.frames_hist = {}
        self.longest = []

    def install(self):
        import asyncio
        import sqlite3
        from bisect import bisect_left
        perf, thread_cpu = time.perf_counter, time.thread_time
        split, handle_class = self, asyncio.events.Handle
        original = handle_class._run

        def timed(handle):
            if handle._loop is not split.loop:
                return original(handle)
            split.active, split.step_commit_wall, split.step_commit_cpu, split.step_commits = True, 0.0, 0.0, 0
            split.step_sync_wall = split.step_exit_wall = split.step_exit_cpu = 0.0
            split.step_frames = split.step_exits = 0
            wall, cpu = perf(), thread_cpu()
            try:
                return original(handle)
            finally:
                wall, cpu = perf() - wall, thread_cpu() - cpu
                split.active = False
                split.steps += 1
                split.wall += wall
                split.cpu += cpu
                entry = split.by_bucket[bisect_left(split.BUCKETS, wall * 1000)]
                for index, value in enumerate((1, wall, cpu, split.step_commit_wall, split.step_commit_cpu,
                                               split.step_sync_wall)):
                    entry[index] += value
                if split.step_frames:
                    frames, reads = split.step_frames, split.reads
                    for key, value in (('n', 1), ('frames', frames), ('cpu', cpu), ('wall', wall),
                                       ('ff', frames * frames), ('fc', frames * cpu), ('cc', cpu * cpu),
                                       ('exit_cpu', split.step_exit_cpu), ('exit_wall', split.step_exit_wall),
                                       ('exits', split.step_exits)):
                        reads[key] += value
                    band = next(b for b in (1, 2, 5, 10, 20, 50, 10 ** 9) if frames <= b)
                    split.frames_hist[band] = split.frames_hist.get(band, 0) + 1
                if wall >= .02:
                    split.longest.append((round(wall * 1000, 3), round(cpu * 1000, 3),
                                          round(split.step_commit_wall * 1000, 3),
                                          round(split.step_commit_cpu * 1000, 3), split.step_commits,
                                          round(split.step_sync_wall * 1000, 3)))
                    split.longest = sorted(split.longest, reverse=True)[:20]
        handle_class._run = timed

        class TimedConnection(sqlite3.Connection):
            def commit(self):
                wall, cpu = perf(), thread_cpu()
                try:
                    return super().commit()
                finally:
                    wall, cpu = perf() - wall, thread_cpu() - cpu
                    split.commit_wall += wall
                    split.commit_cpu += cpu
                    split.commits += 1
                    if split.active:
                        split.step_commit_wall += wall
                        split.step_commit_cpu += cpu
                        split.step_commits += 1
                    else:
                        split.commits_outside += 1
        connect = sqlite3.connect

        def timed_connect(*args, **kwargs):
            kwargs.setdefault('factory', TimedConnection)
            return connect(*args, **kwargs)
        sqlite3.connect = timed_connect

        import threading

        def timed_sync(real, name):
            def sync(fd):
                wall = perf()
                try:
                    return real(fd)
                finally:
                    wall = perf() - wall
                    entry = split.by_thread.setdefault(threading.current_thread().name,
                                                       {'fsync': 0, 'fdatasync': 0, 'wall_s': 0.0})
                    entry[name] += 1
                    entry['wall_s'] += wall
                    split.sync_wall += wall
                    split.syncs += 1
                    if split.active:
                        split.step_sync_wall += wall
                    else:
                        split.syncs_outside += 1
            return sync
        os.fsync, os.fdatasync = timed_sync(os.fsync, 'fsync'), timed_sync(os.fdatasync, 'fdatasync')

    def instrument_store(self, store_class):
        """Count the native frames each step indexes (``Store.event``) and time each outermost ``Store.batch``
        exit (the session records encoded and written, the commit, the cache decoded again): R2.13's F."""
        import contextlib
        perf, thread_cpu, split = time.perf_counter, time.thread_time, self
        real_event, real_batch = store_class.event, store_class.batch

        def event(store, sid, generation, kind, *args, **kwargs):
            if kind == 'native_frame' and split.active:
                split.step_frames += 1
            return real_event(store, sid, generation, kind, *args, **kwargs)

        @contextlib.contextmanager
        def batch(store, *args, **kwargs):
            outermost = not store.depth
            manager = real_batch(store, *args, **kwargs)
            value = manager.__enter__()
            try:
                yield value
            except BaseException:
                if not manager.__exit__(*sys.exc_info()):
                    raise
            else:
                wall, cpu = perf(), thread_cpu()
                manager.__exit__(None, None, None)
                if outermost and split.active:
                    split.step_exit_wall += perf() - wall
                    split.step_exit_cpu += thread_cpu() - cpu
                    split.step_exits += 1
        store_class.event, store_class.batch = event, batch

    def view(self):
        def ms(value):
            return round(value * 1000, 3)
        return {'steps': self.steps, 'wall_ms': ms(self.wall), 'cpu_ms': ms(self.cpu), 'commits': self.commits,
                'commits_outside_steps': self.commits_outside, 'commit_wall_ms': ms(self.commit_wall),
                'commit_cpu_ms': ms(self.commit_cpu), 'syncs': self.syncs, 'syncs_outside_steps': self.syncs_outside,
                'sync_wall_ms': ms(self.sync_wall), 'buckets_ms': list(self.BUCKETS),
                'by_bucket': [{'steps': n, 'wall_ms': ms(w), 'cpu_ms': ms(c), 'commit_wall_ms': ms(cw),
                               'commit_cpu_ms': ms(cc), 'sync_wall_ms': ms(sw)} for n, w, c, cw, cc, sw in self.by_bucket],
                'longest': [{'wall_ms': w, 'cpu_ms': c, 'commit_wall_ms': cw, 'commit_cpu_ms': cc, 'commits': n,
                             'sync_wall_ms': sw} for w, c, cw, cc, n, sw in self.longest],
                'reads': {key: (round(value, 6) if isinstance(value, float) else value)
                          for key, value in self.reads.items()},
                'frames_per_read': {str(band): count for band, count in sorted(self.frames_hist.items())},
                'syncs_by_thread': {name: dict(entry, wall_s=round(entry['wall_s'], 6))
                                    for name, entry in self.by_thread.items()}}


def exact_cut(host, path):
    """``powercut``'s exact cut (R2's crash proof, [ap:4TPQTC]): on SIGUSR1 a thread freezes R2's Syncer (``hold``
    set, ``checkpoint_lock`` taken: no channel sync, log round or checkpoint completes), waits until no cycle runs,
    writes its ``durable`` map to ``path`` and kills this process at once, so nothing is synced between the map and
    the kill. Only for a host whose ``syncer`` runs (group mode); R2's files are not touched."""
    import signal
    import threading
    syncer = getattr(host, 'syncer', None)
    if syncer is None:
        return False

    def freeze():
        started = time.monotonic()
        syncer.hold.set()
        locked = syncer.checkpoint_lock.acquire(timeout=10)
        while syncer.in_cycle and time.monotonic() - started < 10:
            time.sleep(.001)
        record = {'durable': syncer._durable(), 'checkpoint_lock': locked, 'in_cycle': syncer.in_cycle,
                  'frozen_ms': round((time.monotonic() - started) * 1000, 3), 'at': time.time()}
        temporary = Path(str(path) + '.tmp')
        temporary.write_text(json.dumps(record))
        os.replace(temporary, path)
        os.kill(os.getpid(), signal.SIGKILL)

    signal.signal(signal.SIGUSR1, lambda signum, frame: threading.Thread(target=freeze, daemon=True).start())
    return True


# @beacon[
#   id=opc@rig.GcPauses,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The rig host's garbage-collection recorder (gc.callbacks, the core's own process only, installed after the Reader's fork parent is forked): collections and milliseconds by generation and the last 256 collections of 20 ms or more with their end time, as the health part rig_gc, so a long step on the core can be told apart from a stop-the-world collection inside it.,
# ]
class GcPauses:
    """Every garbage collection in this process (``gc.callbacks``), as the health part ``rig_gc``: collections and
    milliseconds by generation, and the last 256 collections of ``LONG_MS`` or more (``at`` their end, wall clock, as
    a slow step's ``at`` is), so the rig can say whether a long step on the core held a collection. A collection stops
    every Python thread whichever thread starts it, so all of them count."""

    LONG_MS = 20.0

    def __init__(self):
        import collections
        self.began = None
        self.count, self.ms = [0, 0, 0], [0.0, 0.0, 0.0]
        self.long = collections.deque(maxlen=256)

    def callback(self, phase, info):
        if phase == 'start':
            self.began = time.perf_counter()
            return
        if self.began is None:
            return
        ms, self.began = (time.perf_counter() - self.began) * 1000, None
        generation = min(2, max(0, int(info.get('generation') or 0)))
        self.count[generation] += 1
        self.ms[generation] += ms
        if ms >= self.LONG_MS:
            self.long.append({'at': round(time.time(), 3), 'ms': round(ms, 3), 'generation': generation,
                              'collected': info.get('collected')})

    def install(self):
        import gc
        gc.callbacks.append(self.callback)
        return self

    def view(self):
        import gc
        return {'collections': list(self.count), 'ms': [round(value, 1) for value in self.ms], 'long': list(self.long),
                'long_ms': self.LONG_MS, 'thresholds': list(gc.get_threshold()), 'frozen': gc.get_freeze_count()}


# @beacon[
#   id=opc@rig.ReaderProfile,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The rig's profile of line B's Reader (clarifications 122, 131), inside every Reader process (reader._reader_main, the front, and reader._worker_main, each query and bulk process, wrapped before the fork parent is forked): every request by call kind with its wall and thread CPU (and, where a request queued in this process, its queue wait), the wall inside SQLite calls (statements and every row fetched), JSON decoding and the reply's encoding, and the rows read; cumulative, one file per process (by pid, with its role) written once a second, so the rig merges the workers' tables per phase. No host code is edited.,
# ]
class ReaderProfile:
    """Line B's Reader profiled from inside its own processes (``--profile-reader PATH``; clarifications 122, 131).
    Before the fork parent is forked, ``arm`` wraps the Reader's entries: ``reader._reader_main`` (the front, role
    ``front``) and, on a host with line B's query processes, ``reader._worker_main`` (each query and bulk process, role
    ``worker``), so only Reader processes are instrumented; in each, before its loop starts, it wraps the request
    (``_Job.run``), the read connections
    (``_connect``: a cursor that times every statement and every row fetched), ``json.loads`` and the reply's encoding
    (``reply_bytes``). Per call kind it sums, over every request: the time queued since the hand-off, wall and the
    thread's own CPU, the wall inside SQLite calls (the statement's work plus the wait to take the interpreter lock
    back after it), JSON decoding, the reply's encoding, and rows. Wall minus CPU is time the thread waited: for the
    interpreter lock, or for I/O. Every second the sums go to PATH (written whole, then renamed) with the
    interpreter's switch interval and each thread's name and native id, each process to its own file
    (``reader-profile.PID.json`` beside PATH, with its role), so the rig merges the workers' tables and keeps the
    front's beside them. A worker's request never queued in it (the front holds the queue): its queue wait is not
    counted there. The overhead is two clock reads per statement and per row, and the profile's own lock."""

    def __init__(self, path):
        import threading
        self.path, self.lock, self.local = str(path), threading.Lock(), threading.local()
        self.kinds, self.started = {}, time.time()

    def arm(self, reader):
        def wrap(name, role):
            original = getattr(reader, name)

            def profiled(first, config):
                self.install(reader, role)
                return original(first, config)
            setattr(reader, name, profiled)
        wrap('_reader_main', 'front')
        if hasattr(reader, '_worker_main'):  # line B leg 3: the query and bulk processes
            wrap('_worker_main', 'worker')

    def install(self, reader, role='front'):
        import sqlite3
        import threading
        from urllib.parse import quote  # here, before the Reader refuses every import from disk
        clock, cpu, profile = time.perf_counter, time.thread_time, self
        self.role = role
        base = Path(self.path)
        self.path = str(base.with_name(f'{base.stem}.{os.getpid()}{base.suffix}'))  # this process's own file
        raw_loads = json.loads
        self.raw_loads = raw_loads

        def acc():
            found = getattr(profile.local, 'acc', None)
            return found if found is not None else profile._fresh()

        class TimedCursor(sqlite3.Cursor):
            def execute(self, *args, **kwargs):
                began = clock()
                try:
                    return super().execute(*args, **kwargs)
                finally:
                    acc()['sqlite'] += clock() - began

            def fetchone(self):
                began = clock()
                row = super().fetchone()
                spot = acc()
                spot['sqlite'] += clock() - began
                spot['rows'] += row is not None
                return row

            def fetchmany(self, *args, **kwargs):
                began = clock()
                rows = super().fetchmany(*args, **kwargs)
                spot = acc()
                spot['sqlite'] += clock() - began
                spot['rows'] += len(rows)
                return rows

            def fetchall(self):
                began = clock()
                rows = super().fetchall()
                spot = acc()
                spot['sqlite'] += clock() - began
                spot['rows'] += len(rows)
                return rows

            def __next__(self):
                began = clock()
                try:
                    row = super().__next__()
                finally:
                    acc()['sqlite'] += clock() - began
                acc()['rows'] += 1
                return row

        class TimedConnection(sqlite3.Connection):
            def cursor(self, factory=TimedCursor):
                return super().cursor(factory)

            def execute(self, *args, **kwargs):  # Connection.execute's C body makes a plain cursor: ours times it
                return self.cursor().execute(*args, **kwargs)

        def connect(root, path=None):  # reader._connect's own body, on the timed connection class
            path = quote(str(path or Path(root) / 'host.sqlite3'))
            db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, autocommit=True, timeout=reader.READ_BUSY_TIMEOUT,
                                 check_same_thread=False, factory=TimedConnection)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA query_only=1')
            return db
        reader._connect = connect

        def loads(*args, **kwargs):
            began = clock()
            try:
                return raw_loads(*args, **kwargs)
            finally:
                spot = getattr(profile.local, 'acc', None)
                if spot is not None:
                    spot['decode'] += clock() - began
        json.loads = loads

        encode = reader.reply_bytes

        def reply_bytes(response):
            began, began_cpu = clock(), cpu()
            try:
                return encode(response)
            finally:
                spot = getattr(profile.local, 'acc', None)
                if spot is not None:
                    spot['encode'] += clock() - began
                    spot['encode_cpu'] += cpu() - began_cpu
        reader.reply_bytes = reply_bytes

        run = reader._Job.run

        def job_run(job, reads):
            kind = profile.kind_of(job.conn)
            arrived = getattr(job.conn, 'arrived', None)  # a worker's request queued in the front, never here
            queued = max(0.0, time.monotonic() - arrived) if arrived is not None else 0.0
            spot = profile.local.acc = profile._fresh()
            began, began_cpu = clock(), cpu()
            try:
                return run(job, reads)
            finally:
                spot['wall'], spot['cpu'] = clock() - began, cpu() - began_cpu
                spot['queued'] = queued
                profile.local.acc = None
                profile.add(kind, spot)
        reader._Job.run = job_run
        threading.Thread(target=self.writer, name='rig-profile', daemon=True).start()

    @staticmethod
    def _fresh():
        return {'sqlite': 0.0, 'rows': 0, 'decode': 0.0, 'encode': 0.0, 'encode_cpu': 0.0}

    def kind_of(self, conn):
        """The call kind: the verb, a v1 ``list`` by its selection, an ``inventory`` by its key."""
        try:
            packet = self.raw_loads(conn.text).get('packet') or {}
        except (ValueError, AttributeError, TypeError):
            packet = {}
        method = getattr(conn, 'method', None) or packet.get('method') or '?'  # a worker's request: the packet's
        if method not in ('list', 'inventory'):
            return method
        params = packet.get('params') or {}
        if method == 'inventory':
            return f"inventory:{params.get('by')}"
        for key in ('live', 'role', 'programs', 'execution_ids', 'socket', 'window_days', 'all'):
            if params.get(key) not in (None, False):
                return f'list:{key}'
        return 'list:default'

    def add(self, kind, spot):
        with self.lock:
            sums = self.kinds.setdefault(kind, {'n': 0, 'wall': 0.0, 'cpu': 0.0, 'queued': 0.0, 'sqlite': 0.0,
                                                'decode': 0.0, 'encode': 0.0, 'encode_cpu': 0.0, 'rows': 0,
                                                'wall_max': 0.0})
            sums['n'] += 1
            for key in ('wall', 'cpu', 'queued', 'sqlite', 'decode', 'encode', 'encode_cpu', 'rows'):
                sums[key] += spot[key]
            sums['wall_max'] = max(sums['wall_max'], spot['wall'])

    def writer(self):
        import sys
        import threading
        while True:
            time.sleep(1.0)
            with self.lock:
                kinds = {kind: dict(sums) for kind, sums in self.kinds.items()}
            body = {'pid': os.getpid(), 'role': self.role, 'at': time.time(), 'switch_interval': sys.getswitchinterval(),
                    'kinds': kinds,
                    'threads': {thread.name: thread.native_id for thread in threading.enumerate()}}
            try:
                with open(self.path + '.tmp', 'w') as out:
                    json.dump(body, out)
                os.replace(self.path + '.tmp', self.path)
            except OSError:
                pass


class SplitPart:
    """K0's serve part: time only the serving loop."""

    def __init__(self, split):
        self.split = split

    async def start(self):
        import asyncio
        self.split.loop = asyncio.get_running_loop()

    async def stop(self):
        self.split.loop = None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-root', required=True)
    parser.add_argument('--socket-path', required=True)
    parser.add_argument('--reports', required=True)
    parser.add_argument('--host-scripts', required=True)
    parser.add_argument('--reader', choices=('on', 'off'), default=None)
    parser.add_argument('--sync', choices=('inline', 'group'), default=None,
                        help="R2's sync mode for this scratch host (a tree without R2's syncer ignores it)")
    parser.add_argument('--split', action='store_true', help='time every step and every commit (rig_split)')
    parser.add_argument('--freeze-file', default=None,
                        help="powercut: on SIGUSR1 freeze R2's Syncer, write its durable map here, die (exact_cut)")
    parser.add_argument('--boot-id', default=None,
                        help="powercut's restart: the boot id R2's Syncer sees, so the imitated machine crash reads "
                             "as a new boot (R2.6); a tree without the Syncer ignores it")
    parser.add_argument('--profile-reader', default=None,
                        help="the Reader's own profile, written to this file once a second (ReaderProfile)")
    parser.add_argument('--frame-rate', default='15')
    parser.add_argument('--hook-every', default='5')
    parser.add_argument('--permission-every', default='10')
    args = parser.parse_args(argv)
    root, socket_path = Path(args.state_root).resolve(), Path(args.socket_path)
    if root == LIVE_ROOT.resolve() or LIVE_ROOT.resolve() in root.parents or socket_path.name == 'host.sock' and \
            socket_path.parent.name.startswith('cc-'):
        raise SystemExit('refused: the rig runs on a scratch root and socket, never the live host')
    engine_path = (root.parent / 'engine' / 'engine.sqlite3').resolve()
    try:
        _assert_scratch_engine_path(engine_path, label='scratch engine_path')
        isolate(root.parent, socket_path, Path(args.host_scripts).resolve())
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    import engine.store as engine_store_mod
    try:
        engine_path = _assert_scratch_engine_path(
            engine_path,
            label='scratch engine_path',
            engine_store_mod=engine_store_mod,
        )
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    split = Split() if args.split else None
    if split is not None:
        split.install()  # before the store's connection exists
    if args.sync:
        print(json.dumps({'rig_host': 'sync', 'mode': None, 'why': 'syncer is retired in Destination 2'}), flush=True)
    from claude_headless.host import Host
    from claude_headless.store import Store, private_file
    if split is not None:
        split.instrument_store(Store)

    agent_env = {key: value for key, value in os.environ.items() if key in ('PATH', 'LANG', 'LC_ALL', 'TMPDIR', 'HOME')}
    agent_env.update(RIG_REPORT_DIR=args.reports, RIG_FRAME_RATE=args.frame_rate, RIG_HOOK_EVERY=args.hook_every,
                     RIG_PERMISSION_EVERY=args.permission_every)

    def builder(run_dir, **kwargs):
        write = kwargs.get('write') or private_file
        for name in ('settings.json', 'mcp.json', 'prompt.md'):
            write(run_dir / name, b'rig')
        return {'argv': [sys.executable, '-I', '-S', str(HERE / 'agent.py'), '--run-dir', str(run_dir)],
                'env': dict(agent_env), 'safe': {'rig': True}}

    engine_store = _open_scratch_engine_store(engine_path)
    host = None
    try:
        pauses = GcPauses().install()
        started = time.monotonic()
        host = Host(root, socket_path, engine_store=engine_store, launch_builder=builder)
        if getattr(host, 'health_parts', None) is not None:  # K0's hook; a tree before K0 reports no rig_gc
            host.health_parts.append(lambda: {'rig_gc': pauses.view()})
        if split is not None:
            host.health_parts.append(lambda: {'rig_split': split.view()})
            host.serve_parts.insert(0, SplitPart(split))
        if args.freeze_file:
            print(json.dumps({'rig_host': 'exact_cut', 'armed': exact_cut(host, args.freeze_file)}), flush=True)
        print(json.dumps({'rig_host': 'constructed', 'pid': os.getpid(), 'seconds': round(time.monotonic() - started, 3),
                          'startup': getattr(host, 'startup', None)}), flush=True)
        asyncio.run(host.serve())
    finally:
        if host is not None and hasattr(host, 'close_stores'):
            host.close_stores()
        engine_store.close()


if __name__ == '__main__':
    main()
