"""The scale rig's driver (contract rev 1 [ap:HHYXMF] §11): a scratch host, stand-in agents, measurements.

``full`` is the whole rig, today's host as the "before" column: a history of ``--records`` (100,000) cloned from the
live store's record shape (``clone.py``: read-only, inert copies) and a small one of ``--small`` (1,000), so start
and memory are measured flat against history; ``--live`` (500) stand-ins in today's live role mix; each read alone
first (the quiet probes: B3, B4, B5 before load); then **the storm** for ``--seconds``: ``--streaming`` sessions
streaming (started together), ``--idle`` sessions taking one Send a second, and ``--callers`` (200) callers
replaying the mix of reads after lines C and D (``callers.MIX``), with B1, B2, B4, B5 and B6 measured under all of it; then a warm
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

``b10`` is B10 (the Reader stopped, then frozen for 60 s, under a continuing read storm with slow and abandoned
callers): the full rig's history and 500 stand-ins on a host started with line B's Reader on (``--reader on``, the
scratch start override), its first card build awaited; the quiet probes with the questions; then the whole load
(``--streaming`` streaming, the 200 callers, one Send a second) while line B's four cases
(``scripts/test_claude_reader_kit.py``: stopped, frozen ``--freeze`` s, flooded by ``--flood`` callers at once, slow and
abandoned callers) run in turn, each its own phase beside a baseline, a recovery and a tail. Per phase: B1 at the
stand-ins, B2's Send, B3's ``session`` and B4's live set as cards from a probe in its own process (``Probe``), B3-B5
of the mix at the callers through the Reader (B3 also its ``seat_facts`` and ``quota``, B5 its question pages and the
App's held rows' ``changes`` pages beside v1's) and every verb there, B6 from the host's slow steps, the Reader's
hand-offs, refusals, restarts and answers a second, where its work went by caller kind (count × quiet cost:
``work_share``), the CPU of the core, the Reader and the rig, and line B's own core probe beside it. Then the
write-ahead log 20 and 30 s after the run (every frame checkpointed and the log still, item 33). ``b10.json``,
``b10.md``. After the Reader's own stopped, frozen and recovered phases come line B leg 5's door's (DECISION
[ap:QEPPTB] postcondition 5): ``door_stopped`` and ``door_frozen`` (the kit's ``case_door_stopped(sock)`` and
``case_door_frozen(sock, freeze, during=...)``), then one ``door_recovered``, B1, B2 and B6 judged in each and what
each case stranded beside what the callers saw; a host whose ``health.reader.door`` names no door, or a kit without
both cases, records both phases as "no door on this host" and runs neither.

**B3-B5 at the host** (§11: "99th percentile at the host"; b10 and reader, per phase): the host's own ``answer``
stage per kind from ``health.reader.stages`` (that phase's delta) plus the accept, its packet sent until the core's
front door took it, which no host stamp sees: a one-thread probe in its own process (``AcceptProbe``) matched to the
scratch host's per-request trace (``--trace on``, the default), as line B leg 4 measured it; beside it what the
callers saw, the host's ``drain`` (the callers' own receive) and the probe's end to end (``at_host``; ``at-host.md``).
On a host without stages each kind is judged at the callers, as before, and the table says so.

**The callers' shape** (``--callers-shape``): ``processes`` (the default) runs the mix's callers as the real ones run:
the Manager App's kinds as threads of one process, each script caller a single-threaded process of its own living as
its script does (``callers.CallerProcesses``), so no caller's receive waits on another's interpreter lock;
``threads`` is every caller a thread of the rig's own process, the shape before, kept for a before and after.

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
from callers import (HELD_PROBE_SINCE, MIX, NOW_DAYS, CallerProcesses, Callers, by_verb, spread,  # noqa: E402
                     summarize)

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
        self.profile_path = self.scratch / 'reader-profile.json'  # reader mode: the Reader's own profile
        self.client = Client(self.socket)
        self.host = None
        self.log = open(self.scratch / 'host.log', 'ab')
        self.sessions = []   # (execution_id, generation)
        self.result = {'mode': args.mode, 'started_at': time.time(), 'args': vars(args), 'budget_ms': BUDGET_MS,
                       'machine_at_start': machine()}
        # This run's own copies: an edit to the rig or the host during a run never reaches it.
        self.rig_dir = self.scratch / 'rig'
        self.rig_dir.mkdir()
        for name in ('agent.py', 'host_main.py', 'clone.py', 'callers.py'):
            shutil.copy2(HERE / name, self.rig_dir / name)
        self.reader_pids = set()  # the scratch host's fork parent and Readers, as its own health named them
        self.host_scripts, self.result['host_tree'] = host_tree(self.scratch, getattr(args, 'host_ref', None),
                                                                getattr(args, 'host_scripts', None))
        # b10 and reader: the scratch host's per-request trace (line B's CLAUDE_HOST_READER_TRACE), on ext4 beside the
        # run, so the accept probe's requests are matched to the host's own stamps (at_host)
        self.trace_dir = self.scratch / 'trace'
        self.tracing = getattr(args, 'trace', 'off') == 'on' and args.mode in ('b10', 'reader')
        self.callers = self.accept_probe = None  # the load's callers and the accept probe: stopped by close() too

    def call(self, method, **params):
        return self.client.call(method, **params)

    def start_host(self, root=None, socket_path=None, limit=1800, extra=()):
        """Start a scratch host and answer ``(seconds from spawn to its first health answer, that health)``: start
        to accepting requests (B7). ``extra`` adds rig-host flags (powercut's restart: ``--boot-id``)."""
        root, socket_path = root or self.root, socket_path or self.socket
        argv = [sys.executable, '-X', 'utf8', str(self.rig_dir / 'host_main.py'), '--state-root', str(root),
                '--socket-path', str(socket_path), '--reports', str(self.reports),
                '--host-scripts', str(self.host_scripts),
                *(['--reader', self.args.reader] if getattr(self.args, 'reader', None) else []),
                *(['--rows', self.args.rows] if getattr(self.args, 'rows', None) else []),
                *(['--split'] if getattr(self.args, 'split', False) else []),
                *(['--sync', self.args.sync] if getattr(self.args, 'sync', None) else []),
                *(['--freeze-file', str(self.scratch / 'freeze.json')] if self.args.mode == 'powercut' else []),
                *(['--profile-reader', str(self.profile_path)] if self.args.mode == 'reader' else []),
                '--frame-rate', str(self.args.frame_rate), '--hook-every', str(self.args.hook_every),
                '--permission-every', str(self.args.permission_every), *extra]
        env = None
        if self.tracing:  # read by the Reader's front, forked from this host's fork parent
            self.trace_dir.mkdir(exist_ok=True)
            env = {**os.environ, 'CLAUDE_HOST_READER_TRACE': str(self.trace_dir)}
        started = time.monotonic()
        self.host = subprocess.Popen(argv, stdout=self.log, stderr=self.log, start_new_session=True, env=env)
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

    def remember_reader(self, health):
        """Note the fork parent's and the Reader's pids from one of this rig's own host's ``health`` answers, so
        ``close`` can make sure they followed the host out (never a pid by pattern)."""
        reader = (health or {}).get('reader') or {}
        self.reader_pids.update(pid for pid in (reader.get('pid'), reader.get('fork_parent_pid')) if pid)

    def close(self):
        if self.callers is not None and not self.callers.stop_event.is_set():  # a run that raised mid-load
            self.callers.stop(join=5)
        if self.accept_probe is not None:
            self.accept_probe.stop()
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
        # The Reader and its fork parent end on the host's end-of-file; one left behind (a Reader stopped by a case
        # the run never resumed) is ended by its exact pid, only while its comm says it is one.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(Path(f'/proc/{pid}').exists() for pid in self.reader_pids):
            time.sleep(.2)
        for pid in self.reader_pids:
            try:
                if Path(f'/proc/{pid}/comm').read_text().strip() in ('claude-reader', 'claude-forker'):
                    os.kill(pid, signal.SIGCONT)
                    os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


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
    """The streaming window alone, from two health answers: steps over 50 ms, the longest (each marked with the
    milliseconds of garbage collection inside it, ``gc_ms``), the thread's busy share, each verb's count and bucketed
    p99 in the window (the host's own clock), and the core's collections in it (``gc``, from the rig host's
    ``rig_gc``)."""
    from claude_headless.metrics import BUCKETS_MS, bucket_p
    b, a = before.get('slow_steps') or {}, after.get('slow_steps') or {}
    inside = [entry for entry in a.get('recent') or [] if entry.get('at', 0) >= start]
    collected = gc_window(before, after, start)
    every = [entry for entry in (after.get('rig_gc') or {}).get('long') or [] if entry.get('at', 0) >= start]
    for entry in inside:
        entry['gc_ms'] = gc_inside(every, entry['at'] - entry['ms'] / 1000, entry['at'])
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
            'verbs': verbs, 'send_p99_ms_host': (verbs.get('send') or {}).get('p99_ms'), 'buckets_ms': list(BUCKETS_MS),
            'gc': collected}


def gc_window(before, after, start):
    """The core's garbage collections between two health answers (the rig host's ``rig_gc``): collections and
    milliseconds by generation, and every collection of 20 ms or more that ended in the window; None from a host
    without the recorder."""
    b, a = before.get('rig_gc'), after.get('rig_gc')
    if not a:
        return None
    b = b or {'collections': [0, 0, 0], 'ms': [0.0, 0.0, 0.0]}
    long = [entry for entry in a.get('long') or [] if entry.get('at', 0) >= start]
    return {'collections': [x - y for x, y in zip(a['collections'], b['collections'])],
            'ms': [round(x - y, 1) for x, y in zip(a['ms'], b['ms'])],
            'max_ms': max((entry['ms'] for entry in long), default=0), 'over_50ms': sum(e['ms'] >= 50 for e in long),
            'long': sorted(long, key=lambda entry: -entry['ms'])[:10], 'long_ms': a.get('long_ms'),
            'frozen': a.get('frozen'), 'thresholds': a.get('thresholds')}


def gc_total(phases):
    """Every phase's collections together (``window``'s ``gc``), the frozen count as the last phase saw it."""
    parts = [phase['window']['gc'] for phase in phases if (phase.get('window') or {}).get('gc')]
    if not parts:
        return None
    return {'collections': [sum(part['collections'][i] for part in parts) for i in range(3)],
            'ms': [round(sum(part['ms'][i] for part in parts), 1) for i in range(3)],
            'max_ms': max(part['max_ms'] for part in parts), 'over_50ms': sum(part['over_50ms'] for part in parts),
            'frozen': parts[-1].get('frozen')}


def gc_line(collected):
    """One report line of a window's collections: by generation, the longest, how many of 50 ms or more."""
    if not collected:
        return 'not recorded (a host without the rig recorder)'
    return (f"{collected['collections']} collections by generation, {collected['ms']} ms; longest "
            f"{collected['max_ms']} ms, {collected['over_50ms']} of 50 ms or more; {collected.get('frozen')} objects "
            f"frozen out of the collector's walk (gc.freeze)")


def gc_inside(long, began, ended):
    """Milliseconds of these long collections that fell inside one step (``[began, ended]``, wall clock)."""
    total = 0.0
    for entry in long:
        start = entry['at'] - entry['ms'] / 1000
        total += max(0.0, min(ended, entry['at']) - max(began, start)) * 1000
    return round(total, 1)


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
             f"- the core's garbage collections in the window: {gc_line((result.get('window') or {}).get('gc'))}",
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
    cut, cut_bytes, missing, outside, cuts = 0, 0, 0, 0, []
    for name, length in lengths.items():
        path = (rig.root / name).resolve()
        if rig.root.resolve() not in path.parents:
            outside += 1
            continue  # only this rig's own scratch files, never a path outside its root
        if not path.is_file():
            missing += 1
            continue
        size = path.stat().st_size
        cuts.append({'file': name, 'durable': int(length), 'size': size, 'cut': max(0, size - int(length))})
        if size > int(length):
            os.truncate(path, int(length))
            cut, cut_bytes = cut + 1, cut_bytes + size - int(length)
    wal = next((entry for entry in cuts if entry['file'].endswith('host.sqlite3-wal')), None)
    return {'cut': cut, 'files': len(lengths), 'bytes_cut': cut_bytes, 'missing': missing, 'outside_root': outside,
            'shorter_than_durable': sum(1 for entry in cuts if entry['size'] < entry['durable']), 'wal': wal,
            'largest': sorted(cuts, key=lambda entry: -entry['cut'])[:5]}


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
    workers = [threading.Thread(target=sender, args=(i,), daemon=True) for i in range(args.senders)]
    workers.append(threading.Thread(target=watch, daemon=True))
    for worker in workers:
        worker.start()
    time.sleep(args.kill_after)
    # A power cut on a host whose Syncer runs is cut exactly: SIGUSR1 makes the rig's host freeze the Syncer, write
    # its durable map and kill itself (host_main.exact_cut), so no sync falls between the map and the death. Today's
    # host (no Syncer), and every crash, is killed with SIGKILL.
    freeze_file = rig.scratch / 'freeze.json'
    exact = power and (health_seen.get('sync') or {}).get('mode') == 'group'
    killed_at, pid = time.time(), rig.host.pid
    result['machine_at_kill'] = machine()
    os.kill(pid, signal.SIGUSR1 if exact else signal.SIGKILL)  # the exact PID of this rig's own host
    try:
        rig.host.wait(30)
    except subprocess.TimeoutExpired:
        os.kill(pid, signal.SIGKILL)
        rig.host.wait(60)
        result['exact_cut_timed_out'] = True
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
        frozen = json.loads(freeze_file.read_text()) if exact and freeze_file.exists() else None
        result['cut_back'] = cut_back(rig, frozen or health_seen.get('sync'))
        result['cut_back']['exact'] = frozen is not None  # else the last health.sync sampled (up to 1 s old)
        if frozen is not None:
            result['cut_back']['freeze'] = {key: frozen.get(key) for key in ('checkpoint_lock', 'in_cycle', 'frozen_ms')}
        result['sessions'] = list(rig.sessions)
        rig.sessions = []  # the stand-ins are gone; close() has nothing to end
    # After an imitated power cut the restarted host sees a new boot id, as after a real one (R2.6: store_epoch).
    start_s, health = rig.start_host(extra=('--boot-id', f'rig-powercut-{uuid.uuid4().hex[:12]}') if power else ())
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
        # Every acknowledged Send's receipt state now, and apart, those its stand-in never read (a power cut kills
        # the CLI too).
        receipts, undelivered, undelivered_detail = {}, {}, []
        for eid, mid in acknowledged:
            row = db.execute('SELECT body FROM receipts WHERE sid=? AND mid=?', (eid[3:], mid)).fetchone()
            body = json.loads(row[0]) if row else {}
            status = body.get('status') if row else 'no receipt'
            receipts[status] = receipts.get(status, 0) + 1
            if mid not in delivered:
                undelivered[status] = undelivered.get(status, 0) + 1
                if len(undelivered_detail) < 10:  # kept for diagnosis: the rig's scratch store is removed after
                    record = db.execute('SELECT record FROM sessions WHERE sid=?', (eid[3:],)).fetchone()
                    record = json.loads(record[0]) if record else {}
                    undelivered_detail.append({
                        'execution_id': eid, 'mid': mid, 'receipt': {key: body.get(key) for key in (
                            'status', 'durable', 'written', 'acknowledged', 'started', 'completed', 'queued',
                            'priority', 'kind')},
                        'record': {'state': record.get('state'), 'owner': record.get('owner'),
                                   'pending': mid in (record.get('pending_message_uuids') or []),
                                   'pending_count': len(record.get('pending_message_uuids') or []),
                                   'pending_recovery': record.get('pending_recovery')}})
        integrity = db.execute('PRAGMA quick_check').fetchone()[0] if power else None
        epoch = db.execute("SELECT value FROM meta WHERE key='store_epoch'").fetchone()
        indexed = db.execute("SELECT COUNT(*) FROM events WHERE kind='native_frame'").fetchone()[0]
    finally:
        db.close()
    written = sum(r.get('lines', 0) for r in reports.values())
    out = {'acknowledged_sends': len(acknowledged), 'acknowledged_without_receipt': missing_receipt,
           'acknowledged_never_delivered': sum(1 for _, mid in acknowledged if mid not in delivered),
           'never_delivered_receipts': undelivered, 'receipts_of_acknowledged': receipts,
           'never_delivered_detail': undelivered_detail,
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


def sampler(rig, samples, stop, every=5, extra=None):
    """The host's memory and CPU, the machine's load and the store's progress every ``every`` seconds (plus
    ``extra()``'s readings, which must be cheap)."""
    def run():
        while not stop.is_set():
            entry = {'t': time.time(), **(proc(rig.host.pid) or {}), 'machine': machine()}
            try:
                entry['newest_event'] = rig.progress()
            except sqlite3.Error:
                pass
            if extra is not None:
                entry.update(extra())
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


def quiet(rig, ctx, questions=False):
    """Each read alone, one at a time, with 500 stand-ins idle: what each costs before any load (B3, B4, B5); with
    ``questions`` (a host that announces them) also B3's ``session`` and B4's live set as cards, ``health``, the
    questions the mix asks after line C (``seat_facts`` and ``quota``; ``inventory`` by socket, by role and by fault;
    v1's NOW window) and a full page of ``changes`` as summaries (the App's held rows follow them, line D)."""
    probe = Callers(rig.socket, ctx['sessions'], streaming=ctx['streaming'], managers=ctx['managers'],
                    programs=ctx['programs'], sockets=ctx.get('sockets', ()))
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
    attempt(lambda: probe.walk(client, 'quiet', 'running_all', summary=True, all=True))
    if questions:
        for _ in range(20):
            eid, _ = ctx['sessions'][rng.randrange(len(ctx['sessions']))]
            attempt(lambda: probe.call(client, 'quiet', 'session', id=eid, fields='card'))
        for _ in range(5):
            attempt(lambda: probe.call(client, 'quiet', 'live', fields='card', limit=500))
            attempt(lambda: probe.call(client, 'quiet', 'health'))
        sockets = ctx.get('sockets') or probe.sockets
        for index in range(10):
            attempt(lambda: probe.call(client, 'quiet', 'seat_facts', socket=sockets[index * 37 % len(sockets)]))
            attempt(lambda: probe.call(client, 'quiet', 'quota'))
            attempt(lambda: probe.walk(client, 'quiet', 'socket_cards', 'inventory', by='socket',
                                       value=sockets[index * 37 % len(sockets)], fields='card'))
        for _ in range(3):
            attempt(lambda: probe.walk(client, 'quiet', 'managers_role', 'inventory', by='role', value='Manager',
                                       fields='summary'))
            attempt(lambda: probe.walk(client, 'quiet', 'faults', 'inventory', by='fault', fields='summary'))
            attempt(lambda: probe.walk(client, 'quiet', 'now_window', summary=True, window_days=NOW_DAYS))
        try:  # the store's version (an answer with no rows), then the 100 newest changes: one full page
            version = client.request('changes', deadline=time.monotonic() + 12, since=HELD_PROBE_SINCE, fields='card',
                                     limit=1).get('version')
        except (OSError, HostError, TimeoutError, ValueError, AttributeError):
            version = None
        if type(version) is int:
            for _ in range(10):
                attempt(lambda: probe.call(client, 'quiet', 'changes', since=max(0, version - 100), fields='summary'))
    return summarize(probe.calls), probe.calls


def storm(rig, ctx):
    """The whole load at once for ``--seconds``: ``--streaming`` sessions streaming (started together), ``--idle``
    sessions taking one Send a second, and the 200 callers (callers.MIX)."""
    args = rig.args
    callers = mix_callers(rig, ctx)
    held_warm = callers.warm()  # the App's held rows, filled before the load (line D's four-tab proof does so)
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
            'held_warm': held_warm, 'callers_shape': callers.describe(),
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
#   comment=The full scale rig (contract rev 1 §11): history cloned read-only from the live store's shape at 1000 and 100000 records, cold starts, 500 stand-ins in today's live role mix, quiet probes, the storm (150 streaming started together, Sends, 200 callers replaying the mix after lines C and D, the App's held rows warmed first) and a warm restart with every stand-in running; B1-B7 and B9 into full.json and full.md.,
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
    health, result['cold']['first_build_s'] = serving(rig, rig.call('health'))  # the mix asks the questions
    plan, roles = live_plan(args.live)
    sessions, launch_s = rig.launch(args.live, 'live', plan)
    managers = [s for s, role in zip(sessions, roles) if role == 'Manager']
    others = [s for s, role in zip(sessions, roles) if role != 'Manager']
    ctx = {'sessions': sessions, 'managers': managers, 'streaming': others[:args.streaming],
           'idle': others[args.streaming:args.streaming + args.idle] or others[-1:],
           'programs': sorted({plan(i)['program'][4:10] for i in range(args.live) if 'program' in plan(i)}),
           'sockets': [plan(i)['socket_handle'] for i in range(len(sessions))]}
    result['live'] = {'count': len(sessions), 'roles': {role: roles.count(role) for role in set(roles)},
                      'launch_s': launch_s, **settle(rig)}
    result['quiet'], calls = quiet(rig, ctx, questions=health.get('questions') == 1)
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
               'count_or_newest_quiet_ms': p99(q, 'quiet walk:quota14full'),
               'seat_facts_p99_ms_quiet': p99(q, 'quiet seat_facts'), 'quota_p99_ms_quiet': p99(q, 'quiet quota'),
               'seat_facts_p99_ms_storm': p99(verbs, 'seat_facts'), 'quota_p99_ms_storm': p99(verbs, 'quota')},
        'B4': {'live_walk_p99_ms_quiet': p99(q, 'quiet walk:live'), 'live_walk_p99_ms_storm': p99(verbs, 'walk:live'),
               'live_walks_complete_storm': f"{(s.get('by_kind') or {}).get('app_live walk:live', {}).get('complete')} of "
                                            f"{(s.get('by_kind') or {}).get('app_live walk:live', {}).get('count')}"},
        'B5': {'list_page_p99_ms_quiet': p99(q, 'quiet list'), 'list_page_p99_ms_storm': p99(verbs, 'list'),
               'list_page_p99_ms_host_storm': (window_.get('verbs') or {}).get('list', {}).get('p99_ms'),
               'question_page_p99_ms_quiet': p99(q, 'quiet inventory'),
               'question_page_p99_ms_storm': p99(verbs, 'inventory')},
        'B6': {'longest_step_ms_storm': window_.get('longest_step_ms'), 'steps_over_50ms_storm': window_.get('stalls_over_50ms'),
               'busy_fraction_storm': window_.get('busy_fraction'), 'gc_storm': gc_line(window_.get('gc')),
               'longest_step_gc_ms_storm': ((window_.get('longest_steps') or [{}])[0]).get('gc_ms')},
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


# --- B10: the Reader stopped, frozen, flooded and fed slow and abandoned callers under the whole load -----------------
B10_CASES = ('baseline', 'stopped', 'frozen', 'flooded', 'slow_and_abandoned')  # the phases B1, B2 and B6 must hold in
FLOOD = {'method': 'replay', 'params': {'limit': 100}}     # line B's own storm packet (test_claude_reader_failures.py)
SLOW = {'method': 'replay', 'params': {'limit': 500}}      # and its large reply, which a slow caller never reads


def wal_bytes(root):
    try:
        return os.stat(Path(root) / 'host.sqlite3-wal').st_size
    except OSError:
        return None


class Probe:
    """``callers.probe_until_eof`` (B2's Sends, B3's ``session``, B4's live set as cards) in a process of its own,
    from this run's copy of ``callers.py``; ``stop()`` closes its stdin, ``entries()`` reads what it measured."""

    def __init__(self, rig, idle, sessions, every=1.0):
        self.path = rig.scratch / 'probe.jsonl'
        code = ('import json, sys; sys.path[:0] = [sys.argv[2], sys.argv[3]]; import callers; '
                'print(json.dumps(callers.probe_until_eof(*json.loads(sys.argv[1]))))')
        params = [str(rig.socket), [list(entry) for entry in idle], [eid for eid, _ in sessions], str(self.path), every]
        self.proc = subprocess.Popen([sys.executable, '-I', '-c', code, json.dumps(params), str(rig.rig_dir),
                                      str(HERE.parent)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def stop(self, timeout=60):
        try:
            out, _ = self.proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            out, _ = self.proc.communicate()
        lines = (out or '').strip().splitlines()
        return json.loads(lines[-1]) if lines else {'exit': self.proc.returncode}

    def entries(self):
        found = []
        for line in self.path.read_text().splitlines() if self.path.exists() else []:
            try:
                found.append(json.loads(line))
            except ValueError:
                pass
        return found


def agent_answers(rig):
    """Every callback answer the stand-ins timed, with the wall time it arrived: ``{'hook': [(t, ms)], ...}``."""
    out = {'hook': [], 'permission': []}
    for path in rig.reports.glob('*.json'):
        try:
            body = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        for kind in out:
            out[kind] += list(zip(body.get(kind + '_t') or [], body.get(kind + '_ms') or []))
    return out


def tally(errors):
    """Failures by kind: the error's type, the text before its first colon."""
    counts = {}
    for error in errors:
        key = (error or 'unknown').split(':', 1)[0]
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: -item[1]))


def mix_callers(rig, ctx):
    """The mix's callers in this run's shape (``--callers-shape``): ``processes`` (the default: each caller runs as
    the real one does, ``callers.CallerProcesses``) or ``threads`` (every caller a thread of this process: the shape
    before line F leg 9, kept for a before and after). Remembered on the rig, so ``close`` stops a load cut short."""
    kwargs = {'streaming': ctx['streaming'], 'managers': ctx['managers'], 'programs': ctx['programs'],
              'sockets': ctx.get('sockets', ()), 'scale': rig.args.callers / 200}
    if getattr(rig.args, 'callers_shape', 'processes') == 'threads':
        rig.callers = Callers(rig.socket, ctx['sessions'], **kwargs)
    else:
        rig.callers = CallerProcesses(rig.socket, ctx['sessions'], scratch=rig.scratch / 'callers',
                                      paths=(rig.rig_dir, HERE.parent), **kwargs)
    return rig.callers


# --- B3-B5 at the host (§11: "99th percentile at the host unless said otherwise"; line F leg 9) ------------------------
# The kinds B3-B5 bound, by the host's stage kinds (the request's verb): B3 one session, a count, a newest value; B4
# the live set as cards; B5 any page of up to 100 rows (a v1 page, a question page, a changes page, a conversation's
# rows_changed page of 100).
AT_HOST = (('state', 'B3', 10), ('session', 'B3', 10), ('seat_facts', 'B3', 10), ('quota', 'B3', 10),
           ('live', 'B4', 50), ('list', 'B5', 50), ('inventory', 'B5', 50), ('changes', 'B5', 50),
           ('rows_changed', 'B5', 50))


class AcceptProbe:
    """``callers.accept_probe_until_eof`` in a process of its own beside the callers (b10 and reader, the trace on):
    one thread, one request at a time, so the accept it measures carries no caller's interpreter-lock wait;
    ``stop()`` closes its stdin; ``matched()`` pairs its requests with the scratch host's trace (``accept_matched``)."""

    def __init__(self, rig, live_ids, idle, every=0.1):
        self.path, self.trace_dir, self.result = rig.scratch / 'accept-probe.jsonl', rig.trace_dir, None
        code = ('import json, sys; sys.path[:0] = [sys.argv[2], sys.argv[3]]; import callers; '
                'callers.accept_probe_until_eof(*json.loads(sys.argv[1]))')
        params = [str(rig.socket), list(live_ids), [list(entry) for entry in idle], str(self.path), every]
        self.proc = subprocess.Popen([sys.executable, '-I', '-c', code, json.dumps(params), str(rig.rig_dir),
                                      str(HERE.parent)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)

    def stop(self, timeout=30):
        if self.result is None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:  # this rig's own probe, by its exact pid
                self.proc.kill()
                self.proc.wait(10)
            self.result = {'pid': self.proc.pid, 'exit': self.proc.returncode}
        return self.result

    def matched(self, keep=None):
        """Its requests, each with its trace row (``host``), and the summary; ``keep`` (a folder) gets a copy of them
        (``accept-probe.jsonl``) for a later reading."""
        pid, requests = accept_matched(self.trace_dir, self.path)
        if keep is not None:
            with open(Path(keep) / 'accept-probe.jsonl', 'w') as handle:
                for entry in requests:
                    handle.write(json.dumps(entry) + '\n')
        summary = {**(self.result or {}), 'probe_pid': pid, 'requests': len(requests),
                   'matched': sum(entry.get('host') is not None for entry in requests),
                   'failed': sum(not entry.get('ok') for entry in requests)}
        return requests, summary


def stage_delta(after, before=None, fractions=(0.5, 0.99)):
    """What ``health.reader.stages`` gained from ``before`` to ``after`` (one phase's requests), per kind and stage:
    ``{n, p50, p99}``, each the upper bound in ms of the bucket holding it (``'>LAST'`` past the last bound): line B's
    ``reader.stage_summary`` reading, kept here so the rig reads any host's histograms without importing its Reader
    (``test_rig.py`` holds the two equal). None when ``after`` has no stages: a host before line B's leg 4."""
    if not isinstance(after, dict) or not isinstance(after.get('by_kind'), dict) or not after.get('bounds_ms'):
        return None
    bounds = list(after['bounds_ms'])
    old = (before.get('by_kind') or {}) if isinstance(before, dict) else {}
    out = {}
    for kind, rows in after['by_kind'].items():
        for stage, counts in rows.items():
            prior = (old.get(kind) or {}).get(stage) or []
            counts = [count - (prior[index] if index < len(prior) else 0) for index, count in enumerate(counts)]
            total = sum(counts)
            if total <= 0:
                continue
            row = {'n': total}
            for fraction in fractions:
                need, seen = fraction * total, 0
                for index, count in enumerate(counts):
                    seen += count
                    if seen >= need:
                        row[f'p{round(fraction * 100):g}'] = bounds[index] if index < len(bounds) else f'>{bounds[-1]}'
                        break
            out.setdefault(kind, {})[stage] = row
    return out


def ms_between(begin, end):
    return None if begin is None or end is None else round(max(0.0, (end - begin) * 1000), 3)


def accept_matched(trace_dir, path):
    """The accept probe's requests (its file at ``path``), each with the scratch host's trace row for it (``host``;
    None for a core verb, a refusal, or a row the front never wrote): the rows of ``trace_dir``'s ``front-*.jsonl``
    whose ``peer`` is the probe's pid, in order of ``took``, each matched to the probe's request it falls inside (one
    thread, one request at a time; line B leg 4's matching). Answers ``(the probe's pid, its requests)``."""
    pid, requests = None, []
    if Path(path).exists():
        for line in Path(path).read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if 'probe_pid' in row:
                pid = row['probe_pid']
            elif 'k' in row:
                requests.append(row)
    mine = []
    if pid is not None and Path(trace_dir).is_dir():
        needle = f'"peer":{pid},'
        for found in sorted(Path(trace_dir).glob('front-*.jsonl')):
            with open(found, errors='replace') as handle:
                for line in handle:
                    if needle in line:
                        try:
                            mine.append(json.loads(line))
                        except ValueError:
                            pass  # a line cut short by a front that was killed
    def took(row):
        return row.get('took') if row.get('took') is not None else row.get('at')
    mine = sorted((row for row in mine if took(row) is not None), key=took)
    index = 0
    for entry in requests:
        entry['host'] = None
        if entry.get('t0') is None:
            continue
        while index < len(mine) and took(mine[index]) < entry['t0']:
            index += 1
        if index < len(mine) and took(mine[index]) <= (entry.get('tx') or entry['t0']):
            entry['host'] = mine[index]
            index += 1
    return pid, requests


def accept_window(requests, start, end):
    """The accept probe's requests that began in ``[start, end)``: ``accept_ms``, its packet sent until the core took
    it (every Reader request the trace matched: the accept does not depend on the kind, which is known only after
    it), and per kind the probe's own end to end (connect to close, ``e2e``), the host's whole time for its requests
    (sent until the last reply byte written: accept plus answer, ``host``) and its accept; ``core_ms``: a core verb's
    packet sent until its first reply byte (the core's accept and answer, one stretch: never handed off, never traced)."""
    inside = [entry for entry in requests if start <= (entry.get('wall') or 0) < end]
    accepts, kinds, core, errors = [], {}, {}, []
    for entry in inside:
        if not entry.get('ok'):
            errors.append(entry.get('e'))
            continue
        kind, host = entry['k'], entry.get('host')
        slot = kinds.setdefault(kind, {'e2e': [], 'host': [], 'accept': []})
        slot['e2e'].append(ms_between(entry.get('t0'), entry.get('tx')))
        if host is not None:
            accept = ms_between(entry.get('ts'), host.get('took') if host.get('took') is not None else host.get('at'))
            accepts.append(accept)
            slot['accept'].append(accept)
            slot['host'].append(ms_between(entry.get('ts'), host.get('written')))
        elif kind in CORE_VERBS:
            core.setdefault(kind, []).append(ms_between(entry.get('ts'), entry.get('tf')))

    def known(values):
        return [value for value in values if value is not None]
    return {'requests': len(inside), 'failed': len(errors), 'errors': tally(errors), 'matched': len(accepts),
            'accept_ms': spread(known(accepts)),
            'by_kind': {kind: {key: spread(known(values)) for key, values in slot.items()}
                        for kind, slot in sorted(kinds.items())},
            'core_ms': {kind: spread(known(values)) for kind, values in sorted(core.items())}}


# @beacon[
#   id=opc@rig.at_host,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=§11's B3-B5 at the host for one phase (line B leg 4's recommendation): per kind the host's own answer stage p99 (take() to the reply's last byte, from that phase's health.reader.stages delta) plus the accept a one-thread probe in its own process measured (its packet sent until take(), matched to the scratch host's trace), judged against the kind's budget (AT_HOST), beside the callers' p99, the host's drain (the callers' own receive) and the probe's end to end; on a host with no stages every kind is judged at the callers and the source says so.,
# ]
def at_host(stages, callers, accept, bounds=()):
    """§11's B3-B5 "at the host" over one phase, per kind: the host's own ``answer`` (``stages``, that phase's
    ``stage_delta``: take() until the reply's last byte written, every request the host timed, its p99 the upper bound
    of the histogram bucket holding it) plus the ``accept`` the one-thread probe measured in it (its p99 over every
    Reader request it sent: the packet sent until take()), judged against each kind's budget (``AT_HOST``; a kind
    beyond them is shown, unjudged). The answer's p99 lies in its bucket (the bound below it, the bound): ``held``
    when the bucket's top plus the accept is within the budget, missed when even its bottom plus the accept is not,
    and else ``edge`` (the bucket straddles the budget, which the histogram cannot tell; ``bounds``, the host's
    ``bounds_ms``, name the buckets; without them the top is read as exact). An answer over its budget misses
    whatever the accept; one within it with no accept measured in the phase is unjudged. Beside it: ``callers``
    (``{kind: spread}``, what the callers saw), the host's ``drain`` (the last byte written until the caller hung up:
    its own receive), the queue, and the probe's own end to end and whole host time for that kind. With no stages (a
    host before line B's leg 4) every kind is judged at the callers, as before, and ``source`` says so."""
    budgets = {kind: (budget, limit) for kind, budget, limit in AT_HOST}
    accept = accept or {}
    acc = accept.get('accept_ms') or {}
    acc99 = acc.get('p99')
    probe_kinds = accept.get('by_kind') or {}
    rows = []
    if stages is None:
        for kind, budget, limit in AT_HOST:
            seen = (callers or {}).get(kind) or {}
            p99 = seen.get('p99')
            rows.append({'kind': kind, 'budget': budget, 'limit_ms': limit, 'callers_n': seen.get('n'),
                         'callers_p99': p99, 'held': None if p99 is None else p99 <= limit})
        return {'source': 'the callers: this host has no health.reader.stages', 'accept_ms': acc, 'rows': rows}
    for kind in [kind for kind, _, _ in AT_HOST] + sorted(set(stages) - set(budgets)):
        timed = stages.get(kind) or {}
        answer = timed.get('answer') or {}
        budget, limit = budgets.get(kind, (None, None))
        a99, edge = answer.get('p99'), None
        if a99 is None:
            total = None
        elif isinstance(a99, str):  # beyond the last bucket
            total = a99
        else:
            total = None if acc99 is None else round(a99 + acc99, 2)
        if isinstance(a99, (int, float)):
            floor = max((bound for bound in bounds if bound < a99), default=0.0) if bounds else a99
        if limit is None or a99 is None:
            held = None
        elif isinstance(a99, str) or floor >= limit:  # the answer alone is over (its bucket's bottom is exclusive)
            held = False
        elif acc99 is None:
            held = None  # within its budget, but no accept measured in the phase
        elif a99 + acc99 <= limit:
            held = True
        elif floor + acc99 >= limit:
            held = False
        else:
            held, edge = None, [round(floor + acc99, 2), total]
        seen, probe = (callers or {}).get(kind) or {}, probe_kinds.get(kind) or {}
        if not answer and not seen and not probe:
            continue
        rows.append({'kind': kind, 'budget': budget, 'limit_ms': limit, 'n': answer.get('n'),
                     'answer_p50': answer.get('p50'), 'answer_p99': a99, 'accept_p99': acc99, 'at_host_p99': total,
                     'held': held, 'edge': edge, 'queue_p99': (timed.get('queue') or {}).get('p99'),
                     'drain_p50': (timed.get('drain') or {}).get('p50'), 'drain_p99': (timed.get('drain') or {}).get('p99'),
                     'callers_n': seen.get('n'), 'callers_p99': seen.get('p99'),
                     'probe_n': (probe.get('e2e') or {}).get('n'), 'probe_e2e_p99': (probe.get('e2e') or {}).get('p99'),
                     'probe_host_p99': (probe.get('host') or {}).get('p99')})
    return {'source': "health.reader.stages' answer plus the accept probe's accept", 'accept_ms': acc,
            'core_ms': accept.get('core_ms') or {}, 'probe_requests': accept.get('requests'),
            'probe_failed': accept.get('failed'), 'rows': rows}


def at_host_verdict(table):
    """One phase's at-the-host judgment in a few words: which budgeted kinds missed (their p99 at the host) and which
    sit in a bucket straddling their budget, else held, unjudged or none timed."""
    rows = [row for row in (table or {}).get('rows') or () if row.get('limit_ms') is not None]
    missed = [row for row in rows if row.get('held') is False]
    edges = [row for row in rows if row.get('edge')]
    parts = []
    if missed:
        parts.append('missed: ' + ', '.join(f"{row['kind']} {row.get('at_host_p99', row.get('callers_p99'))}"
                                            for row in missed))
    if edges:
        parts.append('a bucket straddles the budget: ' + ', '.join(f"{row['kind']} {row['edge'][0]}–{row['edge'][1]}"
                                                                  for row in edges))
    if parts:
        return ' · '.join(parts)
    if any(row.get('held') for row in rows):
        unjudged = [row['kind'] for row in rows if row.get('held') is None and (row.get('n') or row.get('callers_n'))]
        return 'held' + (f" (unjudged: {', '.join(unjudged)})" if unjudged else '')
    return 'unjudged' if rows else 'none timed'


def at_host_md(phases, title):
    """The at-host table (``at_host``) of every phase as Markdown: what before_main.sh's summary carries for each b10
    and reader run, and the run's own report."""
    def cell(value):
        return '' if value is None else value
    lines = [f'## {title}', '',
             "At the host = the host's own `answer` (take() until the reply's last byte written, every request it "
             'timed; p99 as its histogram bucket\'s upper bound, `health.reader.stages`) **plus the accept** (the '
             'packet sent until take(), measured by a one-thread probe in its own process, matched to the scratch '
             "host's trace), judged against the budget. Beside it: the callers' p99 (B10's probe for `session` and "
             "`live`), the host's `drain` (the callers' own receive: last byte written until they hung up) and the "
             "accept probe's own end to end. ✓ held, ✗ missed, ≈ the answer's bucket straddles the budget (its p99 "
             'lies between the bound below and the bound shown; the histogram cannot tell), — unjudged. A request '
             'counts when its caller hangs up, so the requests a frozen Reader held count in the phase after the '
             'freeze.', '']
    for phase in phases:
        if phase.get('skipped'):  # a door phase on a host without the door: recorded, not run
            lines += [f"### {phase['name']} · not run: {phase['skipped']}", '']
            continue
        table = phase.get('at_host')
        if not table:
            continue
        acc, core = table.get('accept_ms') or {}, table.get('core_ms') or {}
        lines.append(f"### {phase['name']} · {phase.get('seconds')} s · {at_host_verdict(table)}")
        lines.append('')
        lines.append(f"- source: {table.get('source')} · the accept at the probe: n {acc.get('n')}, p50 "
                     f"{acc.get('p50')}, p99 {acc.get('p99')}, max {acc.get('max')} ms · the probe's requests "
                     f"{table.get('probe_requests')}, failed {table.get('probe_failed')}"
                     + ''.join(f" · core verb {kind} sent→first byte p99 {row.get('p99')} ms (n {row.get('n')})"
                               for kind, row in core.items()))
        lines += ['', '| kind | budget | n | answer p50 / p99 | + accept p99 | at the host p99 | held | callers p99 (n) '
                  '| drain p50 / p99 | queue p99 | probe end to end p99 (n) |', '|' + '---|' * 11]
        for row in table.get('rows') or ():
            held = '≈' if row.get('edge') else {True: '✓', False: '✗', None: '—'}[row.get('held')]
            lines.append(f"| {row['kind']} | {cell(row.get('budget'))} {cell(row.get('limit_ms'))} | {cell(row.get('n'))} "
                         f"| {cell(row.get('answer_p50'))} / {cell(row.get('answer_p99'))} | {cell(row.get('accept_p99'))} "
                         f"| {cell(row.get('at_host_p99'))} | {held} | {cell(row.get('callers_p99'))} "
                         f"({cell(row.get('callers_n'))}) | {cell(row.get('drain_p50'))} / {cell(row.get('drain_p99'))} "
                         f"| {cell(row.get('queue_p99'))} | {cell(row.get('probe_e2e_p99'))} ({cell(row.get('probe_n'))}) |")
        lines.append('')
    return '\n'.join(lines) + '\n'


# --- line B leg 5's door (DECISION [ap:QEPPTB] postcondition 5; Conductor -008's steer to line F leg 9) ---------------
DOOR_CASES = ('door_stopped', 'door_frozen')
NO_DOOR = 'no door on this host'


def door_named(health):
    """The front-door process ``health.reader.door`` names (line B leg 5: its own process accepting beside the
    core), or None for a host with none."""
    door = ((health or {}).get('reader') or {}).get('door')
    if isinstance(door, dict) and (door.get('pid') or door.get('state') not in (None, '', 'off', 'none')):
        return door
    return None


def door_skip(kit, health):
    """Why the door phases cannot run on this host (None when they can): a door case only when the Reader kit has
    both functions (``case_door_stopped``, ``case_door_frozen``: line B's to build) and this host's
    ``health.reader.door`` names a door."""
    missing = [f'case_{case}' for case in DOOR_CASES if not callable(getattr(kit, f'case_{case}', None))]
    if missing:
        return f"{NO_DOOR}: the Reader kit has no {' or '.join(missing)}"
    if door_named(health) is None:
        return f'{NO_DOOR}: health.reader.door names none'
    return None


def skipped_phase(name, why):
    """A door phase recorded, not run: no time spent, no budget judged."""
    now = time.time()
    return {'name': name, 'start': now, 'end': now, 'seconds': 0.0, 'skipped': why, 'case': {'skipped': why}}


def stranded_of(case):
    """What a door case says it stranded (its keys naming them), for the report beside what the callers saw."""
    return {key: value for key, value in (case or {}).items() if 'strand' in key} if isinstance(case, dict) else {}


def door_phases(run, kit, sock, root, hold, freeze, recovered, door):
    """Line B leg 5's door under the whole load, after the Reader's own cases: with ``door`` None, ``door_stopped``
    (``kit.case_door_stopped(sock)``, then a hold, as ``stopped``), ``door_frozen`` (``kit.case_door_frozen(sock,
    freeze, during=...)``, the frozen phase's usual during: the freeze held, then the log's state) and one
    ``door_recovered``, each through ``run(name, work, probe_s)`` (a B10 phase); else both door phases recorded as not
    run, ``door`` saying why (``NO_DOOR``). Answers the phases, in order."""
    if door:
        return [skipped_phase(name, door) for name in DOOR_CASES]
    return [run('door_stopped', lambda: {**kit.case_door_stopped(sock), 'then_s': (time.sleep(hold), hold)[1]}, 4),
            run('door_frozen', lambda: kit.case_door_frozen(
                sock, freeze, during=lambda: (time.sleep(freeze), kit.wal_state(root))[1]), freeze),
            run('door_recovered', recovered, None)]


def b10_phase(rig, kit, name, work, probe_s=None, last=None):
    """One phase of B10: ``work()`` (line B's case, or a hold) with the host's ``health`` at both ends (its slow
    steps, verbs and Reader numbers), the core's, the whole Reader's (``health.reader.cpu_s``; ``/proc`` of the front's
    pid on an older host, ``reader_source`` naming which, and a ``/proc`` sum over every Reader process beside it) and
    the rig's own CPU over it, and line B's core probe
    (``probe_core``, its stand-in for B1/B2: ``health`` four times a second) in a process of its own beside it. The
    callers', the probe's and the stand-ins' numbers are cut to the phase afterwards (``b10_numbers``). ``last``
    carries one phase's closing ``health`` into the next as its opening one: under the whole load one ``health``
    takes seconds, so each boundary asks once."""
    before = (last or {}).get('health') or rig.call('health')
    rig.remember_reader(before)
    pids = {'core': rig.host.pid, 'reader': (before.get('reader') or {}).get('pid'), 'rig': os.getpid()}
    cpu = {key: (proc(pid) or {}).get('cpu_s') if pid else None for key, pid in pids.items()}
    (whole0, source), readers = reader_cpu(before.get('reader')), reader_pids(before.get('reader'))
    procs0 = proc_cpu(readers)
    side = kit.Background('probe_core', str(rig.socket), probe_s, 0.25) if probe_s else None
    started = time.time()
    try:
        case = work()
    except Exception as error:  # a case that fails is recorded, and the run goes on to the next
        case = {'error': f'{type(error).__name__}: {str(error)[:300]}'}
    ended = time.time()
    after = rig.call('health')
    rig.remember_reader(after)
    if last is not None:
        last['health'] = after
    span = max(1e-9, ended - started)
    same_reader = pids['reader'] and pids['reader'] == (after.get('reader') or {}).get('pid')
    share = {}
    for key, pid in pids.items():
        now = (proc(pid) or {}).get('cpu_s') if pid and (key != 'reader' or same_reader) else None
        share[key] = round((now - cpu[key]) / span, 3) if now is not None and cpu[key] is not None else None
    whole1, _ = reader_cpu(after.get('reader'))
    if source == 'health.reader.cpu_s' and whole0 is not None and whole1 is not None:
        share['reader'] = round((whole1 - whole0) / span, 3)  # every Reader process, across restarts (line B leg 3)
    share['reader_source'] = source
    share['reader_proc_sum'] = proc_cores(procs0, proc_cpu(readers), span)  # the cross-check, over pids alive throughout
    share['reader_rss_mb'] = (after.get('reader') or {}).get('rss_mb')
    out = {'name': name, 'start': started, 'end': ended, 'seconds': round(span, 1), 'case': case,
           'window': window(before, after, started), 'loop_lag_ms': (after.get('load') or {}).get('loop_lag_ms_max_60s'),
           'reader_before': before.get('reader'), 'reader_after': after.get('reader'), 'cpu_share': share,
           'wal_bytes': (after.get('load') or {}).get('wal_bytes'), 'door_after': door_named(after)}
    if side is not None:
        try:
            out['core_probe'] = side.result(timeout=probe_s + 120)
        except Exception as error:
            out['core_probe'] = {'error': f'{type(error).__name__}: {str(error)[:200]}'}
    return out


CORE_VERBS = frozenset(('health', 'get_context_usage'))  # §6: the core answers these itself, never the Reader


def unit_costs(quiet):
    """What each Reader call costs alone (quiet p50 ms, the stand-ins idle), for ``work_share``: a page of a walk is
    its walk's quiet p50 over that walk's pages (``('page', label)``), any other call its verb's (``('call', verb)``;
    a v1 ``list`` or ``inventory`` page with no quiet walk of its own takes the verb's page cost)."""
    costs = {}
    for key, row in (quiet or {}).items():
        name = key.split(' ', 1)[1] if ' ' in key else key
        if row.get('p50') is None:
            continue
        if name.startswith('walk:'):
            if row.get('pages_max'):
                costs[('page', name[5:])] = row['p50'] / row['pages_max']
        else:
            costs[('call', name)] = row['p50']
    return costs


def call_cost(entry, costs):
    """One recorded call's estimated Reader milliseconds: None for a core verb or a walk's or request's own entry
    (its pages are counted), ``'unpriced'`` for a Reader call no quiet probe priced. A ``changes`` page costs the
    quiet full page (100 rows) in proportion to the rows it carried (a failed one as a full page)."""
    verb = entry['verb']
    if verb in CORE_VERBS or verb == 'caller' or verb.startswith(('walk:', 'request:')):
        return None
    if verb == 'changes':
        full = costs.get(('call', 'changes'))
        rows = entry.get('rows')
        return 'unpriced' if full is None else full * (100 if rows is None else max(1, rows)) / 100
    label = entry.get('walk')
    found = costs.get(('page', label)) if label else None
    found = costs.get(('call', verb)) if found is None else found
    return 'unpriced' if found is None else found


def work_share(calls, costs):
    """Where the Reader's work goes over some callers' calls (leg 6's count × quiet cost): estimated milliseconds and
    share by caller kind, by kind and walk (or verb), the App's rows together (``app_*``), and the Reader calls no
    quiet probe priced. The probe process's own reads are not callers' and are not in it."""
    kinds, parts, unpriced = {}, {}, {}
    for entry in calls:
        cost = call_cost(entry, costs)
        if cost is None:
            continue
        if cost == 'unpriced':
            unpriced[entry['verb']] = unpriced.get(entry['verb'], 0) + 1
            continue
        for table, key in ((kinds, entry['kind']), (parts, f"{entry['kind']} {entry.get('walk') or entry['verb']}")):
            slot = table.setdefault(key, [0.0, 0])
            slot[0] += cost
            slot[1] += 1
    total = sum(ms for ms, _ in kinds.values())

    def ranked(table, top=None):
        rows = sorted(table.items(), key=lambda item: -item[1][0])[:top]
        return {key: {'ms': round(ms, 1), 'calls': count, 'share': round(ms / total, 3) if total else None}
                for key, (ms, count) in rows}
    app = sum(ms for kind, (ms, _) in kinds.items() if kind.startswith('app_'))
    return {'total_ms': round(total, 1), 'app_share': round(app / total, 3) if total else None,
            'by_kind': ranked(kinds), 'parts': ranked(parts, 16), 'unpriced': unpriced}


def b10_numbers(phase, answers, probed, calls, costs=None, accepted=()):
    """One phase's budgets from the whole run's records: B1 at the stand-ins, B2/B3/B4 at the probe, B3-B5 at the
    callers (the mix after lines C and D, through the Reader: B3 its ``state``, ``seat_facts`` and ``quota``, B5 its
    v1 ``list`` pages, its question pages, ``inventory``, and the held rows' ``changes`` pages), B6 from the host's
    own slow steps; the Reader's hand-offs and refusals in the phase (the link's counts carry across a restart, the
    Reader's own start again) and the answers it gave a second; every verb at the callers (``callers_by_verb``) and
    where the Reader's work went (``work``, by ``costs``: ``unit_costs`` of the quiet probes); B3-B5 at the host
    (``at_host``: the phase's ``health.reader.stages`` delta, ``stages``, and the ``accepted`` probe's requests in
    it). A door phase recorded as not run (``skipped``) has no numbers but that."""
    if phase.get('skipped'):
        return {'skipped': phase['skipped'], 'held': {}}
    t0, t1 = phase['start'], phase['end']
    inside = [entry for entry in probed if t0 <= entry['t'] < t1]
    probe = {}
    for kind in ('send', 'session', 'live'):
        rows = [entry for entry in inside if entry['k'] == kind]
        probe[kind] = {**spread([entry['ms'] for entry in rows if entry['ok']]),
                       'failed': sum(not entry['ok'] for entry in rows),
                       'errors': tally(entry.get('e') for entry in rows if not entry['ok'])}
    mine = [entry for entry in calls if t0 <= entry['at'] < t1]
    verbs = by_verb(mine)
    before, after = phase.get('reader_before') or {}, phase.get('reader_after') or {}
    link = {'handed_off': (after.get('handed_off') or 0) - (before.get('handed_off') or 0),
            **{f'refused_{key}': ((after.get('refused') or {}).get(key) or 0) - ((before.get('refused') or {}).get(key) or 0)
               for key in ('not_running', 'not_answering', 'one_request')}}
    own = ('answered', 'busy', 'cut', 'later_refused')
    restarted = before.get('pid') != after.get('pid')
    reader = {key: (after.get(key) or 0) - (0 if restarted else (before.get(key) or 0)) for key in own}
    reader.update({f'dropped_{key}': ((after.get('dropped') or {}).get(key) or 0)
                   - (0 if restarted else ((before.get('dropped') or {}).get(key) or 0)) for key in ('slow', 'gone', 'idle')})
    window_ = phase.get('window') or {}
    hook = spread([ms for t, ms in answers['hook'] if t0 <= t < t1])
    permission = spread([ms for t, ms in answers['permission'] if t0 <= t < t1])
    longest = window_.get('longest_step_ms')

    def held(value):
        return None if value is None else value <= BUDGET_MS
    stages = stage_delta(after.get('stages'), before.get('stages'))
    seen = {verb: row for verb, row in verbs.items() if not verb.startswith(('walk:', 'request:')) and verb != 'caller'}
    for kind in ('session', 'live'):  # B10's own probe asks these; the mix does not
        seen.setdefault(kind, probe[kind])
    return {
        'at_host': at_host(stages, seen, accept_window(accepted, t0, t1),
                           (after.get('stages') or {}).get('bounds_ms') or ()), 'stages': stages,
        'B1': {'hook_ms': hook, 'permission_ms': permission},
        'B2': {'send_ms_caller': probe['send'], 'send_p99_ms_host': window_.get('send_p99_ms_host')},
        'B3': {'session_ms': probe['session'], 'state_ms_callers': verbs.get('state'),
               'seat_facts_ms_callers': verbs.get('seat_facts'), 'quota_ms_callers': verbs.get('quota')},
        'B4': {'live_cards_ms': probe['live'], 'live_walk_ms_callers': verbs.get('walk:live')},
        'B5': {'list_page_ms_callers': verbs.get('list'), 'question_page_ms_callers': verbs.get('inventory'),
               'changes_page_ms_callers': verbs.get('changes')},
        'B6': {'longest_step_ms': longest, 'steps_over_50ms': window_.get('stalls_over_50ms'),
               'busy_fraction': window_.get('busy_fraction'), 'loop_lag_ms_60s': phase.get('loop_lag_ms'),
               'longest_step_gc_ms': ((window_.get('longest_steps') or [{}])[0]).get('gc_ms'), 'gc': window_.get('gc')},
        'callers': {'calls': len(mine), 'failed': sum(not entry['ok'] for entry in mine),
                    'errors': tally(entry.get('error') for entry in mine if not entry['ok'])},
        'reader': {'state': after.get('state'), 'pid': after.get('pid'), 'restarted': restarted, **link, **reader,
                   'answered_per_s': round(reader['answered'] / max(1e-9, t1 - t0), 1),
                   'queued': after.get('queued'), 'held': after.get('held'), 'in_flight': after.get('in_flight')},
        'callers_by_verb': verbs, 'work': work_share(mine, costs or {}),
        'cpu_share': phase.get('cpu_share'), 'core_probe': phase.get('core_probe'),
        'held': {'B1': held(max(hook['p99'] or 0, permission['p99'] or 0)) if hook['n'] or permission['n'] else None,
                 'B2': held(probe['send']['p99']), 'B6': held(longest)}}


def b10_storm(rig, ctx, kit, door=None):
    """The whole load (``--streaming`` streaming, started together; Sends from the probe; the 200 callers, in the
    run's shape) while line B's four cases run in turn, each in its own phase, and, when ``door`` is None (this host
    has line B leg 5's door and the kit its two door cases; else ``door`` says why not), the door stopped and frozen
    after the Reader's own, then one recovery; the accept probe beside it all; then the write-ahead log 20 and 30 s
    after the run."""
    args, sock, root = rig.args, str(rig.socket), rig.root
    hold, freeze = args.hold, args.freeze
    # Every streaming phase below, room for a slow flood, and 15 s a phase for its boundary's health (about 10 s
    # each under the whole load at full scale); what is left over is the tail, still streaming. The door's three
    # phases (stopped and its hold, frozen, recovered) add their own when they run.
    stream_s = 6 * hold + freeze + max(30, 3 * hold) + 15 * 7 + (0 if door else 2 * hold + freeze + 15 * 3)
    callers = mix_callers(rig, ctx)
    samples, stop = [], threading.Event()
    sampling = sampler(rig, samples, stop, every=2, extra=lambda: {'wal_bytes': wal_bytes(root)})
    out = {'stream_s': stream_s, 'wal_at_start': kit.wal_state(root), 'door': door or 'run'}
    out['held_warm'] = callers.warm()  # the App's held rows, filled before the load (line D's four-tab proof does so)
    probe = Probe(rig, ctx['idle'], ctx['sessions'])
    if rig.tracing:  # the accept no host stamp sees, beside the callers (B3-B5 at the host)
        rig.accept_probe = AcceptProbe(rig, [eid for eid, _ in ctx['sessions']], ctx['idle'])
    stream_sends, out['streams_started'] = start_streams(rig, ctx['streaming'], stream_s)
    accepted = out['streams_started']
    streams_end = time.time() + stream_s  # the last stream accepted ends then; the first one this much earlier:
    first_end = streams_end - ((accepted.get('last_accepted_s') or 0) - (accepted.get('first_accepted_s') or 0))
    callers.start()
    phases, held = [], []

    def recovered():
        found = kit.until(lambda: health_reader(rig).get('in_flight', 99) < 32, timeout=120, every=.5)
        time.sleep(hold / 2)
        return {'in_flight_below_32': bool(found)}

    def slow_and_abandoned():
        held.extend(kit.case_slow_and_abandoned(sock, SLOW, slow=args.slow, abandoned=args.abandoned))
        time.sleep(hold + 10)  # past the Reader's 30 s drop of a caller that stops reading, at full scale
        return {'slow': args.slow, 'abandoned': args.abandoned}
    last = {}
    try:
        phases.append(b10_phase(rig, kit, 'warmup', lambda: time.sleep(hold), hold, last))
        phases.append(b10_phase(rig, kit, 'baseline', lambda: time.sleep(2 * hold), 2 * hold, last))
        phases.append(b10_phase(rig, kit, 'stopped', lambda: {**kit.case_stopped(sock), 'then_s': (time.sleep(hold), hold)[1]}, 4,
                                last))
        phases.append(b10_phase(rig, kit, 'frozen', lambda: kit.case_frozen(
            sock, freeze, during=lambda: (time.sleep(freeze), kit.wal_state(root))[1]), freeze, last))
        phases.append(b10_phase(rig, kit, 'recovered', recovered, None, last))
        phases += door_phases(lambda name, work, probe_s: b10_phase(rig, kit, name, work, probe_s, last), kit, sock,
                              root, hold, freeze, recovered, door)
        phases.append(b10_phase(rig, kit, 'flooded', lambda: kit.Background('case_flooded', sock, FLOOD,
                                                                            args.flood).result(timeout=600), 8, last))
        phases.append(b10_phase(rig, kit, 'slow_and_abandoned', slow_and_abandoned, 5, last))
    finally:
        for conn in held:
            conn.close()
    out['streams_outlasted_cases'] = first_end > time.time()
    if streams_end - time.time() > 1:
        phases.append(b10_phase(rig, kit, 'tail', lambda: time.sleep(max(0.0, streams_end - time.time())), None, last))
    # Item 73's question at the real mix: the callers alone, every stream ended and the core nearly idle, so what is
    # refused or slow now is the Reader's own capacity, not the core's front door queueing behind the write path.
    phases.append(b10_phase(rig, kit, 'readers_only', lambda: (time.sleep(max(0.0, streams_end + 5 - time.time())),
                                                               time.sleep(2 * hold))[1], None, last))
    for phase in phases:
        phase['streams'] = ('all' if phase['end'] <= first_end else 'none' if phase['start'] >= streams_end
                            else 'partial')
    out['callers_still_in_a_call'] = callers.stop()
    out['callers_shape'] = callers.describe()
    out['probe'] = probe.stop()
    if rig.accept_probe is not None:
        rig.accept_probe.stop()
    out['window_end'] = time.time()
    # The run is over: 30 s later every frame is checkpointed and the log no longer grows (item 33). The Reader's
    # numbers beside each look say whether a read it still runs holds the log back.
    time.sleep(20)
    early, early_reader = kit.wal_state(root), health_reader(rig)
    time.sleep(10)
    late, late_reader = kit.wal_state(root), health_reader(rig)
    stop.set()
    sampling.join(10)
    final = rig.call('health')
    rig.remember_reader(final)
    reports = rig.agent_reports()
    catch_up = time.monotonic()
    while time.monotonic() - catch_up < 600 and rig.indexed_frames() < rig.agent_reports()['lines']:
        time.sleep(1)
    answers, probed, costs = agent_answers(rig), probe.entries(), unit_costs(rig.result.get('quiet'))
    accepted = []
    if rig.accept_probe is not None:  # the trace is complete: every front flushed it a quarter-second at most later
        accepted, out['accept_probe'] = rig.accept_probe.matched(keep=rig.args.out)
    for phase in phases:
        phase['numbers'] = b10_numbers(phase, answers, probed, callers.calls, costs, accepted)
        phase['at_host'] = phase['numbers'].get('at_host')
    worst = max((s.get('wal_bytes') or 0 for s in samples), default=None)
    frozen = next((phase.get('case') or {} for phase in phases if phase['name'] == 'frozen'), {})
    out.update({
        'phases': phases, 'wal': {'at_start': out.pop('wal_at_start'), 'max_bytes_during': worst,
                                  'end_of_freeze': frozen.get('during') if isinstance(frozen, dict) else None,
                                  'after_20s': early, 'after_30s': late, 'growing': late['wal_bytes'] > early['wal_bytes'],
                                  'checkpointed': late['frames'] == late['checkpointed'],
                                  'reader_after_20s': {key: early_reader.get(key) for key in
                                                       ('state', 'queued', 'running', 'sending', 'held', 'in_flight')},
                                  'reader_after_30s': {key: late_reader.get(key) for key in
                                                       ('state', 'queued', 'running', 'sending', 'held', 'in_flight')}},
        'reader_final': final.get('reader'), 'agents': reports, 'frames_indexed': rig.indexed_frames(),
        'catch_up_s': round(time.monotonic() - catch_up, 3), 'stream_sends_ms': spread(stream_sends),
        'callers': callers.counts(), 'by_kind': summarize(callers.calls, until=out['window_end']),
        'machine': load_note(samples), 'rss_mb_max': max((s.get('rss_mb', 0) for s in samples), default=None),
        'timeline': samples})
    return out


def health_reader(rig):
    return rig.call('health').get('reader') or {}


def serving(rig, health, limit=1800):
    """``(health, seconds)`` once a host with a Catalog announces ``questions`` (its first card build done: before it,
    the questions the mix asks are refused as "still building"); ``seconds`` None for a host with no Catalog, which
    never will (its question rows then fail as unknown verbs)."""
    if 'catalog' not in health and 'catalog_state' not in health:
        return health, None
    began = time.monotonic()
    while health.get('questions') != 1:
        if time.monotonic() - began > limit:
            raise RuntimeError(f"the Catalog never served: {health.get('catalog_state')}")
        time.sleep(1)
        health = rig.call('health')
    return health, round(time.monotonic() - began, 1)


# @beacon[
#   id=opc@rig.b10,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=B10 on the scale rig (contract rev 1 §11; [ap:BQKQDF] items 33, 36, 73): the full rig's history and 500 stand-ins on a host started with line B's Reader on, its cards built first; quiet probes with the questions; then the whole load while line B's four kit cases run in turn (stopped, frozen 60 s, then the door stopped and frozen where the host has line B leg 5's door and the kit its cases, else recorded as no door on this host; flooded, slow and abandoned callers), then the callers alone (readers_only), B1 at the stand-ins, B2-B4 from a probe process, B3-B5 and every verb at the callers from the mix after lines C and D (each caller in its own process as the real ones, the App's in one), B3-B5 at the host (the answer stage plus a one-thread probe's accept matched to the host's trace), B6 from the host's slow steps, the whole Reader's CPU (health.reader.cpu_s over every Reader process, /proc of the front on an older host, a /proc sum beside it), its answers a second and its work by caller kind (count × quiet cost), per phase; the write-ahead log 30 s after the run.,
# ]
def b10(rig):
    """B10: the Reader stopped, then frozen for 60 s, flooded and fed slow and abandoned callers, under the whole load
    (``--streaming`` streaming, 200 callers, 500 live, ``--records`` of history), its numbers per phase."""
    import test_claude_reader_kit as kit  # line B's four cases and probes (ruling 36), from this checkout
    args, result = rig.args, rig.result
    result['clone'] = rig.clone(rig.root, args.records)
    start_s, health = rig.start_host()
    rig.remember_reader(health)
    if 'reader' not in health:
        raise RuntimeError('this host has no Reader (line B): B10 has nothing to stop')
    health, first_build_s = serving(rig, health)  # the Catalog's verbs go to the Reader only once every record is carded
    if first_build_s is None:
        raise RuntimeError('this host has no Catalog: B10 measures the Reader answering its questions')
    result['cold'] = {'records': args.records, 'start_s': start_s, 'first_build_s': first_build_s,
                      'reader': health.get('reader'), 'rss': proc(rig.host.pid)}
    if (health.get('reader') or {}).get('state') != 'serving':
        raise RuntimeError(f"the Reader is not serving: {health.get('reader')}")
    plan, roles = live_plan(args.live)
    sessions, launch_s = rig.launch(args.live, 'live', plan)
    managers = [s for s, role in zip(sessions, roles) if role == 'Manager']
    others = [s for s, role in zip(sessions, roles) if role != 'Manager']
    ctx = {'sessions': sessions, 'managers': managers, 'streaming': others[:args.streaming],
           'idle': others[args.streaming:args.streaming + args.idle] or others[-1:],
           'programs': sorted({plan(i)['program'][4:10] for i in range(args.live) if 'program' in plan(i)}),
           'sockets': [plan(i)['socket_handle'] for i in range(len(sessions))]}
    result['live'] = {'count': len(sessions), 'roles': {role: roles.count(role) for role in set(roles)},
                      'launch_s': launch_s, **settle(rig)}
    result['quiet'], calls = quiet(rig, ctx, questions=True)
    result['quiet_calls'] = len(calls)
    health = rig.call('health')
    result['door'] = {'named': door_named(health), 'skipped': door_skip(kit, health)}
    result['storm'] = b10_storm(rig, ctx, kit, door=result['door']['skipped'])
    result['budgets'] = b10_budgets(result)


def b10_budgets(result):
    """B10's verdict (B1, B2 and B6 held in every case that ran: the Reader's, and the door's where this host has
    one), the write-ahead log after the run, which door phases ran, and B3-B5 at the host per phase."""
    storm = result.get('storm') or {}
    phases = {phase['name']: phase['numbers'] for phase in storm.get('phases') or []}
    ran = {name: numbers for name, numbers in phases.items() if not (numbers or {}).get('skipped')}
    wal = storm.get('wal') or {}
    cases = [*B10_CASES, *(name for name in DOOR_CASES if name in ran)]
    held = {name: (phases.get(name) or {}).get('held') for name in cases}
    # A phase that did not run, or one with no sample of a budget, holds nothing; a door phase recorded as not run
    # (no door on this host) is not a case of this run.
    every_case = all(flags and all(value is True for value in flags.values()) for flags in held.values())
    return {'phases': {name: (numbers or {}).get('held') for name, numbers in ran.items()},
            'B10': {'B1_B2_B6_held_in_every_case': every_case, 'cases': cases,
                    'door_phases': {name: (phases.get(name) or {}).get('skipped') or 'run' for name in DOOR_CASES
                                    if name in phases},
                    'wal_checkpointed_and_still': bool(wal.get('checkpointed')) and not wal.get('growing'),
                    'wal_bytes_after_30s': (wal.get('after_30s') or {}).get('wal_bytes'),
                    'wal_bytes_max_during': wal.get('max_bytes_during'),
                    'reader_restarts': (storm.get('reader_final') or {}).get('restarts'),
                    'reader_state_at_end': (storm.get('reader_final') or {}).get('state')},
            'B3_B5_at_host': {name: at_host_verdict((numbers or {}).get('at_host')) for name, numbers in ran.items()}}


def report_b10(result):
    tree, storm = result.get('host_tree') or {}, result.get('storm') or {}
    load, budgets, cold = storm.get('machine') or {}, result.get('budgets') or {}, result.get('cold') or {}
    lines = [f"# Rig b10 · {time.strftime('%Y-%m-%d %H:%M', time.localtime(result['started_at']))}", '',
             f"- host measured: {tree.get('ref') or tree.get('scripts')} · commit {tree.get('commit')} · tree "
             f"{tree.get('tree') or ('dirty' if tree.get('dirty') else 'clean')} · Reader start override "
             f"{result['args'].get('reader')} · rows {result['args'].get('rows')} · sync {result['args'].get('sync')}",
             f"- history {(result.get('clone') or {}).get('written')} records · cold start {cold.get('start_s')} s · the "
             f"Catalog's first build {cold.get('first_build_s')} s · live {(result.get('live') or {}).get('count')} "
             f"{(result.get('live') or {}).get('roles')}",
             f"- load: {result['args'].get('streaming')} streaming for {storm.get('stream_s')} s (started together "
             f"{(storm.get('streams_started') or {}).get('first_accepted_s')}–"
             f"{(storm.get('streams_started') or {}).get('last_accepted_s')} s), callers {storm.get('callers')}, one "
             f"Send a second from the probe; streams outlasted the cases: {storm.get('streams_outlasted_cases')}",
             f"- machine during the storm: load average {load.get('loadavg1_mean')} (max {load.get('loadavg1_max')}) · "
             f"all cores busy {load.get('cores_busy_mean')} (max {load.get('cores_busy_max')}) of {load.get('cores')}",
             f"- B10: {json.dumps(budgets.get('B10'))}",
             f"- write-ahead log: {json.dumps(storm.get('wal'))}",
             f"- the Reader at the end: {json.dumps(storm.get('reader_final'))}",
             f"- the core's garbage collections over the phases: {gc_line(gc_total(storm.get('phases') or []))}",
             f"- the Reader's CPU from {((storm.get('phases') or [{}])[0].get('cpu_share') or {}).get('reader_source')}"
             f" (the whole Reader on a host with line B's processes; in brackets a /proc sum over its processes alive"
             f" through each phase)",
             f"- the callers: {json.dumps(storm.get('callers_shape'))} · the accept probe: "
             f"{json.dumps(storm.get('accept_probe'))}",
             f"- line B leg 5's door: {json.dumps(result.get('door'))}", '',
             '## Per phase (p99 ms; B1 at the stand-ins, B2-B4 at the probe, B3-B5 at the callers, B6 the host\'s)', '',
             '| phase | s | streams | B1 hook | B1 perm | B2 Send | B2 host | B6 longest (its GC) | >50 ms | busy | '
             'GC longest · ≥ 50 ms | B3 session | B3 state | B3 seat_facts · quota | B4 live cards | B4 live walk | '
             'B5 list page | B5 question page | callers failed | Reader handed / refused / busy | '
             'CPU core / Reader (its /proc sum) / rig | B\'s probe p99 | case |',
             '|' + '---|' * 23]

    def p(value):
        return '' if not value else value.get('p99')
    for phase in storm.get('phases') or []:
        n = phase.get('numbers') or {}
        if phase.get('skipped'):
            lines.append(f"| {phase['name']} | 0 | — | {phase['skipped']} |" + ' |' * 19)
            continue
        b1, b2, b3, b4, b5, b6 = (n.get(key) or {} for key in ('B1', 'B2', 'B3', 'B4', 'B5', 'B6'))
        reader, cpu, callers = n.get('reader') or {}, n.get('cpu_share') or {}, n.get('callers') or {}
        refused = sum(reader.get(f'refused_{key}') or 0 for key in ('not_running', 'not_answering', 'one_request'))
        case = {key: value for key, value in (phase.get('case') or {}).items() if key not in ('during',)} \
            if isinstance(phase.get('case'), dict) else phase.get('case')
        lines.append(
            f"| {phase['name']} | {phase['seconds']} | {phase.get('streams')} | {p(b1.get('hook_ms'))} | "
            f"{p(b1.get('permission_ms'))} | "
            f"{p(b2.get('send_ms_caller'))} | {b2.get('send_p99_ms_host')} | {b6.get('longest_step_ms') or '<50'}"
            f"{'' if not b6.get('longest_step_ms') or b6.get('longest_step_gc_ms') is None else ' (' + str(b6['longest_step_gc_ms']) + ')'} | "
            f"{b6.get('steps_over_50ms')} | {b6.get('busy_fraction')} | "
            f"{'' if not b6.get('gc') else str(b6['gc']['max_ms']) + ' · ' + str(b6['gc']['over_50ms'])} | "
            f"{p(b3.get('session_ms'))} | "
            f"{p(b3.get('state_ms_callers'))} | {p(b3.get('seat_facts_ms_callers'))} · {p(b3.get('quota_ms_callers'))} | "
            f"{p(b4.get('live_cards_ms'))} | {p(b4.get('live_walk_ms_callers'))} | "
            f"{p(b5.get('list_page_ms_callers'))} | {p(b5.get('question_page_ms_callers'))} | "
            f"{callers.get('failed')} of {callers.get('calls')} "
            f"{json.dumps(callers.get('errors'))} | {reader.get('handed_off')} / {refused} / {reader.get('busy')} | "
            f"{cpu.get('core')} / {cpu.get('reader')} ({cpu.get('reader_proc_sum')}) / {cpu.get('rig')} | "
            f"{(n.get('core_probe') or {}).get('p99_ms')} | {json.dumps(case)[:160]} |")
    lines.append('')
    for phase in storm.get('phases') or []:  # what a door case stranded, beside what the callers saw in it
        if phase['name'] in DOOR_CASES and not phase.get('skipped'):
            seen = (phase.get('numbers') or {}).get('callers') or {}
            lines.append(f"- {phase['name']}: stranded {json.dumps(stranded_of(phase.get('case')))} · the callers "
                         f"{seen.get('failed')} of {seen.get('calls')} failed {json.dumps(seen.get('errors'))} · the "
                         f"door after it {json.dumps(phase.get('door_after'))}")
    lines += ['', at_host_md(storm.get('phases') or [], 'B3–B5 at the host, per phase (§11: the 99th percentile at '
                                                       'the host)'),
              f"- the App's held rows, filled before the load: {json.dumps(storm.get('held_warm'))}", '',
              "## The Reader's work by caller kind (count × quiet cost; the probe's own reads not included)", '',
              '| phase | answered / s | CPU Reader | the App\'s share | by kind (share) | largest parts (share) | '
              'unpriced |', '|---|---|---|---|---|---|---|']
    for phase in storm.get('phases') or []:
        if phase.get('skipped'):
            continue
        n = phase.get('numbers') or {}
        work, reader = n.get('work') or {}, n.get('reader') or {}
        kinds = ', '.join(f"{kind} {row['share']:.0%}" for kind, row in (work.get('by_kind') or {}).items()
                          if row.get('share'))
        parts = ', '.join(f"{part} {row['share']:.0%}" for part, row in list((work.get('parts') or {}).items())[:6]
                          if row.get('share'))
        lines.append(f"| {phase['name']} | {reader.get('answered_per_s')} | {(n.get('cpu_share') or {}).get('reader')} | "
                     f"{'' if work.get('app_share') is None else format(work['app_share'], '.0%')} | {kinds} | "
                     f"{parts} | {json.dumps(work.get('unpriced') or {})} |")
    for name in ('baseline', 'readers_only'):
        n = next((phase.get('numbers') or {} for phase in storm.get('phases') or [] if phase['name'] == name), None)
        if not n:
            continue
        lines += ['', f"## At the callers in `{name}`, per verb (a walk's pages under their verb; ms)", '',
                  '| verb | n | failed | p50 | p99 | max |', '|---|---|---|---|---|---|']
        for verb, row in (n.get('callers_by_verb') or {}).items():
            lines.append(f"| {verb} | {row['count']} | {row['failed']} | {row.get('p50')} | {row.get('p99')} | "
                         f"{row.get('max')} |")
    lines += ['', f"## Quiet, the Reader on: each read alone, {(result.get('live') or {}).get('count')} stand-ins idle", '',
              '| read | n | failed | p50 ms | p99 ms | max ms |', '|---|---|---|---|---|---|']
    for key, row in (result.get('quiet') or {}).items():
        lines.append(f"| {key} | {row['count']} | {row['failed']} | {row.get('p50')} | {row.get('p99')} | {row.get('max')} |")
    return '\n'.join(lines) + '\n'


SWEEP = (1, 2, 4, 8, 50)     # clarification 122: the same calls at 1, 8 and 50 callers, and 2 and 4 for the knee
FUTEX = 202                  # x86_64: the system call a thread blocked on a lock (the interpreter lock or any mutex) is in


def maps_of(pid):
    """The process's memory map (``/proc/PID/maps``): ``[(start, end, offset, path)]``."""
    out = []
    try:
        for line in Path(f'/proc/{pid}/maps').read_text().splitlines():
            parts = line.split(None, 5)
            start, end = (int(value, 16) for value in parts[0].split('-'))
            out.append((start, end, int(parts[2], 16), parts[5] if len(parts) > 5 else '[anonymous]'))
    except (OSError, ValueError, IndexError):
        pass
    return out


class Blocked:
    """What a process's threads are blocked in, sampled every ``every`` s from ``/proc/PID/task/TID/syscall`` (readable
    by an ancestor): per thread class, running or the system call; for a futex (a lock: the interpreter lock, a
    pthread mutex or condition) the futex word's address, mapped to the file it lies in (``/proc/PID/maps``): the
    interpreter's own data for the interpreter lock, ``libsqlite3`` for SQLite's static mutexes, the heap for
    per-object locks."""

    def __init__(self, pid, names, every=0.01):
        self.pid, self.every = pid, every
        self.names = {str(tid): name for name, tid in (names or {}).items() if tid}
        self.states, self.futexes, self.samples = {}, {}, 0
        self.stop_event, self.thread = threading.Event(), None

    def group(self, tid):
        name = self.names.get(tid) or ''
        return ('query workers' if name.startswith('query-') else 'bulk worker' if name.startswith('bulk-')
                else 'loop' if tid == str(self.pid) else 'profile writer' if name == 'rig-profile' else 'other')

    def run(self):
        while not self.stop_event.is_set():
            try:
                tasks = list(Path(f'/proc/{self.pid}/task').iterdir())
            except OSError:
                return
            for task in tasks:
                try:
                    fields = (task / 'syscall').read_text().split()
                except OSError:
                    continue
                if not fields:
                    continue
                group = self.group(task.name)
                state = ('running' if fields[0] == 'running' else 'futex' if fields[0] == str(FUTEX)
                         else f'syscall {fields[0]}')
                key = (group, state)
                self.states[key] = self.states.get(key, 0) + 1
                if state == 'futex' and len(fields) > 1:
                    address = int(fields[1], 16)
                    self.futexes[(group, address)] = self.futexes.get((group, address), 0) + 1
            self.samples += 1
            self.stop_event.wait(self.every)

    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(5)
        maps = maps_of(self.pid)

        def where(address):
            for start, end, offset, path in maps:
                if start <= address < end:
                    return f'{path} +0x{address - start + offset:x}'
            return 'unmapped'
        by_group = {}
        for (group, state), count in self.states.items():
            by_group.setdefault(group, {})[state] = round(count / max(1, self.samples), 2)  # threads in it, on average
        top = sorted(self.futexes.items(), key=lambda item: -item[1])[:6]
        return {'samples': self.samples, 'threads_by_state': by_group,
                'futex_words': [{'group': group, 'address': hex(address), 'where': where(address),
                                 'threads': round(count / max(1, self.samples), 2)} for (group, address), count in top]}


def reader_threads(pid, names=None):
    """``thread_stats`` of one process plus each thread's user and system CPU (``/proc/PID/task/TID/stat``, ms),
    each named by the Reader profile's thread names where it gave one (else its OS ``comm``)."""
    out, tick = thread_stats(pid), os.sysconf('SC_CLK_TCK')
    by_tid = {str(tid): name for name, tid in (names or {}).items() if tid}
    for tid, row in out.items():
        try:
            fields = Path(f'/proc/{pid}/task/{tid}/stat').read_text().rsplit(')', 1)[1].split()
            row['user_ms'], row['sys_ms'] = int(fields[11]) * 1000 / tick, int(fields[12]) * 1000 / tick
        except (OSError, ValueError, IndexError):
            pass
        row['name'] = by_tid.get(tid) or row.get('comm')
    return out


def thread_classes(before, after, seconds, pid=None):
    """What makes up the process's CPU over a span, per class of thread (the query workers, the bulk worker, the
    loop: the process's own first thread, the profile's writer, any other): threads, cores on a CPU (schedstat), user
    and system cores, cores runnable but waiting for a CPU, and context switches a second (voluntary: it blocked, on a
    lock or the interpreter lock among others; involuntary: preempted)."""
    classes = {}
    for tid, end in after.items():
        start = before.get(tid) or {}
        name = end.get('name') or ''
        group = ('query workers' if name.startswith('query-') else 'bulk worker' if name.startswith('bulk-')
                 else 'loop' if tid == str(pid) or name == 'MainThread' else 'profile writer' if name == 'rig-profile'
                 else 'other')
        row = classes.setdefault(group, {'threads': 0, 'on_cpu': 0.0, 'user': 0.0, 'sys': 0.0, 'runqueue': 0.0,
                                         'voluntary': 0, 'involuntary': 0})
        row['threads'] += 1
        row['on_cpu'] += (end.get('on_cpu_ns', 0) - start.get('on_cpu_ns', 0)) / 1e9
        row['user'] += (end.get('user_ms', 0) - start.get('user_ms', 0)) / 1000
        row['sys'] += (end.get('sys_ms', 0) - start.get('sys_ms', 0)) / 1000
        row['runqueue'] += (end.get('runqueue_ns', 0) - start.get('runqueue_ns', 0)) / 1e9
        row['voluntary'] += end.get('voluntary', 0) - start.get('voluntary', 0)
        row['involuntary'] += end.get('involuntary', 0) - start.get('involuntary', 0)
    span = max(1e-9, seconds)
    return {group: {'threads': row['threads'], 'cores': round(row['on_cpu'] / span, 3),
                    'user_cores': round(row['user'] / span, 3), 'sys_cores': round(row['sys'] / span, 3),
                    'runqueue_cores': round(row['runqueue'] / span, 3),
                    'voluntary_per_s': round(row['voluntary'] / span), 'involuntary_per_s': round(row['involuntary'] / span)}
            for group, row in sorted(classes.items())}


def reader_cpu(reader):
    """The whole Reader's CPU seconds and where they came from: ``health.reader.cpu_s`` (line B leg 3: every Reader
    process since the core started, ended incarnations kept), else, on an older host, ``/proc`` of
    ``health.reader.pid`` (one process)."""
    reader = reader or {}
    if type(reader.get('cpu_s')) in (int, float):
        return float(reader['cpu_s']), 'health.reader.cpu_s'
    return (proc(reader.get('pid')) or {}).get('cpu_s') if reader.get('pid') else None, '/proc of health.reader.pid'


def reader_pids(reader):
    """Every Reader process's pid this health answer names: its ``processes`` rows and the front's ``pid``."""
    reader = reader or {}
    return sorted({row.get('pid') for row in reader.get('processes') or () if row.get('pid')} |
                  ({reader['pid']} if reader.get('pid') else set()))


def proc_cpu(pids):
    """``/proc`` CPU seconds of each of these processes still alive: the cross-check on ``health.reader.cpu_s``."""
    return {pid: found['cpu_s'] for pid in pids if (found := proc(pid))}


def proc_cores(before, after, seconds):
    """Cores over a span from two ``proc_cpu`` readings, over the processes alive at both ends."""
    common = set(before) & set(after)
    return round(sum(after[pid] - before[pid] for pid in common) / max(1e-9, seconds), 3) if common else None


def profile_read(path):
    """Every Reader process's profile: ``{pid: body}`` from ``reader-profile.PID.json`` beside ``path`` (one file per
    process, its ``role`` inside), and the single file ``path`` an older rig host wrote."""
    out = {}
    path = Path(path)
    for found in [path, *sorted(path.parent.glob(f'{path.stem}.*{path.suffix}'))]:
        try:
            body = json.loads(found.read_text())
        except (OSError, ValueError):
            continue
        out[body.get('pid')] = body
    return out


def profile_delta(before, after, roles=('worker',)):
    """The Reader profile's sums over a span, per call kind, merged over every process of these ``roles`` (the query
    and bulk processes by default; an older host's single Reader has role ``front`` and answers itself, so it counts
    when no worker wrote): requests, and per request the mean milliseconds of wall, the thread's CPU, time queued in
    that process, wall inside SQLite calls, JSON decoding, the reply's encoding, the waits (wall less CPU: a lock,
    or I/O) and rows read. ``before``/``after`` are ``profile_read`` maps; a process born in the span counts from
    zero, one gone by its end is left out."""
    if roles == ('worker',) and not any(body.get('role') == 'worker' for body in after.values()):
        roles = ('front', None)  # an older Reader: one process answers every request
    out, keys = {}, ('wall', 'cpu', 'queued', 'sqlite', 'decode', 'encode', 'encode_cpu', 'rows')
    total = dict.fromkeys(keys, 0.0)
    total['n'] = 0
    sums = {}
    for pid, body in after.items():
        if body.get('role') not in roles:
            continue
        start_kinds = (before.get(pid) or {}).get('kinds') or {}
        for kind, end in (body.get('kinds') or {}).items():
            start = start_kinds.get(kind) or {}
            slot = sums.setdefault(kind, dict.fromkeys(('n', *keys), 0.0))
            for key in ('n', *keys):
                slot[key] += end.get(key, 0) - start.get(key, 0)
    for kind, d in sorted(sums.items()):
        n = int(d['n'])
        if n <= 0:
            continue
        total['n'] += n
        for key in keys:
            total[key] += d[key]
        out[kind] = {'n': n, **{f'{key}_ms': round(d[key] * 1000 / n, 3) for key in keys[:6]},
                     'wait_ms': round((d['wall'] - d['cpu']) * 1000 / n, 3), 'rows': round(d['rows'] / n, 1),
                     'cpu_s': round(d['cpu'], 3), 'wall_s': round(d['wall'], 3)}
    n = total['n'] or 1
    out['all'] = {'n': total['n'], **{f'{key}_ms': round(total[key] * 1000 / n, 3) for key in keys[:6]},
                  'wait_ms': round((total['wall'] - total['cpu']) * 1000 / n, 3), 'rows': round(total['rows'] / n, 1),
                  'cpu_s': round(total['cpu'], 3), 'wall_s': round(total['wall'], 3)}
    return out


def profile_phase(rig, kit, name, work):
    """One span of the Reader's profile: ``work()`` with the Reader's health, its process CPU, its threads
    (``reader_threads``) and its own profile (``profile_delta``) at both ends, and the write-ahead log."""
    before = rig.call('health').get('reader') or {}
    pid = before.get('pid')
    rig.remember_reader({'reader': before})
    prof0 = profile_read(rig.profile_path)
    names0 = (prof0.get(pid) or {}).get('threads')
    (cpu0, source), pids = reader_cpu(before), reader_pids(before)
    threads0, procs0, wal0 = reader_threads(pid, names0), proc_cpu(pids), kit.wal_state(rig.root)
    blocked = Blocked(pid, names0).start() if pid else None
    started = time.time()
    try:
        case = work()
    except Exception as error:  # recorded; the run goes on
        case = {'error': f'{type(error).__name__}: {str(error)[:300]}'}
    ended = time.time()
    blocked = blocked.stop() if blocked is not None else None
    time.sleep(1.2)  # the profile is written once a second: this span's last requests are in the next write
    after = rig.call('health').get('reader') or {}
    prof1 = profile_read(rig.profile_path)
    cpu1, _ = reader_cpu(after)
    threads1, procs1, wal1 = reader_threads(pid, (prof1.get(pid) or {}).get('threads')), proc_cpu(pids), \
        kit.wal_state(rig.root)
    span = max(1e-9, ended - started)
    same = pid is not None and pid == after.get('pid')
    whole = source == 'health.reader.cpu_s'  # summed over every process and across restarts: valid over any span
    answered = (after.get('answered') or 0) - (before.get('answered') or 0) if same or whole else None
    cpu = cpu1 - cpu0 if (same or whole) and cpu0 is not None and cpu1 is not None else None
    rows0 = {row.get('pid'): row for row in before.get('processes') or ()}
    processes = [{**{key: row.get(key) for key in ('role', 'slot', 'pid', 'state', 'restarts')},
                  'answered': (row.get('answered') or 0) - ((rows0.get(row.get('pid')) or {}).get('answered') or 0),
                  'cpu_s': round((row.get('cpu_s') or 0) - ((rows0.get(row.get('pid')) or {}).get('cpu_s') or 0), 3)}
                 for row in after.get('processes') or ()]
    return {'name': name, 'start': started, 'end': ended, 'seconds': round(span, 1), 'case': case, 'reader_pid': pid,
            'stages': stage_delta(after.get('stages'), before.get('stages')),
            'stage_bounds': (after.get('stages') or {}).get('bounds_ms'), 'restarted': not same, 'answered': answered,
            'answers_per_s': round(answered / span, 1) if answered is not None else None,
            'reader_cores': round(cpu / span, 3) if cpu is not None else None, 'cpu_source': source,
            'reader_cores_proc_sum': proc_cores(procs0, procs1, span), 'rss_mb': after.get('rss_mb'),
            'query_processes': after.get('query_processes'), 'processes': processes,
            'cpu_ms_per_answer': round(cpu * 1000 / answered, 2) if cpu is not None and answered else None,
            'handed_off': (after.get('handed_off') or 0) - (before.get('handed_off') or 0),
            'queued_at_end': after.get('queued'), 'thread_count': len(threads1),
            'switch_interval': prof1.get('switch_interval'), 'threads': thread_classes(threads0, threads1, span, pid),
            'blocked': blocked,
            'kinds': profile_delta(prof0, prof1), 'front_kinds': profile_delta(prof0, prof1, roles=('front',)),
            'profile_span_s': round(max((body.get('at') or 0) for body in prof1.values()) -
                                    max((body.get('at') or 0) for body in prof0.values()), 1) if prof0 and prof1 else None,
            'wal_before': wal0, 'wal_after': wal1}


SWEEP_CYCLE = ('state', 'session', 'seat_facts', 'quota', 'live cards', 'v1 live page', 'question page', 'changes page')


def sweep(rig, ctx, callers, seconds, version):
    """``callers`` closed-loop callers, each repeating one cycle of the mix's reads with no pause for ``seconds``
    (``SWEEP_CYCLE``: B3's ``state``, ``session``, ``seat_facts`` and ``quota``; B4's live set as cards; B5's first v1
    page of the live set, a question page (the Managers by role), a page of 100 ``changes``): the same calls whatever
    the count, each its own connection, spread per call at the caller."""
    stop_at, calls, lock = time.monotonic() + seconds, [], threading.Lock()

    def one(index):
        client, rng = Client(rig.socket), random.Random(index)
        while time.monotonic() < stop_at:
            eid = ctx['sessions'][rng.randrange(len(ctx['sessions']))][0]
            sock = ctx['sockets'][rng.randrange(len(ctx['sockets']))]
            cycle = (('state', 'state', {'execution_id': eid}), ('session', 'session', {'id': eid, 'fields': 'card'}),
                     ('seat_facts', 'seat_facts', {'socket': sock}), ('quota', 'quota', {}),
                     ('live cards', 'live', {'fields': 'card', 'limit': 500}),
                     ('v1 live page', 'list', {'live': True, 'summary': True, 'paged': True}),
                     ('question page', 'inventory', {'by': 'role', 'value': 'Manager', 'fields': 'summary'}),
                     ('changes page', 'changes', {'since': max(0, version - 100), 'fields': 'summary'}))
            for label, method, params in cycle:
                if time.monotonic() >= stop_at:
                    break
                began = time.monotonic()
                try:
                    client.request(method, deadline=began + 12, **params)
                    entry = {'ok': True}
                except (OSError, HostError, TimeoutError, ValueError) as error:
                    entry = {'ok': False, 'error': type(error).__name__}
                with lock:
                    calls.append({'kind': 'sweep', 'verb': label, 'at': time.time(),
                                  'ms': round((time.monotonic() - began) * 1000, 3), **entry})
    threads = [threading.Thread(target=one, args=(index,), daemon=True) for index in range(callers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(seconds + 20)
    return {'callers': callers, 'calls': len(calls), 'failed': sum(not c['ok'] for c in calls),
            'by_call': {label: by_verb(calls).get(label) for label in SWEEP_CYCLE}}


def tabs(rig, count, every, seconds):
    """``count`` App tabs, each walking the live set (v1 ``list live`` as summaries, every page) every ``every``
    seconds for ``seconds``: the App's live poll as each tab makes it, or (``count`` 1) one shared read of it."""
    stop_at, walks, lock = time.monotonic() + seconds, [], threading.Lock()

    def one(index):
        client = Client(rig.socket)
        time.sleep(every * index / max(1, count))  # tabs out of step, as the browser's timers are
        while time.monotonic() < stop_at:
            began, cursor, pages, ok = time.monotonic(), None, 0, True
            while True:
                try:
                    page = client.request('list', deadline=time.monotonic() + 12, summary=True, live=True, paged=True,
                                          cursor=cursor)
                except (OSError, HostError, TimeoutError, ValueError):
                    ok = False
                    break
                pages += 1
                if not page.get('has_more'):
                    break
                cursor = page['cursor']
            with lock:
                walks.append({'kind': 'tabs', 'verb': 'walk:live', 'at': time.time(), 'ok': ok, 'pages': pages,
                              'ms': round((time.monotonic() - began) * 1000, 3)})
            time.sleep(max(0.0, every - (time.monotonic() - began)))
    threads = [threading.Thread(target=one, args=(index,), daemon=True) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(seconds + every + 20)
    return {'tabs': count, 'every_s': every, 'walks': len(walks), **(by_verb(walks).get('walk:live') or {})}


# @beacon[
#   id=opc@rig.reader_profile,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The Reader profiled at full scale (clarification 122): B10's history, 500 stand-ins and the Reader on with ReaderProfile inside it; the whole load (streams and the mix, its callers in their own processes as the real ones) then the callers alone (readers_only), then the same calls at 1, 8 and 50 callers, then the App's live poll from 8 tabs against one shared read; per span the whole Reader's cores and CPU per answer (health.reader.cpu_s, the source named, a /proc sum over its processes beside it), each process's answers and CPU, the front's threads (user, system, runnable, context switches), the per-call-kind wall, CPU, SQLite, decoding and encoding merged over its query and bulk processes, and B3-B5 at the host (the answer stage plus the accept probe's accept, beside the callers).,
# ]
def reader_profile(rig):
    """Clarification 122: why the Reader's answers cost about 20 times their quiet CPU under concurrency. B10's
    setup (``--records`` of history, ``--live`` stand-ins, the Reader on, the Catalog's first build awaited) with the
    rig's profile inside the Reader (``host_main.ReaderProfile``); the quiet probes; ``load``, the whole load for
    ``--seconds`` (``--streaming`` streaming and the 200 callers, the App's held rows warmed); ``readers_only``, the
    callers alone for twice ``--hold``; the sweep, ``SWEEP_CYCLE`` at 1, 8 and 50 callers for ``--sweep-seconds``
    each; and the App's live poll, 8 tabs every 3 s against one shared walk every 3 s. Each span's Reader CPU per
    answer, its threads and its own per-call-kind profile land in ``reader.json`` and ``reader.md``."""
    import test_claude_reader_kit as kit  # line B's write-ahead-log reader
    args, result = rig.args, rig.result
    result['clone'] = rig.clone(rig.root, args.records)
    start_s, health = rig.start_host()
    rig.remember_reader(health)
    health, first_build_s = serving(rig, health)
    if first_build_s is None or (health.get('reader') or {}).get('state') != 'serving':
        raise RuntimeError(f"no serving Reader with a Catalog: {health.get('reader')}")
    result['cold'] = {'records': args.records, 'start_s': start_s, 'first_build_s': first_build_s}
    plan, roles = live_plan(args.live)
    sessions, launch_s = rig.launch(args.live, 'live', plan)
    managers = [s for s, role in zip(sessions, roles) if role == 'Manager']
    others = [s for s, role in zip(sessions, roles) if role != 'Manager']
    ctx = {'sessions': sessions, 'managers': managers, 'streaming': others[:args.streaming],
           'idle': others[args.streaming:args.streaming + args.idle] or others[-1:],
           'programs': sorted({plan(i)['program'][4:10] for i in range(args.live) if 'program' in plan(i)}),
           'sockets': [plan(i)['socket_handle'] for i in range(len(sessions))]}
    result['live'] = {'count': len(sessions), 'launch_s': launch_s}
    result['quiet'], _ = quiet(rig, ctx, questions=True)
    samples, stop = [], threading.Event()
    sampling = sampler(rig, samples, stop, every=2, extra=lambda: {'wal_bytes': wal_bytes(rig.root)})
    callers = mix_callers(rig, ctx)
    result['held_warm'] = callers.warm()
    if rig.tracing:  # the accept no host stamp sees, through every span (B3-B5 at the host)
        rig.accept_probe = AcceptProbe(rig, [eid for eid, _ in ctx['sessions']], ctx['idle'])
    phases = []
    if ctx['streaming'] and args.seconds > 0:
        streams_s = args.seconds
        _, result['streams_started'] = start_streams(rig, ctx['streaming'], streams_s)
        ends = time.time() + streams_s
        callers.start()
        phases.append(profile_phase(rig, kit, 'load', lambda: time.sleep(max(0.0, ends - time.time()))))
        time.sleep(max(0.0, ends + 5 - time.time()))
    else:
        callers.start()
    phases.append(profile_phase(rig, kit, 'readers_only', lambda: time.sleep(2 * args.hold)))
    result['callers_still_in_a_call'] = callers.stop()
    result['callers_shape'] = callers.describe()
    try:
        version = rig.call('changes', since=HELD_PROBE_SINCE, fields='card', limit=1).get('version') or 0
    except (OSError, HostError):
        version = 0
    for count in SWEEP:
        time.sleep(3)  # the queue drains between steps
        phases.append(profile_phase(rig, kit, f'sweep {count}', lambda: sweep(rig, ctx, count, args.sweep_seconds,
                                                                                 version)))
    for count in (8, 1):
        time.sleep(3)
        phases.append(profile_phase(rig, kit, f'live poll, {count} tab{"s" if count > 1 else ""}',
                                    lambda: tabs(rig, count, 3.0, args.sweep_seconds)))
    stop.set()
    sampling.join(10)
    accepted = []
    if rig.accept_probe is not None:
        rig.accept_probe.stop()
        accepted, result['accept_probe'] = rig.accept_probe.matched(keep=args.out)
    costs = unit_costs(result['quiet'])
    labels = {'live cards': 'live', 'v1 live page': 'list', 'question page': 'inventory', 'changes page': 'changes'}
    for phase in phases:
        seen = {}
        if phase['name'] in ('load', 'readers_only'):
            mine = [entry for entry in callers.calls if phase['start'] <= entry['at'] < phase['end']]
            phase['callers'] = {'calls': len(mine), 'failed': sum(not entry['ok'] for entry in mine),
                                'by_verb': by_verb(mine), 'work': work_share(mine, costs)}
            seen = {verb: row for verb, row in phase['callers']['by_verb'].items()
                    if not verb.startswith(('walk:', 'request:')) and verb != 'caller'}
        elif isinstance(phase.get('case'), dict) and 'by_call' in phase['case']:  # the sweep's own calls, by label
            seen = {labels.get(label, label): row for label, row in phase['case']['by_call'].items() if row}
        phase['at_host'] = at_host(phase.get('stages'), seen, accept_window(accepted, phase['start'], phase['end']),
                                   phase.get('stage_bounds') or ())
    result['phases'] = phases
    result['machine'] = load_note(samples)
    result['budgets'] = {'reader': {phase['name']: {key: phase.get(key) for key in
                                                    ('answers_per_s', 'reader_cores', 'cpu_ms_per_answer')}
                                    for phase in phases},
                         'B3_B5_at_host': {phase['name']: at_host_verdict(phase['at_host']) for phase in phases}}


def report_reader(result):
    tree, load = result.get('host_tree') or {}, result.get('machine') or {}
    lines = [f"# Rig reader · {time.strftime('%Y-%m-%d %H:%M', time.localtime(result['started_at']))}", '',
             f"- host measured: {tree.get('ref') or tree.get('scripts')} · commit {tree.get('commit')} · tree "
             f"{tree.get('tree') or ('dirty' if tree.get('dirty') else 'clean')} · rows {result['args'].get('rows')} · "
             f"sync {result['args'].get('sync')} · the Reader on, profiled inside (host_main.ReaderProfile)",
             f"- history {(result.get('clone') or {}).get('written')} records · cold start "
             f"{(result.get('cold') or {}).get('start_s')} s · first build {(result.get('cold') or {}).get('first_build_s')} s"
             f" · live {(result.get('live') or {}).get('count')} · the App's held rows: {json.dumps(result.get('held_warm'))}",
             f"- machine: load average {load.get('loadavg1_mean')} (max {load.get('loadavg1_max')}) · all cores busy "
             f"{load.get('cores_busy_mean')} (max {load.get('cores_busy_max')}) of {load.get('cores')}",
             f"- the callers (load, readers_only): {json.dumps(result.get('callers_shape'))} · the sweep's callers and "
             f"the live poll's tabs: threads of the rig's own process · the accept probe (every span): "
             f"{json.dumps(result.get('accept_probe'))}", '',
             at_host_md(result.get('phases') or [], 'B3–B5 at the host, per span (§11: the 99th percentile at the '
                                                     'host)'),
             '## Per span: the Reader process', '',
             '| span | s | answers / s | Reader cores (its /proc sum) | CPU ms an answer | source | RSS MB | query '
             'processes | front threads | queued at end | log frames before → after |',
             '|---|---|---|---|---|---|---|---|---|---|---|']
    for phase in result.get('phases') or []:
        lines.append(f"| {phase['name']} | {phase['seconds']} | {phase.get('answers_per_s')} | {phase.get('reader_cores')} "
                     f"({phase.get('reader_cores_proc_sum')}) | {phase.get('cpu_ms_per_answer')} | {phase.get('cpu_source')} | "
                     f"{phase.get('rss_mb')} | {phase.get('query_processes')} | {phase.get('thread_count')} | "
                     f"{phase.get('queued_at_end')} | {(phase.get('wal_before') or {}).get('frames')} → "
                     f"{(phase.get('wal_after') or {}).get('frames')} |")
    lines += ['', '## Per span: each Reader process (answers and CPU seconds in the span, from health.reader.processes)', '']
    for phase in result.get('phases') or []:
        rows = phase.get('processes') or []
        if rows:
            lines.append(f"- {phase['name']}: " + '; '.join(
                f"{row.get('role')}{'' if row.get('slot') is None else ' ' + str(row.get('slot'))} pid {row.get('pid')} "
                f"{row.get('state')} restarts {row.get('restarts')} answered {row.get('answered')} cpu {row.get('cpu_s')} s"
                for row in rows))
    lines += ['', '## Per span: what makes up its CPU, by thread (cores; context switches a second)', '',
              '| span | class | threads | on CPU | user | system | runnable, waiting | voluntary | involuntary |',
              '|---|---|---|---|---|---|---|---|---|']
    for phase in result.get('phases') or []:
        for group, row in (phase.get('threads') or {}).items():
            lines.append(f"| {phase['name']} | {group} | {row['threads']} | {row['cores']} | {row['user_cores']} | "
                         f"{row['sys_cores']} | {row['runqueue_cores']} | {row['voluntary_per_s']} | "
                         f"{row['involuntary_per_s']} |")
    lines += ['', "## Per span: what the Reader's threads are in (threads on average, from /proc/PID/task/TID/syscall), "
              'and the futex words they wait on most', '']
    for phase in result.get('phases') or []:
        blocked = phase.get('blocked') or {}
        states = '; '.join(f"{group}: " + ', '.join(f'{state} {share}' for state, share in sorted(found.items(),
                                                                                                  key=lambda i: -i[1]))
                           for group, found in sorted((blocked.get('threads_by_state') or {}).items()))
        words = '; '.join(f"{word['group']} {word['threads']} on {word['where']}" for word in blocked.get('futex_words') or [])
        lines.append(f"- {phase['name']} ({blocked.get('samples')} samples): {states} · futex words: {words or 'none'}")
    lines += ['', "## Per span and call kind, inside the Reader's query and bulk processes, merged (mean ms a request; "
              "wait = wall less the thread's CPU; queued: in that process; the front holds the queue)", '',
              '| span | kind | n | queued | wall | CPU | SQLite (wall) | decode | encode | wait | rows |',
              '|---|---|---|---|---|---|---|---|---|---|---|']
    for phase in result.get('phases') or []:
        for kind, row in (phase.get('kinds') or {}).items():
            lines.append(f"| {phase['name']} | {kind} | {row['n']} | {row['queued_ms']} | {row['wall_ms']} | "
                         f"{row['cpu_ms']} | {row['sqlite_ms']} | {row['decode_ms']} | {row['encode_ms']} | "
                         f"{row['wait_ms']} | {row['rows']} |")
    lines += ['', "## The front's own (it reads nothing itself on a host with line B's processes)", '']
    for phase in result.get('phases') or []:
        front = (phase.get('front_kinds') or {}).get('all') or {}
        lines.append(f"- {phase['name']}: {front.get('n', 0)} requests answered in the front")
    lines += ['', '## The sweep and the live poll, at the caller (p50 / p99 ms)', '']
    for phase in result.get('phases') or []:
        case = phase.get('case') or {}
        if 'by_call' in case:
            calls = ', '.join(f"{label} {row.get('p50')} / {row.get('p99')}" for label, row in case['by_call'].items() if row)
            lines.append(f"- {phase['name']}: {case.get('calls')} calls, {case.get('failed')} failed · {calls}")
        elif 'tabs' in case:
            lines.append(f"- {phase['name']}: {case.get('walks')} walks, p50 {case.get('p50')} / p99 {case.get('p99')} ms")
    for phase in result.get('phases') or []:
        work = (phase.get('callers') or {}).get('work')
        if work:
            lines.append(f"- {phase['name']}, the callers' work (count × quiet cost): the App {work.get('app_share')}, "
                         + ', '.join(f"{kind} {row['share']}" for kind, row in (work.get('by_kind') or {}).items()))
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=('w1', 'full', 'crash', 'powercut', 'b10', 'reader'))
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
    parser.add_argument('--callers', type=int, default=200, help='full, b10: callers replaying the mix (callers.MIX)')
    parser.add_argument('--rss-cap-mb', type=float, default=24000, help="full: stop the storm if the host's RSS passes this")
    parser.add_argument('--rows', choices=('inline', 'file'), default=None, help="R1's rows mode for the scratch host")
    parser.add_argument('--sync', choices=('inline', 'group'), default=None, help="R2's sync mode for the scratch host")
    parser.add_argument('--kill-after', type=float, default=20, help='crash, powercut: seconds of streaming before the kill')
    parser.add_argument('--senders', type=int, default=4, help='crash, powercut: threads sending to the idle sessions')
    parser.add_argument('--split', action='store_true', help="time every core step and commit (CPU and off-CPU)")
    parser.add_argument('--hold', type=float, default=30, help='b10: seconds of each hold (warm-up; baseline twice it)')
    parser.add_argument('--freeze', type=float, default=60, help="b10: seconds the Reader is frozen")
    parser.add_argument('--flood', type=int, default=600, help='b10: callers at once in the flood')
    parser.add_argument('--slow', type=int, default=16, help='b10: callers that never read their reply')
    parser.add_argument('--abandoned', type=int, default=64, help='b10: callers that hang up after sending')
    parser.add_argument('--sweep-seconds', type=float, default=30, help='reader: seconds of each sweep and live-poll span')
    parser.add_argument('--callers-shape', choices=('processes', 'threads'), default='processes',
                        help="the mix's callers each as the real one runs (the App's process, each script's own), or "
                             "every caller a thread of the rig's process (the shape before line F leg 9)")
    parser.add_argument('--trace', choices=('on', 'off'), default='on',
                        help="b10, reader: the scratch host's per-request trace and the accept probe (B3-B5 at the "
                             "host); off keeps the stages alone")
    args = parser.parse_args(argv)
    if args.mode in ('b10', 'reader'):
        if args.reader == 'off':
            parser.error(f'{args.mode} measures the Reader: it runs with the Reader on')
        args.reader = 'on'  # the scratch host's start override (ruling 30)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rig = Rig(args)
    try:
        {'w1': w1, 'full': full, 'crash': crash, 'powercut': lambda rig: crash(rig, power=True),
         'b10': b10, 'reader': reader_profile}[args.mode](rig)
    except BaseException as error:
        rig.result['error'] = f'{type(error).__name__}: {error}'
        raise
    finally:
        rig.close()
        (out / f'{args.mode}.json').write_text(json.dumps(rig.result, indent=1, default=str))
        if 'budgets' in rig.result:
            (out / f'{args.mode}.md').write_text({'full': report_full, 'b10': report_b10,
                                                  'reader': report_reader}.get(args.mode, report)(rig.result))
        if args.mode in ('b10', 'reader') and 'budgets' in rig.result:  # before_main.sh's summary carries it
            spans = (rig.result.get('storm') or {}).get('phases') if args.mode == 'b10' else rig.result.get('phases')
            (out / 'at-host.md').write_text(at_host_md(spans or [], f'B3–B5 at the host · {args.mode}'))
        elif 'verdict' in rig.result:
            (out / f'{args.mode}.md').write_text(f"# Rig {args.mode}\n\n- host: {rig.result.get('host_tree')}\n- kill: "
                                                 f"{rig.result.get('kill')} · machine at the kill "
                                                 f"{rig.result.get('machine_at_kill')}\n- restart: {rig.result.get('restart')}\n"
                                                 f"- cut back: {rig.result.get('cut_back')}\n- verdict: "
                                                 f"{json.dumps(rig.result['verdict'])}\n")
        (out / 'host.log').write_bytes((rig.scratch / 'host.log').read_bytes()[-200000:])
    return 0


if __name__ == '__main__':
    sys.exit(main())
