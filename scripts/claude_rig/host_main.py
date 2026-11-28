"""The rig's scratch host: a ``Host`` on its own state root and socket, launching stand-in agents.

Run only by ``scripts/claude_rig/run.py`` (never by hand, never on the live root or socket), from the run's own copy
of this file. ``--host-scripts`` names the ``scripts/`` folder whose ``claude_headless`` is measured: the run's
extract of a git ref (default ``HEAD``), so the same rig measures another branch's host (R1's, line B's) unchanged.
Before the host exists it cuts every path to anything live exactly as ``scripts/conftest.py`` does for the suite: its
own socket for every ``oc_*`` lookup, private doorbell, History, inbox, allocator, meter-wake and archive state, no
Workflowy daemon, no OpenCode prompt, no live Conductor resolution, no account selection. The host is otherwise
unchanged: the stand-ins reach it through its ordinary launch path on the channels transport (FIFO stdin, appended
stdout/stderr files), as production processes do. A tree that has line B's Reader gets its fork parent started
before ``Host(...)``, exactly as ``scripts/claude_host.py serve`` does (``--reader`` is the scratch start override).
SIGTERM is the host's own drain-and-exit, so a second start on the same root measures adoption (a warm restart).
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE_ROOT = Path.home() / '.local/state/opencode-companion/claude-headless'


def isolate(scratch, socket_path, scripts):
    """Everything live cut off before any host or oc_* module runs (mirrors scripts/conftest.py)."""
    os.environ.update({'OC_CLAUDE_HOST_SOCKET': str(socket_path), 'OC_DOORBELL_DIR': str(scratch / 'doorbells'),
                       'OC_STREAM_NATIVE_ROOT': str(scratch / 'stream-native'), 'OC_SEAT_POSTURE': 'off',
                       'OC_ARCHIVE_LEDGER': str(scratch / 'archive' / 'cuts.jsonl'),
                       'OPENCODE_BASE': 'http://127.0.0.1:9'})
    history = scratch / 'history-settings.json'
    history.write_text(json.dumps({key: str(scratch / value) for key, value in (
        ('library_dir', 'library'), ('lock_dir', 'locks'), ('archive_path', 'history/archive.sqlite3'),
        ('export_dir', 'exports'))}), encoding='utf-8')
    os.environ['OC_SESSION_HISTORY_CONFIG'] = str(history)
    for name in ('CC_CONTEXT_EXECUTION_ID', 'CC_CONTEXT_BINDING', 'OPENCODE_SESSION_ID', 'CLAUDE_PID',
                 'OC_CLAUDE_BACKEND', 'WORKFLOWY_MCP_URL'):
        os.environ.pop(name, None)
    sys.path.insert(0, str(scripts))
    import oc_allocator_agent
    import oc_backend
    import oc_client
    import oc_common
    import oc_inbox_agent
    import oc_usage_wake
    import oc_view
    from claude_headless import observer_recovery

    def no_daemon():
        raise RuntimeError('the rig never reaches the live Workflowy daemon')

    def no_prompt(*args, **kwargs):
        raise RuntimeError('the rig never prompts OpenCode')

    async def no_conductor(program):
        raise RuntimeError('the rig never resolves a live Conductor')
    oc_common._mcp_url = oc_view._mcp_url = no_daemon
    oc_client.oc_prompt = no_prompt
    observer_recovery.resolve_current_conductor = no_conductor
    oc_allocator_agent.STATE_DIR = scratch / 'allocator-agent'
    oc_inbox_agent.STATE_DIR = scratch / 'inbox-agent'
    oc_usage_wake.WAKE_DIR = scratch / 'meter-wake'
    oc_usage_wake._SPAWN = lambda *args, **kwargs: None
    oc_backend.selected_account = lambda: dict(oc_backend.DEFAULT_ACCOUNT)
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
    parser.add_argument('--rows', choices=('inline', 'file'), default=None,
                        help="R1's rows mode for this scratch host (a tree without R1's projector ignores it)")
    parser.add_argument('--sync', choices=('inline', 'group'), default=None,
                        help="R2's sync mode for this scratch host (a tree without R2's syncer ignores it)")
    parser.add_argument('--split', action='store_true', help='time every step and every commit (rig_split)')
    parser.add_argument('--freeze-file', default=None,
                        help="powercut: on SIGUSR1 freeze R2's Syncer, write its durable map here, die (exact_cut)")
    parser.add_argument('--boot-id', default=None,
                        help="powercut's restart: the boot id R2's Syncer sees, so the imitated machine crash reads "
                             "as a new boot (R2.6); a tree without the Syncer ignores it")
    parser.add_argument('--frame-rate', default='15')
    parser.add_argument('--hook-every', default='5')
    parser.add_argument('--permission-every', default='10')
    args = parser.parse_args(argv)
    root, socket_path = Path(args.state_root).resolve(), Path(args.socket_path)
    if root == LIVE_ROOT.resolve() or LIVE_ROOT.resolve() in root.parents or socket_path.name == 'host.sock' and \
            socket_path.parent.name.startswith('cc-'):
        raise SystemExit('refused: the rig runs on a scratch root and socket, never the live host')
    isolate(root.parent, socket_path, Path(args.host_scripts).resolve())
    split = Split() if args.split else None
    if split is not None:
        split.install()  # before the store's connection exists
    if args.rows:
        # R1.2: a scratch host's rows mode; the environment form covers a host built with a test launch builder.
        os.environ['CLAUDE_HOST_ROWS'] = args.rows
        import importlib.util
        if importlib.util.find_spec('claude_headless.projector') is not None:
            from claude_headless import projector
            projector.start_override(args.rows)
            print(json.dumps({'rig_host': 'rows', 'mode': args.rows}), flush=True)
        else:
            print(json.dumps({'rig_host': 'rows', 'mode': None, 'why': 'this tree has no projector'}), flush=True)
    if args.sync:
        # R2.2: a scratch host's sync mode, through syncer.start_override and the environment form.
        os.environ['CLAUDE_HOST_SYNC'] = args.sync
        import importlib.util
        if importlib.util.find_spec('claude_headless.syncer') is not None:
            from claude_headless import syncer
            syncer.start_override(args.sync)
            if args.boot_id and hasattr(syncer, '_boot_id'):
                syncer._boot_id = lambda: args.boot_id  # this process only: the imitated power cut is a new boot
            print(json.dumps({'rig_host': 'sync', 'mode': args.sync, 'boot_id': args.boot_id}), flush=True)
        else:
            print(json.dumps({'rig_host': 'sync', 'mode': None, 'why': 'this tree has no syncer'}), flush=True)
    from claude_headless import reader
    from claude_headless.host import Host
    from claude_headless.store import Store, private_file
    if split is not None:
        split.instrument_store(Store)

    async def auth():
        return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}

    agent_env = {key: value for key, value in os.environ.items() if key in ('PATH', 'LANG', 'LC_ALL', 'TMPDIR', 'HOME')}
    agent_env.update(RIG_REPORT_DIR=args.reports, RIG_FRAME_RATE=args.frame_rate, RIG_HOOK_EVERY=args.hook_every,
                     RIG_PERMISSION_EVERY=args.permission_every)

    def builder(run_dir, **kwargs):
        for name in ('settings.json', 'mcp.json', 'prompt.md'):
            private_file(run_dir / name, b'rig')
        return {'argv': [sys.executable, '-I', '-S', str(HERE / 'agent.py'), '--run-dir', str(run_dir)],
                'env': dict(agent_env), 'safe': {'rig': True}}

    # Line B's Reader ([ap:BQKQDF] item 36): its fork parent is forked here, before Host(...), exactly as
    # scripts/claude_host.py serve does, and with it R1's Projector, a second child of the same fork parent
    # (R1.4, R1.10); a tree without it (K0, today's host) runs with neither.
    if getattr(reader, 'fork_parent', None) is not None:
        try:
            print(json.dumps({'rig_host': 'fork_parent', 'mode': args.reader,
                              'pid': reader.fork_parent(host_lock_fd=None, mode=args.reader)}), flush=True)
        except (OSError, RuntimeError) as error:
            print(json.dumps({'rig_host': 'no_reader', 'error': f'{type(error).__name__}: {error}'}), flush=True)
    pauses = GcPauses().install()  # after the fork parent: the core's own collections, not its children's
    started = time.monotonic()
    host = Host(root, socket_path, launch_builder=builder, auth_check=auth,
                stdio_proof={'ok': True, 'reason': 'rig stand-in agents'})
    if getattr(host, 'health_parts', None) is not None:  # K0's hook; a tree before K0 reports no rig_gc
        host.health_parts.append(lambda: {'rig_gc': pauses.view()})
    if split is not None:
        host.health_parts.append(lambda: {'rig_split': split.view()})
        host.serve_parts.insert(0, SplitPart(split))
    if args.freeze_file:
        print(json.dumps({'rig_host': 'exact_cut', 'armed': exact_cut(host, args.freeze_file)}), flush=True)
    print(json.dumps({'rig_host': 'constructed', 'pid': os.getpid(), 'seconds': round(time.monotonic() - started, 3),
                      'startup': host.startup}), flush=True)
    asyncio.run(host.serve())


if __name__ == '__main__':
    main()
