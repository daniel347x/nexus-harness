"""The scale rig's driver (contract rev 1 [ap:HHYXMF] §11): a scratch host, stand-in agents, measurements.

``full`` is the whole rig, today's host as the "before" column: a history of ``--records`` (100,000) cloned from the
live store's record shape (``clone.py``: read-only, inert copies) and a small one of ``--small`` (1,000), so start
and memory are measured flat against history; ``--live`` (500) stand-ins in today's live role mix; each read alone
first (the quiet probes: B3, B4, B5 before load); then **the storm** for ``--seconds``: ``--streaming`` sessions
streaming (started together), ``--idle`` sessions taking one Send a second, and ``--callers`` (200) callers
replaying today's mix of reads (``callers.MIX``), with B1, B2, B4, B5 and B6 measured under all of it; then a warm
restart with every stand-in running (B7: drain, start to accepting requests, what the new host adopted, one Send),
and the host's memory at every stage (B9). Results land in ``--out`` as ``full.json`` and ``full.md``. B8 (each
clock pass at 1,000 and 100,000 finished records) is measured in-process by ``scripts/test_claude_cost_passes.py``.

``w1`` is the write-capacity run: ``--streaming`` sessions (150) streaming today's measured mix at about 15 frames a
second each for ``--seconds`` (600), each sending a hook callback every few seconds and a permission request about
half as often, while ``--idle`` sessions (10) take one Send a second. It measures what B1, B2 and B6 bound: every
callback's round trip as the agent sees it (the host's 50 ms channel poll included) and the host's own decision time
from the scratch store's events; every Send's acceptance; the longest single step on the host's thread (the host's
own ``slow_steps``), its busy fraction, memory and CPU; and whether the write path keeps up (frames the agents wrote
against frames the host indexed, and the backlog when streaming stops). Results land in ``--out`` as ``w1.json`` and
``w1.md``.

The streams start together: every stream's Send goes out at once, one thread each, so full load holds for the whole
window.

**Which host is measured.** ``--host-ref REF`` (default ``HEAD``) extracts that commit's ``scripts``, ``config``,
``agents`` and ``packages`` with ``git archive`` into the run's scratch folder and runs the host from there, so a run
names exactly the bytes it measured (commit and tree hash in the result) and later edits cannot reach it; another
branch's host (R1's, line B's) is measured by naming its ref. ``--host-scripts DIR`` runs a checkout's ``scripts``
folder as it is on disk instead. The rig's own stand-in and host wrapper are copied into the scratch folder at start.
``--reader on|off`` is the scratch host's start override of line B's Reader switch, ``--rows inline|file`` R1's rows
mode (a tree without the Reader or the Projector ignores them). ``--split`` times every core step and every commit in
wall and CPU time inside the rig's host (``host_main.Split``), so W1's report divides the thread's busy time into the
commits' own sync, commit CPU, the host's raw fsyncs and the rest; every W1 also reports the mean step, CPU and WAL
bytes per frame, frames per commit and checkpoints from the store's WAL-index header (``WalWatch``).

The rig never opens the live socket and never writes the live store: its host runs on a scratch root under
``$TMPDIR`` (ext4 through ``scripts/run_tests.sh``), refuses the live root, and every stand-in is one of its own
children, closed through the host's own ``close_input`` and, if one outlives that, ended by its exact PID. Every
result carries the machine's load beside its numbers (load average and the share of all cores busy, sampled with
the host), since the rig shares the workstation.
"""
import argparse
import io
import json
import os
import random
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))

sys.path.insert(0, str(HERE))

from claude_headless.client import Client, HostError  # noqa: E402
from callers import MIX, Callers, by_verb, spread, summarize  # noqa: E402

BUDGET_MS = 50
TREE_PARTS = ('scripts', 'config', 'agents', 'packages')  # what a host reads from its repository at run time


def git(*argv):
    return subprocess.run(['git', '-C', str(REPO), *argv], capture_output=True, text=True, check=True).stdout.strip()


def host_tree(scratch, ref=None, scripts=None):
    """The ``scripts`` folder the rig's host runs from, and what it is: a git ref's extract (default), or a folder."""
    if scripts:
        folder = Path(scripts).resolve()
        try:
            commit = subprocess.run(['git', '-C', str(folder), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                                    check=True).stdout.strip()
            dirty = bool(subprocess.run(['git', '-C', str(folder), 'status', '--porcelain', '--', '.'],
                                        capture_output=True, text=True, check=True).stdout.strip())
        except (OSError, subprocess.CalledProcessError):
            commit, dirty = None, None
        return folder, {'scripts': str(folder), 'commit': commit, 'dirty': dirty}
    ref = ref or 'HEAD'
    commit = git('rev-parse', '--verify', f'{ref}^{{commit}}')
    parts = [part for part in TREE_PARTS
             if subprocess.run(['git', '-C', str(REPO), 'cat-file', '-e', f'{commit}:{part}'],
                               capture_output=True).returncode == 0]
    archive = subprocess.run(['git', '-C', str(REPO), 'archive', '--format=tar', commit, *parts],
                             capture_output=True, check=True).stdout
    target = scratch / 'tree'
    target.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(target, filter='data')
    return target / 'scripts', {'ref': ref, 'commit': commit, 'tree': git('rev-parse', f'{commit}^{{tree}}'),
                                'parts': parts, 'scripts': str(target / 'scripts')}


_CPU = {}


def machine():
    """The workstation's load beside every number: load average and the share of all cores busy since the last
    sample (``/proc/stat``)."""
    entry = {'t': time.time()}
    try:
        entry['loadavg'] = [round(value, 2) for value in os.getloadavg()]
        fields = [int(value) for value in Path('/proc/stat').read_text().split('\n', 1)[0].split()[1:]]
        idle, total = fields[3] + fields[4], sum(fields[:8])
        if _CPU:
            span = total - _CPU['total']
            entry['cores_busy'] = round(1 - (idle - _CPU['idle']) / span, 3) if span > 0 else None
        _CPU.update(idle=idle, total=total)
        entry['cores'] = os.cpu_count()
    except OSError:
        pass
    return entry


def proc(pid):
    """RSS, high-water RSS (MB) and CPU seconds of one process, from /proc."""
    try:
        status = Path(f'/proc/{pid}/status').read_text()
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    except OSError:
        return None
    values = {line.split(':')[0]: line.split()[1] for line in status.splitlines() if line.startswith(('VmRSS', 'VmHWM'))}
    tick = os.sysconf('SC_CLK_TCK')
    return {'rss_mb': int(values.get('VmRSS', 0)) / 1024, 'hwm_mb': int(values.get('VmHWM', 0)) / 1024,
            'cpu_s': (int(fields[11]) + int(fields[12])) / tick}


class Rig:
    def __init__(self, args):
        self.args = args
        base = Path(os.environ.get('TMPDIR') or '/tmp/opencode')
        self.scratch = Path(tempfile.mkdtemp(prefix='rig-', dir=base))
        self.root, self.reports, self.cwd = self.scratch / 'state', self.scratch / 'reports', self.scratch / 'cwd'
        for path in (self.reports, self.cwd):
            path.mkdir(parents=True)
        self.socket = self.scratch / 'h.sock'
        self.client = Client(self.socket)
        self.host = None
        self.log = open(self.scratch / 'host.log', 'ab')
        self.sessions = []   # (execution_id, generation)
        self.result = {'mode': args.mode, 'started_at': time.time(), 'args': vars(args), 'budget_ms': BUDGET_MS,
                       'machine_at_start': machine()}
        # This run's own copies: an edit to the rig or the host during a run never reaches it.
        self.rig_dir = self.scratch / 'rig'
        self.rig_dir.mkdir()
        for name in ('agent.py', 'host_main.py', 'clone.py'):
            shutil.copy2(HERE / name, self.rig_dir / name)
        self.host_scripts, self.result['host_tree'] = host_tree(self.scratch, getattr(args, 'host_ref', None),
                                                                getattr(args, 'host_scripts', None))

    def call(self, method, **params):
        return self.client.call(method, **params)

    def start_host(self, root=None, socket_path=None, limit=1800):
        """Start a scratch host and answer ``(seconds from spawn to its first health answer, that health)``: start
        to accepting requests (B7)."""
        root, socket_path = root or self.root, socket_path or self.socket
        argv = [sys.executable, '-X', 'utf8', str(self.rig_dir / 'host_main.py'), '--state-root', str(root),
                '--socket-path', str(socket_path), '--reports', str(self.reports),
                '--host-scripts', str(self.host_scripts),
                *(['--reader', self.args.reader] if getattr(self.args, 'reader', None) else []),
                *(['--rows', self.args.rows] if getattr(self.args, 'rows', None) else []),
                *(['--split'] if getattr(self.args, 'split', False) else []),
                *(['--sync', self.args.sync] if getattr(self.args, 'sync', None) else []),
                '--frame-rate', str(self.args.frame_rate), '--hook-every', str(self.args.hook_every),
                '--permission-every', str(self.args.permission_every)]
        started = time.monotonic()
        self.host = subprocess.Popen(argv, stdout=self.log, stderr=self.log, start_new_session=True)
        client = Client(socket_path)
        while True:
            if self.host.poll() is not None:
                raise RuntimeError(f'rig host exited {self.host.returncode}; see {self.scratch / "host.log"}')
            if time.monotonic() - started > limit:
                raise RuntimeError(f'rig host not accepting after {limit} s')
            try:
                health = client.call('health')
                break
            except (OSError, HostError):
                time.sleep(.02)
        return round(time.monotonic() - started, 3), health

    def stop_host(self, limit=900):
        """SIGTERM, the host's own drain-and-exit (its stand-ins keep running: a warm restart's first half)."""
        started = time.monotonic()
        if self.host and self.host.poll() is None:
            self.host.send_signal(signal.SIGTERM)
            try:
                self.host.wait(limit)
            except subprocess.TimeoutExpired:
                self.host.kill()
                self.host.wait(60)
        return round(time.monotonic() - started, 3)

    def clone(self, root, count):
        """``count`` inert history records cloned from the live store's shape into ``root``, written by the measured
        tree's own Store (``clone.py``; the live store is only read, read-only)."""
        done = subprocess.run([sys.executable, '-I', str(self.rig_dir / 'clone.py'), 'write', '--scripts',
                               str(self.host_scripts), '--root', str(root), '--count', str(count),
                               '--seed', str(count)], capture_output=True, text=True, timeout=3600)
        if done.returncode:
            raise RuntimeError(f'clone failed: {done.stderr[-2000:]}')
        return json.loads(done.stdout.strip().splitlines()[-1])

    def launch(self, count, label, plan=None):
        """``count`` stand-ins through the host's ordinary launch path; ``plan(index)`` gives each its launch
        fields (role, program, socket); answers once every one is ready."""
        def one(index):
            sid = str(uuid.uuid4())
            fields = plan(index) if plan else {'role': 'worker'}
            row = self.call('launch', native_uuid=sid, cwd=str(self.cwd), model='haiku', effort='low',
                            system_prompt='rig stand-in', labels={'title': f'rig {label} {index}'}, **fields)
            return row['execution_id'], row['generation']
        started = time.monotonic()
        with ThreadPoolExecutor(16) as pool:
            rows = list(pool.map(one, range(count)))
        deadline = time.monotonic() + 600
        pending = {eid for eid, _ in rows}
        while pending and time.monotonic() < deadline:
            for eid in list(pending):
                state = self.call('state', execution_id=eid)
                if state.get('state') == 'ready' and not state.get('setting_control_pending'):
                    pending.discard(eid)
            if pending:
                time.sleep(.2)
        if pending:
            raise RuntimeError(f'{len(pending)} stand-ins never became ready')
        self.sessions += rows
        return rows, round(time.monotonic() - started, 3)

    def send(self, eid, generation, text):
        mid = str(uuid.uuid4())
        started = time.monotonic()
        self.call('send', execution_id=eid, generation=generation, mid=mid, submitted=text, original=text)
        return (time.monotonic() - started) * 1000

    def progress(self):
        """The newest event's sequence number (one index lookup): the samplers' progress reading. Never a scan while
        measuring: a long read would hold a snapshot the host's checkpoints must wait for, which the live host,
        whose store has no other reader, never meets."""
        db = sqlite3.connect(f'file:{self.root / "host.sqlite3"}?mode=ro', uri=True, timeout=5)
        try:
            return db.execute('SELECT MAX(seq) FROM events').fetchone()[0] or 0
        finally:
            db.close()

    def indexed_frames(self):
        """Frames the host has indexed, read from the scratch store read-only (never the live one): a whole scan of
        the events, so only once the measuring is over."""
        db = sqlite3.connect(f'file:{self.root / "host.sqlite3"}?mode=ro', uri=True, timeout=5)
        try:
            return db.execute("SELECT COUNT(*) FROM events WHERE kind='native_frame'").fetchone()[0]
        finally:
            db.close()

    def decision_ms(self):
        """The host's own time from reading a callback frame to its decision event (no poll, no stdin write)."""
        db = sqlite3.connect(f'file:{self.root / "host.sqlite3"}?mode=ro', uri=True, timeout=30)
        try:
            out = {}
            for kind in ('hook_decision', 'permission_decision'):
                rows = db.execute(
                    "SELECT d.time, f.time FROM events d JOIN events f ON f.seq = CAST(substr(json_extract(d.detail,"
                    " '$.request_cursor'), instr(json_extract(d.detail, '$.request_cursor'), ':') + 1) AS INTEGER) "
                    "WHERE d.kind=?", (kind,)).fetchall()
                out[kind] = spread([(decided - read) * 1000 for decided, read in rows if decided and read])
            return out
        finally:
            db.close()

    def agent_reports(self):
        hook, permission, frames, lines, wrote, late = [], [], 0, 0, 0, 0
        for path in self.reports.glob('*.json'):
            try:
                body = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            hook += body.get('hook_ms', [])
            permission += body.get('permission_ms', [])
            frames += body.get('frames', 0)
            lines += body.get('lines', 0)
            wrote += body.get('bytes', 0)
            late += body.get('late_frames', 0)
        return {'hook_ms': spread(hook), 'permission_ms': spread(permission), 'frames': frames, 'lines': lines,
                'bytes': wrote,
                'late_frame_resets': late}

    def close(self):
        for eid, generation in self.sessions:
            try:
                self.call('close_input', execution_id=eid, generation=generation)
            except (OSError, HostError):
                pass
        deadline = time.monotonic() + 60
        pids = set()
        for eid, _ in self.sessions:
            try:
                pids.add(self.call('state', execution_id=eid).get('pid'))
            except (OSError, HostError):
                pass
        while time.monotonic() < deadline and any(pid and Path(f'/proc/{pid}').exists() for pid in pids):
            time.sleep(.5)
        for pid in pids:  # exact PIDs of this rig's own stand-ins, recorded by its own host
            if pid and Path(f'/proc/{pid}/cmdline').exists() and b'agent.py' in Path(f'/proc/{pid}/cmdline').read_bytes():
                os.kill(pid, signal.SIGKILL)
        if self.host and self.host.poll() is None:
            self.host.send_signal(signal.SIGTERM)
            try:
                self.host.wait(60)
            except subprocess.TimeoutExpired:
                self.host.kill()


def start_streams(rig, streaming, seconds):
    """Every stream's Send at once, one thread each, released together by a barrier: the full streaming load starts
    at one moment instead of one stream at a time behind a saturated loop. Answers each Send's acceptance time and
    when the first and the last stream were accepted."""
    barrier = threading.Barrier(max(1, len(streaming)))
    accepted = []
    started = time.monotonic()

    def one(entry):
        barrier.wait()
        ms = rig.send(entry[0], entry[1], f'rig:stream {seconds}')
        accepted.append(time.monotonic() - started)
        return ms
    with ThreadPoolExecutor(max(1, len(streaming))) as pool:
        sends = list(pool.map(one, streaming))
    return sends, {'count': len(accepted), 'first_accepted_s': round(min(accepted), 3) if accepted else None,
                   'last_accepted_s': round(max(accepted), 3) if accepted else None}


def load_note(samples):
    """The machine's load over a run's samples: load average and the share of all cores busy (mean and max)."""
    loads = [s['machine']['loadavg'][0] for s in samples if (s.get('machine') or {}).get('loadavg')]
    busy = [s['machine']['cores_busy'] for s in samples if (s.get('machine') or {}).get('cores_busy') is not None]
    return {'loadavg1_mean': round(statistics.fmean(loads), 1) if loads else None,
            'loadavg1_max': max(loads) if loads else None,
            'cores_busy_mean': round(statistics.fmean(busy), 3) if busy else None,
            'cores_busy_max': max(busy) if busy else None, 'cores': os.cpu_count()}


def thread_stats(pid):
    """Each thread of one process: time on a CPU and time runnable but waiting for one (``/proc/PID/task/TID/
    schedstat``, ns), and its voluntary (it blocked) and involuntary (it was preempted) context switches."""
    out = {}
    try:
        tasks = list(Path(f'/proc/{pid}/task').iterdir())
    except OSError:
        return out
    for task in tasks:
        try:
            on, wait, slices = (int(value) for value in (task / 'schedstat').read_text().split()[:3])
            fields = dict(line.split(':', 1) for line in (task / 'status').read_text().splitlines() if ':' in line)
            out[task.name] = {'comm': (task / 'comm').read_text().strip(), 'on_cpu_ns': on, 'runqueue_ns': wait,
                              'slices': slices, 'voluntary': int(fields.get('voluntary_ctxt_switches', '0')),
                              'involuntary': int(fields.get('nonvoluntary_ctxt_switches', '0'))}
        except (OSError, ValueError):
            pass
    return out


def proc_io(pid):
    """``/proc/PID/io``: bytes the process wrote (``wchar``: every write call; ``write_bytes``: to storage)."""
    try:
        return {key: int(value) for key, value in
                (line.split(': ') for line in Path(f'/proc/{pid}/io').read_text().splitlines())}
    except (OSError, ValueError):
        return {}


class WalWatch:
    """The store's write-ahead log watched passively, every 20 ms, from its WAL-index header (``host.sqlite3-shm``,
    read-only; SQLite's own layout: ``iChange`` counts write transactions, ``mxFrame`` the frames in the current
    log, the salts change when the log restarts after a checkpoint, ``nBackfill`` rises as a checkpoint copies
    frames back). It counts commits exactly, and WAL frames and checkpoints to within what 20 ms can miss."""

    def __init__(self, root, every=.02):
        self.path, self.every = Path(root) / 'host.sqlite3-shm', every
        self.stop_event, self.thread = threading.Event(), None
        self.samples = self.torn = self.restarts = self.backfill_passes = 0
        self.first_change = self.change = self.salt = self.page = None
        self.done_frames = self.generation_base = self.generation_max = 0
        self.backfill = None

    def read(self):
        import struct
        with open(self.path, 'rb') as handle:
            data = handle.read(104)
        if len(data) < 104 or data[:48] != data[48:96]:
            self.torn += 1
            return None
        change, = struct.unpack_from('<I', data, 8)
        page, = struct.unpack_from('<H', data, 14)
        frames, = struct.unpack_from('<I', data, 16)
        backfill, = struct.unpack_from('<I', data, 96)
        return change, 65536 if page == 1 else page, frames, data[32:40], backfill

    def sample(self):
        try:
            found = self.read()
        except OSError:
            return
        if found is None:
            return
        change, page, frames, salt, backfill = found
        self.samples += 1
        self.page = page
        if self.first_change is None:
            self.first_change, self.salt = change, salt
            self.generation_base = self.generation_max = frames
        elif salt != self.salt:  # the log restarted: the generation that ended wrote up to its last mxFrame seen
            self.done_frames += self.generation_max - self.generation_base
            self.restarts += 1
            self.salt, self.generation_base, self.generation_max = salt, 0, frames
        else:
            self.generation_max = max(self.generation_max, frames)
        if self.backfill is not None and backfill > self.backfill:
            self.backfill_passes += 1
        self.backfill, self.change = backfill, change

    def start(self):
        def run():
            while not self.stop_event.is_set():
                self.sample()
                self.stop_event.wait(self.every)
        self.sample()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(5)
        self.sample()

    def view(self):
        frames = self.done_frames + self.generation_max - self.generation_base
        commits = (self.change - self.first_change) % 2 ** 32 if self.first_change is not None else None
        return {'commits': commits, 'wal_frames': frames, 'page_size': self.page,
                'wal_bytes': frames * ((self.page or 0) + 24), 'log_restarts': self.restarts,
                'checkpoint_passes': self.backfill_passes, 'samples': self.samples, 'torn_reads': self.torn}


def split_view(before, after, seconds, frames, threads_before, threads_after, pid):
    """The core's thread over one window, from the rig host's ``rig_split`` and its threads' schedstat: busy time
    split into commits (their CPU and their off-CPU wait, mostly the WAL's fsync) and everything else (its CPU and
    its off-CPU time), plus the thread's whole on-CPU and runqueue time."""
    b, a = before.get('rig_split') or {}, after.get('rig_split') or {}
    if not a:
        return None
    keys = ('steps', 'wall_ms', 'cpu_ms', 'commits', 'commit_wall_ms', 'commit_cpu_ms', 'commits_outside_steps',
            'syncs', 'syncs_outside_steps', 'sync_wall_ms')
    d = {key: round((a.get(key) or 0) - (b.get(key) or 0), 3) for key in keys}
    window_ms = seconds * 1000
    # Inside steps: a host sync (os.fsync) is all off-CPU wait; the commits' own sync is their wall minus their CPU.
    in_step_sync = sum((row.get('sync_wall_ms') or 0) for row in a.get('by_bucket') or []) - sum(
        (row.get('sync_wall_ms') or 0) for row in b.get('by_bucket') or [])
    other_wall = d['wall_ms'] - d['commit_wall_ms'] - in_step_sync
    other_cpu = d['cpu_ms'] - d['commit_cpu_ms']
    parts = {'commit_sync_ms': d['commit_wall_ms'] - d['commit_cpu_ms'], 'commit_cpu_ms': d['commit_cpu_ms'],
             'host_fsync_ms': in_step_sync, 'other_cpu_ms': other_cpu, 'other_off_cpu_ms': other_wall - other_cpu}
    buckets = []
    for index, row in enumerate(a.get('by_bucket') or []):
        old = (b.get('by_bucket') or [{}] * len(a['by_bucket']))[index] or {}
        buckets.append({key: round(row[key] - (old.get(key) or 0), 3) for key in row})
    reads = read_fit(b.get('reads') or {}, a.get('reads') or {}, frames / seconds if seconds else None)
    reads['frames_per_read'] = a.get('frames_per_read')
    by_thread = {name: {key: round(value - ((b.get('syncs_by_thread') or {}).get(name) or {}).get(key, 0), 6)
                        for key, value in entry.items()}
                 for name, entry in (a.get('syncs_by_thread') or {}).items()}
    main_before, main_after = threads_before.get(str(pid)) or {}, threads_after.get(str(pid)) or {}
    main = {key: main_after.get(key, 0) - main_before.get(key, 0)
            for key in ('on_cpu_ns', 'runqueue_ns', 'slices', 'voluntary', 'involuntary')}
    others = {tid: {key: value - (threads_before.get(tid) or {}).get(key, 0) for key, value in stats.items()
                    if key != 'comm'} | {'comm': stats['comm']}
              for tid, stats in threads_after.items() if tid != str(pid)}
    return {'window_s': round(seconds, 1), 'frames': frames, **d,
            'busy_share': round(d['wall_ms'] / window_ms, 4) if window_ms else None,
            'of_busy': {key: round(value / d['wall_ms'], 4) if d['wall_ms'] else None for key, value in parts.items()},
            'parts_ms': {key: round(value, 3) for key, value in parts.items()},
            'mean_step_ms': round(d['wall_ms'] / d['steps'], 4) if d['steps'] else None,
            'mean_commit_ms': round(d['commit_wall_ms'] / d['commits'], 4) if d['commits'] else None,
            'frames_per_commit': round(frames / d['commits'], 2) if d['commits'] else None,
            'main_thread': {'on_cpu_s': round(main['on_cpu_ns'] / 1e9, 3), 'runqueue_s': round(main['runqueue_ns'] / 1e9, 3),
                            'on_cpu_share': round(main['on_cpu_ns'] / 1e6 / window_ms, 4) if window_ms else None,
                            'voluntary_switches': main['voluntary'], 'involuntary_switches': main['involuntary']},
            'other_threads': {tid: {'comm': stats['comm'], 'on_cpu_s': round(stats.get('on_cpu_ns', 0) / 1e9, 3)}
                              for tid, stats in others.items() if stats.get('on_cpu_ns', 0) > 0},
            'reads': reads, 'syncs_by_thread': by_thread, 'by_bucket': buckets, 'buckets_ms': a.get('buckets_ms'),
            'longest': (a.get('longest') or [])[:10]}


def read_fit(before, after, frame_rate):
    """R2.13's model of a read step, ``cpu = F + c * frames``, fitted by least squares over the window's read steps
    (a step that indexed at least one native frame), and F measured directly as the outermost batch exit's CPU
    (the session records encoded and written, the commit, the cache decoded again). ``load`` is frames a second
    times F + c: at most 0.7 is R2.13's condition for B1 and B2."""
    keys = ('n', 'frames', 'cpu', 'wall', 'ff', 'fc', 'cc', 'exit_cpu', 'exit_wall', 'exits')
    r = {key: (after.get(key) or 0) - (before.get(key) or 0) for key in keys}
    n, sx, sy, sxx, sxy, syy = r['n'], r['frames'], r['cpu'], r['ff'], r['fc'], r['cc']
    out = {'read_steps': n, 'frames': sx}
    if n < 2 or n * sxx - sx * sx <= 0:
        return out
    c = (n * sxy - sx * sy) / (n * sxx - sx * sx)
    f = (sy - c * sx) / n
    spread_y = n * syy - sy * sy
    out.update({'F_ms': round(f * 1000, 4), 'c_ms': round(c * 1000, 4),
                'r2': round((n * sxy - sx * sy) ** 2 / ((n * sxx - sx * sx) * spread_y), 4) if spread_y > 0 else None,
                'frames_per_read_mean': round(sx / n, 2), 'cpu_per_read_ms': round(sy * 1000 / n, 4),
                'wall_per_read_ms': round(r['wall'] * 1000 / n, 4),
                'F_exit_cpu_ms': round(r['exit_cpu'] * 1000 / n, 4), 'F_exit_wall_ms': round(r['exit_wall'] * 1000 / n, 4),
                'exits_per_read': round(r['exits'] / n, 3),
                'c_outside_exit_ms': round((sy - r['exit_cpu']) * 1000 / sx, 4) if sx else None})
    if frame_rate:
        out['frame_rate'] = round(frame_rate, 1)
        out['load_F_plus_c'] = round(frame_rate * (f + c), 3)
        out['F_plus_c_ms'] = round((f + c) * 1000, 4)
    return out


def record_cost(root, reps=300):
    """The part of F that scales with the record: one JSON encode and decode (as the store writes a record and the
    cache decodes it again), for the median stand-in record and for one live-shaped record (an inert clone of a
    live template, read once, read-only)."""
    import clone
    db = sqlite3.connect(f'file:{Path(root) / "host.sqlite3"}?mode=ro', uri=True, timeout=5)
    try:
        texts = sorted((text for (text,) in db.execute('SELECT record FROM sessions')), key=len)
    finally:
        db.close()

    def cost(text):
        record = json.loads(text)
        started = time.thread_time()
        for _ in range(reps):
            json.loads(json.dumps(record, ensure_ascii=False))
        return round((time.thread_time() - started) * 1000 / reps, 4)
    out = {}
    if texts:
        median = texts[len(texts) // 2]
        out.update(stand_in_bytes=len(median), stand_in_encode_decode_ms=cost(median))
    try:
        finished, tombstones, _ = clone.templates()
        pool = sorted(finished or tombstones, key=len)
        live = json.dumps(clone.inert_clone(pool[len(pool) // 2], 0, time.time(), random.Random(1), str(root))[1],
                          ensure_ascii=False)
        out.update(live_bytes=len(live), live_encode_decode_ms=cost(live))
    except (OSError, sqlite3.Error, IndexError) as error:
        out['live'] = f'unavailable: {type(error).__name__}'
    return out


def w1(rig):
    args = rig.args
    start_s, health = rig.start_host()
    rig.result['host_start_s'] = start_s
    streaming, streaming_s = rig.launch(args.streaming, 'stream')
    idle, idle_s = rig.launch(args.idle, 'idle')
    rig.result['launch_s'] = {'streaming': streaming_s, 'idle': idle_s}
    wal = WalWatch(rig.root)
    wal.start()
    threads_before, io_before, cpu_before = thread_stats(rig.host.pid), proc_io(rig.host.pid), proc(rig.host.pid)
    lines_before = rig.agent_reports()['lines']
    before = rig.call('health')
    window_start = time.time()
    sends, rig.result['streams_started'] = start_streams(rig, streaming, args.seconds)
    samples, pings, stop = [], [], threading.Event()

    def sample():
        while not stop.is_set():
            entry = {'t': time.time(), **(proc(rig.host.pid) or {}), 'machine': machine()}
            try:
                entry['newest_event'] = rig.progress()
            except sqlite3.Error:
                pass
            samples.append(entry)
            stop.wait(5)
    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    began = time.monotonic()
    index = 0
    while time.monotonic() - began < args.seconds:
        eid, generation = idle[index % len(idle)] if idle else (None, None)
        if eid:
            try:
                pings.append(rig.send(eid, generation, 'rig:ping'))
            except HostError as error:
                pings.append(None)
                rig.result.setdefault('send_errors', []).append(str(error)[:200])
        index += 1
        time.sleep(1)
    streamed_s = time.monotonic() - began
    window_health = rig.call('health')
    window_seconds = time.time() - window_start
    wal.stop()
    threads_after, io_after, cpu_after = thread_stats(rig.host.pid), proc_io(rig.host.pid), proc(rig.host.pid)
    time.sleep(6)  # the agents rewrite their reports every 5 s: let the last stream lines land in them
    reports_at_end = rig.agent_reports()
    indexed_at_end = rig.indexed_frames()
    catch_up_started = time.monotonic()
    while time.monotonic() - catch_up_started < 600:
        if rig.indexed_frames() >= rig.agent_reports()['lines']:
            break
        time.sleep(1)
    rig.result['catch_up_s'] = round(time.monotonic() - catch_up_started, 3)
    stop.set()
    sampler.join(10)
    after = rig.call('health')
    reports = rig.agent_reports()
    rig.result.update({
        'streamed_s': round(streamed_s, 1), 'stream_sends_ms': spread(sends),
        'send_ms': spread([p for p in pings if p is not None]), 'send_failures': sum(p is None for p in pings),
        'agents': reports, 'frames_written_at_end': reports_at_end['lines'], 'frames_indexed_at_end': indexed_at_end,
        'frames_per_s_written': round(reports_at_end['lines'] / streamed_s, 1),
        'frames_per_s_indexed': round(indexed_at_end / streamed_s, 1),
        'host': {'samples': samples[-1:] and samples[-1], 'rss_mb_max': max((s.get('rss_mb', 0) for s in samples),
                 default=None), 'cpu_s': (samples[-1].get('cpu_s', 0) - samples[0].get('cpu_s', 0)) if samples else None,
                 'cpu_fraction': round((samples[-1].get('cpu_s', 0) - samples[0].get('cpu_s', 0))
                                       / max(1e-9, samples[-1]['t'] - samples[0]['t']), 3) if len(samples) > 1 else None},
        'slow_steps': after.get('slow_steps'), 'verbs': after.get('verbs'),
        'loop_lag_ms_max_60s': (after.get('load') or {}).get('loop_lag_ms_max_60s'),
        'decision_ms': rig.decision_ms(), 'machine': load_note(samples), 'timeline': samples})
    rig.result['window'] = window(before, window_health, window_start)
    frames = reports_at_end['lines'] - lines_before  # every line the stand-ins wrote while measured
    cpu_s = (cpu_after or {}).get('cpu_s', 0) - (cpu_before or {}).get('cpu_s', 0)
    wal_view = wal.view()
    rig.result['write_path'] = {
        'window_s': round(window_seconds, 1), 'frames': frames, 'host_cpu_s': round(cpu_s, 3),
        'cpu_fraction': round(cpu_s / window_seconds, 3) if window_seconds else None,
        'cpu_per_frame_us': round(cpu_s * 1e6 / frames, 1) if frames else None,
        'mean_step_ms': rig.result['window'].get('mean_step_ms'), **wal_view,
        'wal_bytes_per_frame': round(wal_view['wal_bytes'] / frames, 1) if frames else None,
        'frames_per_commit': round(frames / wal_view['commits'], 2) if frames and wal_view['commits'] else None,
        'host_wchar_per_frame': round((io_after.get('wchar', 0) - io_before.get('wchar', 0)) / frames, 1)
        if frames and io_after else None}
    rig.result['split'] = split_view(before, window_health, window_seconds, frames, threads_before, threads_after,
                                     rig.host.pid)
    if rig.result['split'] is not None:
        rig.result['split']['record_cost'] = record_cost(rig.root)
    if window_health.get('sync') is not None:  # R2's own account (mode, cycles, log and raw syncs, lag), R2.10 item 6
        rig.result['sync'] = {'start': before.get('sync'), 'end': window_health['sync']}
    if window_health.get('rows_projection') is not None:  # R1's own account (mode, Projector, lag), R1.9 item 6
        rig.result['rows_projection'] = {'start': before.get('rows_projection'), 'end': window_health['rows_projection']}
    steps = after.get('slow_steps') or {}
    longest = rig.result['window']['longest_step_ms']
    rig.result['budgets'] = {
        'B1_callback_p99_ms_agent': reports['hook_ms']['p99'], 'B1_permission_p99_ms_agent': reports['permission_ms']['p99'],
        'B2_send_p99_ms': rig.result['send_ms']['p99'], 'B2_send_p99_ms_host': rig.result['window']['send_p99_ms_host'],
        'B6_longest_step_ms': longest, 'B6_longest_step_ms_whole_run': (steps.get('longest') or {}).get('ms'),
        'pass': {'B1': (reports['hook_ms']['p99'] or 1e9) <= BUDGET_MS and (reports['permission_ms']['p99'] or 1e9) <= BUDGET_MS,
                 'B2': (rig.result['send_ms']['p99'] or 1e9) <= BUDGET_MS, 'B6': longest is not None and longest <= BUDGET_MS}}


def window(before, after, start):
    """The streaming window alone, from two health answers: steps over 50 ms, the longest, the thread's busy share,
    and each verb's count and bucketed p99 in the window (the host's own clock)."""
    from claude_headless.metrics import BUCKETS_MS, bucket_p
    b, a = before.get('slow_steps') or {}, after.get('slow_steps') or {}
    inside = [entry for entry in a.get('recent') or [] if entry.get('at', 0) >= start]
    verbs_before = {row['verb']: row for row in (before.get('verbs') or {}).get('rows', [])}
    verbs = {}
    for row in (after.get('verbs') or {}).get('rows', []):
        old = verbs_before.get(row['verb'], {'count': 0, 'buckets': [0] * len(row['buckets'])})
        buckets = [x - y for x, y in zip(row['buckets'], old['buckets'])]
        if sum(buckets):
            verbs[row['verb']] = {'count': row['count'] - old['count'], 'p99_ms': bucket_p(buckets, .99),
                                  'p50_ms': bucket_p(buckets, .5)}
    elapsed = (after.get('verbs') or {}).get('uptime_s', 0) - (before.get('verbs') or {}).get('uptime_s', 0)
    stalls = (a.get('stalls') or 0) - (b.get('stalls') or 0)
    steps = (a.get('steps') or 0) - (b.get('steps') or 0)
    busy = (a.get('busy_s') or 0) - (b.get('busy_s') or 0)
    return {'stalls_over_50ms': stalls, 'longest_step_ms': max((entry['ms'] for entry in inside), default=0),
            'steps': steps, 'mean_step_ms': round(busy * 1000 / steps, 4) if steps else None,
            'longest_steps': sorted(inside, key=lambda entry: -entry['ms'])[:10],
            'recent_covers_window': stalls <= len(inside),
            'busy_fraction': round(((a.get('busy_s') or 0) - (b.get('busy_s') or 0)) / elapsed, 4) if elapsed else None,
            'verbs': verbs, 'send_p99_ms_host': (verbs.get('send') or {}).get('p99_ms'), 'buckets_ms': list(BUCKETS_MS)}


def report(result):
    budgets = result.get('budgets') or {}
    tree, load, started = result.get('host_tree') or {}, result.get('machine') or {}, result.get('streams_started') or {}
    lines = [f"# Rig {result['mode']} · {time.strftime('%Y-%m-%d %H:%M', time.localtime(result['started_at']))}", '',
             f"- host measured: {tree.get('ref') or tree.get('scripts')} · commit {tree.get('commit')} · tree "
             f"{tree.get('tree') or ('dirty' if tree.get('dirty') else 'clean')}",
             f"- machine while measuring: load average {load.get('loadavg1_mean')} (max {load.get('loadavg1_max')}) · "
             f"all cores busy {load.get('cores_busy_mean')} (max {load.get('cores_busy_max')}) of {load.get('cores')}",
             f"- streaming {result['args'].get('streaming')} × {result['args'].get('frame_rate')} frames/s for "
             f"{result.get('streamed_s')} s; idle {result['args'].get('idle')}; streams started together: "
             f"{started.get('count')} accepted between {started.get('first_accepted_s')} s and "
             f"{started.get('last_accepted_s')} s",
             f"- frames written {result.get('frames_written_at_end')} ({result.get('frames_per_s_written')}/s) · "
             f"indexed by the end {result.get('frames_indexed_at_end')} ({result.get('frames_per_s_indexed')}/s) · "
             f"catch-up after streaming stopped {result.get('catch_up_s')} s",
             f"- B1 hook callback round trip (agent) {result['agents']['hook_ms']} · permission "
             f"{result['agents']['permission_ms']}",
             f"- host decision time {result.get('decision_ms')}",
             f"- B2 Send accepted {result.get('send_ms')} (failures {result.get('send_failures')})",
             f"- B6 longest step in the streaming window {budgets.get('B6_longest_step_ms')} ms · steps over 50 ms "
             f"in the window {(result.get('window') or {}).get('stalls_over_50ms')} · thread busy in the window "
             f"{(result.get('window') or {}).get('busy_fraction')} · whole run incl. launches: longest "
             f"{budgets.get('B6_longest_step_ms_whole_run')} ms · loop lag 60 s {result.get('loop_lag_ms_max_60s')}",
             f"- host-side Send p99 in the window {budgets.get('B2_send_p99_ms_host')} ms (bucket bound)",
             f"- host memory max {result['host'].get('rss_mb_max')} MB · CPU {result['host'].get('cpu_fraction')} of a core",
             f"- pass: {budgets.get('pass')}"]
    path = result.get('write_path') or {}
    if path:
        lines.append(f"- write path in the window: CPU {path.get('cpu_fraction')} of a core, {path.get('cpu_per_frame_us')} µs "
                     f"a frame · mean step {path.get('mean_step_ms')} ms · {path.get('commits')} commits "
                     f"({path.get('frames_per_commit')} frames each) · WAL {path.get('wal_bytes_per_frame')} B a frame "
                     f"({path.get('wal_frames')} pages of {path.get('page_size')} B) · checkpoints: "
                     f"{path.get('log_restarts')} log restarts, {path.get('checkpoint_passes')} backfill passes · host "
                     f"writes {path.get('host_wchar_per_frame')} B a frame")
    if result.get('rows_projection'):
        lines.append(f"- rows projection (R1): {json.dumps(result['rows_projection'].get('end'))}")
    split = result.get('split')
    if split:
        part, main = split.get('of_busy') or {}, split.get('main_thread') or {}
        lines.append(f"- the thread's busy time ({split.get('busy_share')} of the window, {split.get('steps')} steps, mean "
                     f"{split.get('mean_step_ms')} ms), as shares of it: commits' own sync (off-CPU) "
                     f"{part.get('commit_sync_ms')} · commits on-CPU {part.get('commit_cpu_ms')} · the host's raw fsyncs "
                     f"{part.get('host_fsync_ms')} · other work on-CPU {part.get('other_cpu_ms')} · other off-CPU "
                     f"{part.get('other_off_cpu_ms')} · {split.get('commits')} commits, mean {split.get('mean_commit_ms')} ms, "
                     f"{split.get('syncs')} host fsyncs "
                     f"· thread on a CPU {main.get('on_cpu_share')} of the window, runnable but waiting "
                     f"{main.get('runqueue_s')} s, switches {main.get('voluntary_switches')} voluntary / "
                     f"{main.get('involuntary_switches')} involuntary")
        lines.append(f"- host syncs by thread in the window (os.fsync / os.fdatasync; SQLite's own are inside the "
                     f"commits): {json.dumps(split.get('syncs_by_thread'))}")
        if result.get('sync'):
            lines.append(f"- sync (R2): {json.dumps(result['sync'].get('end'))}")
        fit, cost = split.get('reads') or {}, split.get('record_cost') or {}
        lines.append(f"- a read step (R2.13): F {fit.get('F_ms')} ms + c {fit.get('c_ms')} ms a frame (fit over "
                     f"{fit.get('read_steps')} read steps, r² {fit.get('r2')}, {fit.get('frames_per_read_mean')} frames "
                     f"each); the batch exit alone {fit.get('F_exit_cpu_ms')} ms CPU ({fit.get('F_exit_wall_ms')} ms wall) "
                     f"a read; F + c {fit.get('F_plus_c_ms')} ms × {fit.get('frame_rate')} frames/s = "
                     f"{fit.get('load_F_plus_c')} · record encode+decode: stand-in {cost.get('stand_in_bytes')} B "
                     f"{cost.get('stand_in_encode_decode_ms')} ms, live-shaped {cost.get('live_bytes')} B "
                     f"{cost.get('live_encode_decode_ms')} ms")
    return '\n'.join(lines) + '\n'


# --- crash and powercut (R2.10 items 4 and 5) ------------------------------------------------------------------------
def stdin_logs(reports):
    """Every stand-in's received stdin lines (agent.py's ``<session>.stdin.jsonl``): session -> entries."""
    logs = {}
    for path in Path(reports).glob('*.stdin.jsonl'):
        entries = []
        for line in path.read_text().splitlines():
            try:
                entries.append(json.loads(line))
            except ValueError:
                pass
        logs[path.name[:-len('.stdin.jsonl')]] = entries
    return logs


def cut_back(rig, cycle):
    """A machine crash imitated: the log and every raw file cut back to the lengths R2's Syncer had made durable at
    its last completed cycle. R2 plugs in here: ``cycle`` is the last ``health.sync`` seen before the kill, and the
    lengths come from its ``durable`` map ({path: length}, the Syncer's own record) when R2 announces one. Today's
    host (no Syncer) syncs every commit and raw append inline before acknowledging, so its files on disk already are
    its durable state: nothing is cut, and the result says so."""
    lengths = (cycle or {}).get('durable') if isinstance(cycle, dict) else None
    if not isinstance(lengths, dict):
        return {'cut': 0, 'why': 'no Syncer record of durable lengths on this host: its files are its durable state'}
    cut = 0
    for name, length in lengths.items():
        path = (rig.root / name).resolve()
        if rig.root.resolve() not in path.parents or not path.is_file():
            continue  # only this rig's own scratch files, never a path outside its root
        if path.stat().st_size > int(length):
            os.truncate(path, int(length))
            cut += 1
    return {'cut': cut, 'files': len(lengths)}


def crash(rig, power=False):
    """``crash``: W1's streaming with callbacks and Sends in flight, the host killed with SIGKILL mid-stream, then a
    host started on the same root; ``powercut`` also kills every stand-in and cuts the files back (``cut_back``).
    Counted after the restart, from the stand-ins' stdin logs and the scratch store read-only: Sends acknowledged
    without a receipt, message UUIDs and callback answers delivered twice, acknowledged Sends never delivered,
    callbacks left unanswered, and frames indexed against frames written (crash) or the store's integrity (powercut)."""
    args, result = rig.args, rig.result
    rig.start_host()
    streaming, _ = rig.launch(args.streaming, 'stream')
    idle, _ = rig.launch(args.idle, 'idle')
    stream_sends, result['streams_started'] = start_streams(rig, streaming, args.seconds)
    acknowledged, refused, stop, health_seen = [], [], threading.Event(), {}

    def sender(index):
        while not stop.is_set():
            eid, generation = idle[index % len(idle)]
            mid = str(uuid.uuid4())
            try:
                rig.call('send', execution_id=eid, generation=generation, mid=mid, submitted='rig:ping',
                         original='rig:ping')
                acknowledged.append((eid, mid))
            except (OSError, HostError) as error:
                refused.append(type(error).__name__)
            index += 1

    def watch():
        while not stop.is_set():
            try:
                health_seen['sync'] = rig.call('health').get('sync')
            except (OSError, HostError):
                pass
            stop.wait(1)
    workers = [threading.Thread(target=sender, args=(i,), daemon=True) for i in range(4)]
    workers.append(threading.Thread(target=watch, daemon=True))
    for worker in workers:
        worker.start()
    time.sleep(args.kill_after)
    killed_at, pid = time.time(), rig.host.pid
    os.kill(pid, signal.SIGKILL)  # the exact PID of this rig's own host
    rig.host.wait(60)
    stop.set()
    for worker in workers:
        worker.join(15)
    result['kill'] = {'at': killed_at, 'after_s': args.kill_after, 'pid': pid, 'acknowledged_before': len(acknowledged),
                      'refused': len(refused)}
    if power:
        pids = []
        for path in rig.reports.glob('*.json'):
            try:
                pids.append(json.loads(path.read_text())['pid'])
            except (OSError, ValueError, KeyError):
                pass
        for agent_pid in pids:  # exact PIDs this rig's own stand-ins reported, and only if still a stand-in
            cmdline = Path(f'/proc/{agent_pid}/cmdline')
            if cmdline.exists() and b'agent.py' in cmdline.read_bytes():
                os.kill(agent_pid, signal.SIGKILL)
        result['cut_back'] = cut_back(rig, health_seen.get('sync'))
        result['sessions'] = list(rig.sessions)
        rig.sessions = []  # the stand-ins are gone; close() has nothing to end
    start_s, health = rig.start_host()
    result['restart'] = {'start_s': start_s, 'found': {k: len(v) for k, v in (health.get('warm') or {}).items()},
                         'startup': (health.get('load') or {}).get('startup')}
    if not power:
        remaining = max(0.0, args.seconds - (time.time() - killed_at)) + 10
        time.sleep(remaining)  # the streams run to their end through the restart, then their results land
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline and rig.indexed_frames() < rig.agent_reports()['lines']:
            time.sleep(2)
    time.sleep(6)  # the agents rewrite their reports every 5 s
    result['verdict'] = crash_verdict(rig, acknowledged, killed_at, power)


def crash_verdict(rig, acknowledged, killed_at, power):
    logs, reports = stdin_logs(rig.reports), {}
    for path in rig.reports.glob('*.json'):
        try:
            reports[path.stem] = json.loads(path.read_text())
        except (OSError, ValueError):
            pass
    double_messages = double_answers = answers_after = 0
    delivered = set()
    for entries in logs.values():
        uuids = [e.get('uuid') for e in entries if e.get('type') == 'user' and e.get('uuid')]
        answers = [e.get('request_id') for e in entries if e.get('type') == 'control_response' and e.get('request_id')]
        double_messages += len(uuids) - len(set(uuids))
        double_answers += len(answers) - len(set(answers))
        answers_after += sum(1 for e in entries if e.get('type') == 'control_response' and e.get('t', 0) > killed_at)
        delivered.update(uuids)
    db = sqlite3.connect(f'file:{rig.root / "host.sqlite3"}?mode=ro', uri=True, timeout=30)
    try:
        missing_receipt = sum(1 for eid, mid in acknowledged if db.execute(
            'SELECT 1 FROM receipts WHERE sid=? AND mid=?', (eid[3:], mid)).fetchone() is None)
        integrity = db.execute('PRAGMA quick_check').fetchone()[0] if power else None
        epoch = db.execute("SELECT value FROM meta WHERE key='store_epoch'").fetchone()
        indexed = db.execute("SELECT COUNT(*) FROM events WHERE kind='native_frame'").fetchone()[0]
    finally:
        db.close()
    written = sum(r.get('lines', 0) for r in reports.values())
    out = {'acknowledged_sends': len(acknowledged), 'acknowledged_without_receipt': missing_receipt,
           'acknowledged_never_delivered': sum(1 for _, mid in acknowledged if mid not in delivered),
           'message_uuids_delivered_twice': double_messages, 'callback_answers_delivered_twice': double_answers,
           'callback_answers_after_the_kill': answers_after,
           'callbacks_unanswered_at_the_end': sum(r.get('unanswered', 0) for r in reports.values()),
           'stdin_logs': len(logs), 'store_epoch': epoch[0] if epoch else None}
    if power:
        out['quick_check'] = integrity
    else:
        out.update(frames_written=written, frames_indexed=indexed, frames_equal=indexed >= written)
    return out


# --- the full rig (B4, B7, B9, with B1-B6 under the whole load) -----------------------------------------------------
LIVE_ROLES = (('worker', 116), ('helper', 83), ('conductor', 31), ('Manager', 3))  # the 233 live of 2026-11-28 04:00


def live_plan(total):
    """Today's live role mix scaled to ``total`` stand-ins, Managers last (never a streamer); each non-Manager in one
    of ``total // 12`` programs, every one on its own socket."""
    whole = sum(count for _, count in LIVE_ROLES)
    roles = [role for role, count in LIVE_ROLES[:-1] for _ in range(round(count * total / whole))]
    managers = max(1, round(LIVE_ROLES[-1][1] * total / whole))
    roles = (roles + ['worker'] * total)[:total - managers] + ['Manager'] * managers
    programs = max(1, total // 12)

    def plan(index):
        role = roles[index]
        return {'role': role, 'socket_handle': f'[ap:K{index:05d}]',
                **({} if role == 'Manager' else {'program': f'[ap:L{index % programs:05d}]'})}
    return plan, roles


def sampler(rig, samples, stop, every=5):
    def run():
        while not stop.is_set():
            entry = {'t': time.time(), **(proc(rig.host.pid) or {}), 'machine': machine()}
            try:
                entry['newest_event'] = rig.progress()
            except sqlite3.Error:
                pass
            samples.append(entry)
            stop.wait(every)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def settle(rig, seconds=5, socket_path=None):
    """Memory and start facts of the running host after ``seconds`` idle."""
    time.sleep(seconds)
    health = Client(socket_path or rig.socket).call('health')
    return {'rss': proc(rig.host.pid), 'startup': (health.get('load') or {}).get('startup'),
            'warm': {key: len(value) for key, value in (health.get('warm') or {}).items()}}


def quiet(rig, ctx):
    """Each read alone, one at a time, with 500 stand-ins idle: what each costs before any load (B3, B4, B5)."""
    probe = Callers(rig.socket, ctx['sessions'], streaming=ctx['streaming'], managers=ctx['managers'],
                    programs=ctx['programs'])
    client = Client(rig.socket)
    rng = random.Random(3)

    def attempt(work):
        try:
            work()
        except (OSError, HostError, TimeoutError, ValueError):
            pass  # recorded by the probe
    for _ in range(20):
        eid, generation = ctx['sessions'][rng.randrange(len(ctx['sessions']))]
        streamer = ctx['streaming'][rng.randrange(len(ctx['streaming']))]
        attempt(lambda: probe.call(client, 'quiet', 'state', execution_id=eid))
        attempt(lambda: probe.call(client, 'quiet', 'get_context_usage', execution_id=streamer[0],
                                   generation=streamer[1]))
        attempt(lambda: probe.call(client, 'quiet', 'rows_changed', execution_id=streamer[0], scope='main',
                                   since_changed=0, after_seq=-1, limit=100))
    for _ in range(3):
        attempt(lambda: probe.walk(client, 'quiet', 'live', summary=True, live=True))
        attempt(lambda: probe.walk(client, 'quiet', 'managers', summary=True, role='Manager'))
        attempt(lambda: probe.call(client, 'quiet', 'program_activity', since=int((time.time() - 7 * 86400) * 1000)))
    for _ in range(2):
        attempt(lambda: probe.walk(client, 'quiet', 'window7', summary=True, window_days=7))
        attempt(lambda: probe.walk(client, 'quiet', 'quota14full'))
    attempt(lambda: probe.walk(client, 'quiet', 'run_number_all', summary=True, all=True))
    return summarize(probe.calls), probe.calls


def storm(rig, ctx):
    """The whole load at once for ``--seconds``: ``--streaming`` sessions streaming (started together), ``--idle``
    sessions taking one Send a second, and the 200 callers (callers.MIX)."""
    args = rig.args
    callers = Callers(rig.socket, ctx['sessions'], streaming=ctx['streaming'], managers=ctx['managers'],
                      programs=ctx['programs'], scale=args.callers / 200)
    before = rig.call('health')
    window_start = time.time()
    samples, stop = [], threading.Event()
    sampling = sampler(rig, samples, stop)
    stream_sends, started = start_streams(rig, ctx['streaming'], args.seconds)
    callers.start()
    pings, began, index = [], time.monotonic(), 0
    while time.monotonic() - began < args.seconds:
        if samples and samples[-1].get('rss_mb', 0) > args.rss_cap_mb:
            rig.result['stopped_early'] = f"host RSS {samples[-1]['rss_mb']:.0f} MB over the rig's cap"
            break
        eid, generation = ctx['idle'][index % len(ctx['idle'])]
        try:
            pings.append(rig.send(eid, generation, 'rig:ping'))
        except HostError as error:
            pings.append(None)
            rig.result.setdefault('send_errors', []).append(str(error)[:200])
        index += 1
        time.sleep(1)
    window_end = time.time()
    still = callers.stop()
    window_health = rig.call('health')
    time.sleep(6)  # the agents rewrite their reports every 5 s
    reports = rig.agent_reports()
    catch_up = time.monotonic()
    while time.monotonic() - catch_up < 600 and rig.indexed_frames() < rig.agent_reports()['lines']:
        time.sleep(1)
    stop.set()
    sampling.join(10)
    return {'seconds': round(window_end - window_start, 1), 'callers': callers.counts(), 'callers_still_in_a_call': still,
            'mix': [{'kind': kind, 'callers': count, 'every_s': every, 'what': what} for kind, count, every, what in MIX],
            'streams_started': started, 'stream_sends_ms': spread(stream_sends),
            'send_ms': spread([p for p in pings if p is not None]), 'send_failures': sum(p is None for p in pings),
            'agents': reports, 'catch_up_s': round(time.monotonic() - catch_up, 3),
            'window': window(before, window_health, window_start), 'by_kind': summarize(callers.calls, until=window_end),
            'by_verb': by_verb(callers.calls, until=window_end), 'machine': load_note(samples),
            'rss_mb_max': max((s.get('rss_mb', 0) for s in samples), default=None),
            'cpu_fraction': round((samples[-1].get('cpu_s', 0) - samples[0].get('cpu_s', 0))
                                  / max(1e-9, samples[-1]['t'] - samples[0]['t']), 3) if len(samples) > 1 else None,
            'timeline': samples}


def warm_restart(rig, ctx):
    """The host replaced while every stand-in keeps running: drain (SIGTERM), a new host on the same root and
    socket, start to accepting requests (B7), what it adopted, and one Send to an adopted session."""
    rss_before = proc(rig.host.pid)
    drain_s = rig.stop_host()
    start_s, health = rig.start_host()
    found = {key: len(value) for key, value in (health.get('warm') or {}).items()}
    eid, generation = ctx['idle'][0]
    try:
        send_ms = round(rig.send(eid, generation, 'rig:ping'), 3)
    except HostError as error:
        send_ms = f'failed: {str(error)[:200]}'
    after = settle(rig, 10)
    return {'drain_s': drain_s, 'start_s': start_s, 'found_at_start': found, 'first_send_ms': send_ms,
            'startup': (health.get('load') or {}).get('startup'), 'rss_before_mb': (rss_before or {}).get('rss_mb'),
            'after_10s': after}


# @beacon[
#   id=opc@rig.full,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The full scale rig (contract rev 1 §11): history cloned read-only from the live store's shape at 1000 and 100000 records, cold starts, 500 stand-ins in today's live role mix, quiet probes, the storm (150 streaming started together, Sends, 200 callers replaying today's mix) and a warm restart with every stand-in running; B1-B7 and B9 into full.json and full.md.,
# ]
def full(rig):
    """The full rig (contract rev 1 §11): history cloned from the live store's shape, 500 stand-ins, 200 callers."""
    args, result = rig.args, rig.result
    small_root, small_socket = rig.scratch / 'small-state', rig.scratch / 's.sock'
    result['clone_small'] = rig.clone(small_root, args.small)
    start_s, health = rig.start_host(small_root, small_socket)
    result['small'] = {'records': args.small, 'live': 0, 'start_s': start_s, **settle(rig, socket_path=small_socket)}
    result['small']['stop_s'] = rig.stop_host()
    result['clone'] = rig.clone(rig.root, args.records)
    start_s, health = rig.start_host()
    result['cold'] = {'records': args.records, 'live': 0, 'start_s': start_s, **settle(rig)}
    plan, roles = live_plan(args.live)
    sessions, launch_s = rig.launch(args.live, 'live', plan)
    managers = [s for s, role in zip(sessions, roles) if role == 'Manager']
    others = [s for s, role in zip(sessions, roles) if role != 'Manager']
    ctx = {'sessions': sessions, 'managers': managers, 'streaming': others[:args.streaming],
           'idle': others[args.streaming:args.streaming + args.idle] or others[-1:],
           'programs': sorted({plan(i)['program'][4:10] for i in range(args.live) if 'program' in plan(i)})}
    result['live'] = {'count': len(sessions), 'roles': {role: roles.count(role) for role in set(roles)},
                      'launch_s': launch_s, **settle(rig)}
    result['quiet'], calls = quiet(rig, ctx)
    result['quiet_calls'] = len(calls)
    result['storm'] = storm(rig, ctx)
    result['warm_restart'] = warm_restart(rig, ctx)
    result['budgets'] = full_budgets(result)


def full_budgets(result):
    """Each budget's measured value from one full run (p99 unless said otherwise)."""
    s, q, w = result.get('storm') or {}, result.get('quiet') or {}, result.get('warm_restart') or {}
    verbs, window_ = s.get('by_verb') or {}, s.get('window') or {}

    def p99(table, key):
        return (table.get(key) or {}).get('p99')
    out = {
        'B1': {'hook_p99_ms_agent': ((s.get('agents') or {}).get('hook_ms') or {}).get('p99'),
               'permission_p99_ms_agent': ((s.get('agents') or {}).get('permission_ms') or {}).get('p99')},
        'B2': {'send_p99_ms_caller': (s.get('send_ms') or {}).get('p99'), 'send_p99_ms_host': window_.get('send_p99_ms_host')},
        'B3': {'state_p99_ms_quiet': p99(q, 'quiet state'), 'state_p99_ms_storm': p99(verbs, 'state'),
               'count_or_newest_quiet_ms': p99(q, 'quiet walk:quota14full')},
        'B4': {'live_walk_p99_ms_quiet': p99(q, 'quiet walk:live'), 'live_walk_p99_ms_storm': p99(verbs, 'walk:live'),
               'live_walks_complete_storm': f"{(s.get('by_kind') or {}).get('app_live walk:live', {}).get('complete')} of "
                                            f"{(s.get('by_kind') or {}).get('app_live walk:live', {}).get('count')}"},
        'B5': {'list_page_p99_ms_quiet': p99(q, 'quiet list'), 'list_page_p99_ms_storm': p99(verbs, 'list'),
               'list_page_p99_ms_host_storm': (window_.get('verbs') or {}).get('list', {}).get('p99_ms')},
        'B6': {'longest_step_ms_storm': window_.get('longest_step_ms'), 'steps_over_50ms_storm': window_.get('stalls_over_50ms'),
               'busy_fraction_storm': window_.get('busy_fraction')},
        'B7': {'start_s_small_cold': (result.get('small') or {}).get('start_s'),
               'start_s_cold': (result.get('cold') or {}).get('start_s'), 'start_s_warm_500_live': w.get('start_s'),
               'adopted_at_start': (w.get('found_at_start') or {}).get('adopted')},
        'B9': {'rss_mb_small': ((result.get('small') or {}).get('rss') or {}).get('rss_mb'),
               'rss_mb_cold': ((result.get('cold') or {}).get('rss') or {}).get('rss_mb'),
               'rss_mb_500_live': ((result.get('live') or {}).get('rss') or {}).get('rss_mb'),
               'rss_mb_storm_max': s.get('rss_mb_max'),
               'rss_mb_after_warm_restart': (((w.get('after_10s') or {}).get('rss')) or {}).get('rss_mb')},
    }
    return out


def report_full(result):
    tree, budgets = result.get('host_tree') or {}, result.get('budgets') or {}
    s, census = result.get('storm') or {}, (result.get('clone') or {}).get('census') or {}
    load = s.get('machine') or {}
    lines = [f"# Rig full · {time.strftime('%Y-%m-%d %H:%M', time.localtime(result['started_at']))}", '',
             f"- host measured: {tree.get('ref') or tree.get('scripts')} · commit {tree.get('commit')} · tree "
             f"{tree.get('tree') or ('dirty' if tree.get('dirty') else 'clean')}",
             f"- history: {result.get('clone', {}).get('written')} records cloned from the live store's shape "
             f"(read-only census: {census.get('records')} records, {census.get('tombstones')} tombstones, "
             f"{census.get('finished')} finished; clone mean {result.get('clone', {}).get('mean_bytes')} B, written in "
             f"{result.get('clone', {}).get('write_s')} s); small store {result.get('clone_small', {}).get('written')}",
             f"- live: {(result.get('live') or {}).get('count')} stand-ins {(result.get('live') or {}).get('roles')}, "
             f"launched in {(result.get('live') or {}).get('launch_s')} s",
             f"- storm: {s.get('seconds')} s; {result['args'].get('streaming')} streaming (started together: "
             f"{(s.get('streams_started') or {}).get('first_accepted_s')}–{(s.get('streams_started') or {}).get('last_accepted_s')} s), "
             f"{result['args'].get('idle')} taking a Send a second, callers {s.get('callers')}",
             f"- machine during the storm: load average {load.get('loadavg1_mean')} (max {load.get('loadavg1_max')}) · all "
             f"cores busy {load.get('cores_busy_mean')} (max {load.get('cores_busy_max')}) of {load.get('cores')}",
             f"- frames written {(s.get('agents') or {}).get('lines')} · catch-up after the storm {s.get('catch_up_s')} s",
             '', '## Budgets', '']
    for key, value in budgets.items():
        lines.append(f'- **{key}** {json.dumps(value)}')
    lines += ['', '## Quiet: each read alone, 500 stand-ins idle', '', '| read | n | failed | p50 ms | p99 ms | max ms |',
              '|---|---|---|---|---|---|']
    for key, row in (result.get('quiet') or {}).items():
        lines.append(f"| {key} | {row['count']} | {row['failed']} | {row.get('p50')} | {row.get('p99')} | {row.get('max')} |")
    lines += ['', '## The storm, by caller', '', '| caller · call | n | failed | p50 ms | p99 ms | max ms | walks complete |',
              '|---|---|---|---|---|---|---|']
    for key, row in (s.get('by_kind') or {}).items():
        lines.append(f"| {key} | {row['count']} | {row['failed']} | {row.get('p50')} | {row.get('p99')} | {row.get('max')} "
                     f"| {row.get('complete', '')} |")
    w = result.get('warm_restart') or {}
    lines += ['', '## Warm restart with every stand-in running', '',
              f"- drain {w.get('drain_s')} s · start to accepting {w.get('start_s')} s · found at start {w.get('found_at_start')} · "
              f"first Send to an adopted session {w.get('first_send_ms')} ms · startup {w.get('startup')}"]
    if result.get('stopped_early'):
        lines.append(f"\n**Stopped early:** {result['stopped_early']}")
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=('w1', 'full', 'crash', 'powercut'))
    parser.add_argument('--out', required=True)
    parser.add_argument('--streaming', type=int, default=150)
    parser.add_argument('--idle', type=int, default=10)
    parser.add_argument('--seconds', type=float, default=600)
    parser.add_argument('--frame-rate', type=float, default=15)
    parser.add_argument('--hook-every', type=float, default=5)
    parser.add_argument('--permission-every', type=float, default=10)
    parser.add_argument('--host-ref', default=None, help='the git ref whose host is measured (default HEAD)')
    parser.add_argument('--host-scripts', default=None, help="a checkout's scripts folder, as it is on disk")
    parser.add_argument('--reader', choices=('on', 'off'), default=None)
    parser.add_argument('--records', type=int, default=100000, help='full: history records cloned (B7, B9)')
    parser.add_argument('--small', type=int, default=1000, help='full: the small store, for flat start and memory')
    parser.add_argument('--live', type=int, default=500, help='full: stand-ins launched')
    parser.add_argument('--callers', type=int, default=200, help="full: callers replaying today's mix")
    parser.add_argument('--rss-cap-mb', type=float, default=24000, help="full: stop the storm if the host's RSS passes this")
    parser.add_argument('--rows', choices=('inline', 'file'), default=None, help="R1's rows mode for the scratch host")
    parser.add_argument('--sync', choices=('inline', 'group'), default=None, help="R2's sync mode for the scratch host")
    parser.add_argument('--kill-after', type=float, default=20, help='crash, powercut: seconds of streaming before the kill')
    parser.add_argument('--split', action='store_true', help="time every core step and commit (CPU and off-CPU)")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rig = Rig(args)
    try:
        {'w1': w1, 'full': full, 'crash': crash, 'powercut': lambda rig: crash(rig, power=True)}[args.mode](rig)
    except BaseException as error:
        rig.result['error'] = f'{type(error).__name__}: {error}'
        raise
    finally:
        rig.close()
        (out / f'{args.mode}.json').write_text(json.dumps(rig.result, indent=1, default=str))
        if 'budgets' in rig.result:
            (out / f'{args.mode}.md').write_text((report_full if args.mode == 'full' else report)(rig.result))
        elif 'verdict' in rig.result:
            (out / f'{args.mode}.md').write_text(f"# Rig {args.mode}\n\n- host: {rig.result.get('host_tree')}\n- kill: "
                                                 f"{rig.result.get('kill')}\n- restart: {rig.result.get('restart')}\n"
                                                 f"- cut back: {rig.result.get('cut_back')}\n- verdict: "
                                                 f"{json.dumps(rig.result['verdict'])}\n")
        (out / 'host.log').write_bytes((rig.scratch / 'host.log').read_bytes()[-200000:])
    return 0


if __name__ == '__main__':
    sys.exit(main())
