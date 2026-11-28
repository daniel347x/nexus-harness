"""The scale rig's driver (contract rev 1 [ap:HHYXMF] §11): a scratch host, stand-in agents, measurements.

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
``--reader on|off`` is the scratch host's start override of line B's Reader switch (a tree without the Reader
ignores it).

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

from claude_headless.client import Client, HostError  # noqa: E402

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


def pct(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(fraction * len(ordered)))], 3)


def spread(values):
    return {'n': len(values), 'p50': pct(values, .5), 'p99': pct(values, .99), 'max': round(max(values), 3)
            if values else None, 'mean': round(statistics.fmean(values), 3) if values else None}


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
        for name in ('agent.py', 'host_main.py'):
            shutil.copy2(HERE / name, self.rig_dir / name)
        self.host_scripts, self.result['host_tree'] = host_tree(self.scratch, getattr(args, 'host_ref', None),
                                                                getattr(args, 'host_scripts', None))

    def call(self, method, **params):
        return self.client.call(method, **params)

    def start_host(self):
        argv = [sys.executable, '-X', 'utf8', str(self.rig_dir / 'host_main.py'), '--state-root', str(self.root),
                '--socket-path', str(self.socket), '--reports', str(self.reports),
                '--host-scripts', str(self.host_scripts),
                *(['--reader', self.args.reader] if getattr(self.args, 'reader', None) else []),
                '--frame-rate', str(self.args.frame_rate), '--hook-every', str(self.args.hook_every),
                '--permission-every', str(self.args.permission_every)]
        started = time.monotonic()
        self.host = subprocess.Popen(argv, stdout=self.log, stderr=self.log, start_new_session=True)
        while True:
            if self.host.poll() is not None:
                raise RuntimeError(f'rig host exited {self.host.returncode}; see {self.scratch / "host.log"}')
            try:
                health = self.call('health')
                break
            except (OSError, HostError):
                time.sleep(.02)
        return round(time.monotonic() - started, 3), health

    def launch(self, count, label):
        def one(index):
            sid = str(uuid.uuid4())
            row = self.call('launch', native_uuid=sid, cwd=str(self.cwd), model='haiku', effort='low',
                            system_prompt='rig stand-in', role='worker', labels={'title': f'rig {label} {index}'})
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

    def indexed_frames(self):
        """Frames the host has indexed, read from the scratch store read-only (never the live one)."""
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


def w1(rig):
    args = rig.args
    start_s, health = rig.start_host()
    rig.result['host_start_s'] = start_s
    streaming, streaming_s = rig.launch(args.streaming, 'stream')
    idle, idle_s = rig.launch(args.idle, 'idle')
    rig.result['launch_s'] = {'streaming': streaming_s, 'idle': idle_s}
    before = rig.call('health')
    window_start = time.time()
    sends, rig.result['streams_started'] = start_streams(rig, streaming, args.seconds)
    samples, pings, stop = [], [], threading.Event()

    def sample():
        while not stop.is_set():
            entry = {'t': time.time(), **(proc(rig.host.pid) or {}), 'machine': machine()}
            try:
                entry['indexed'] = rig.indexed_frames()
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
    return {'stalls_over_50ms': stalls, 'longest_step_ms': max((entry['ms'] for entry in inside), default=0),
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
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=('w1',))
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
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rig = Rig(args)
    try:
        w1(rig)
    except BaseException as error:
        rig.result['error'] = f'{type(error).__name__}: {error}'
        raise
    finally:
        rig.close()
        (out / f'{args.mode}.json').write_text(json.dumps(rig.result, indent=1, default=str))
        if 'budgets' in rig.result:
            (out / f'{args.mode}.md').write_text(report(rig.result))
        (out / 'host.log').write_bytes((rig.scratch / 'host.log').read_bytes()[-200000:])
    return 0


if __name__ == '__main__':
    sys.exit(main())
