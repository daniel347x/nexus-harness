"""The App's own sampler (P3 [ap:Y1I5DT] §5 W2.0, D5): every route timed, and the busiest threads' stacks written
when the App passes one core, so the next CPU episode names its consumer.

A witness only, and it must stay one: it reads /proc/self and sys._current_frames(); it never attaches a debugger,
signals a thread or takes a lock a request waits on. A request hands over its timing with one deque append after
its reply; the pane-sampler thread folds them into the minute and writes every line but a slow request's own.
Every line goes to the App's log (stderr, transcription-pane.log) beside ClaudeList's slow-lap and missed-row lines.
"""
from __future__ import annotations

from collections import deque
import json
import os
import re
import sys
import sysconfig
import threading
import time

SLOW_WALL_S = 0.25  # a request over this wall time gets its own `route` line ...
SLOW_CPU_S = 0.1    # ... and so does one over this much of its thread's CPU
EVERY_S = 5.0       # the sampler's lap: one read of /proc/self/stat and of each thread's stat
WINDOW_S = 60.0     # the process's CPU is judged over the last minute
BLOCK_GAP_S = 60.0  # at most one `sampler` block a minute
BUSIEST = 12        # threads named in a block
FRAMES = 8          # frames per named thread, innermost first
PILE = 30           # from this many Python threads, a block also counts them by their top frame
CLOCK_TICKS = os.sysconf('SC_CLK_TCK')
APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep  # the companion snapshot's root
# A frame's file is written relative to the App's root or Python's own library (transcription-pane/server.py beside
# http/server.py), longest root first; anything else by its name.
_ROOTS = sorted({APP_ROOT, *(os.path.join(sysconfig.get_paths()[key], '')
                             for key in ('stdlib', 'platstdlib', 'purelib', 'platlib'))}, key=len, reverse=True)
_COMMIT = re.compile(r'[0-9a-f]{40}')
_OPENCODE_IDS = (('ses_', '{sessionID}'), ('msg_', '{messageID}'), ('prt_', '{partID}'))


# @beacon[
#   id=opc-pane@route_name,
#   slice_labels=opc-pane,opc-host-callers,
#   kind=ast,
#   comment=The route a request is timed under: its path with ids replaced by parameter names. API ids ride the query so most routes are their path; three shapes carry ids: /src/companion|nexus/{commit}/asset; /files/{path}; and OpenCode ses_/msg_/prt_ under /oc/ as {sessionID}/{messageID}/{partID}.,
# ]
def route_name(path: str) -> str:
    """The path with the ids in it replaced by their parameter names (the query is never part of a route)."""
    for prefix in ('/src/companion/', '/src/nexus/'):
        if path.startswith(prefix):
            commit, sep, rest = path[len(prefix):].partition('/')
            return prefix + '{commit}/' + rest if sep and _COMMIT.fullmatch(commit) else path
    if path.startswith('/files/'):
        return '/files/{path}'
    if path.startswith('/oc/'):
        return '/'.join(next((name for prefix, name in _OPENCODE_IDS if part.startswith(prefix)), part)
                        for part in path.split('/'))
    return path


def _log(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _ms(seconds: float) -> float:
    return round(seconds * 1000, 1)


def _ticks(stat_path: str) -> int:
    """utime + stime in clock ticks from one /proc stat file: fields 14 and 15, counted after the ')' that closes
    the command name (which may itself hold spaces or parentheses)."""
    with open(stat_path, 'rb') as handle:
        data = handle.read()
    fields = data[data.rindex(b')') + 1:].split()
    return int(fields[11]) + int(fields[12])


def _where(frame) -> str:
    name = frame.f_code.co_filename
    name = next((name[len(root):] for root in _ROOTS if name.startswith(root)), os.path.basename(name))
    return f'{name}:{frame.f_lineno} {frame.f_code.co_name}'


def _stack(frame, limit: int) -> list[str]:
    """A thread's top frames, innermost first, without reading any source file."""
    frames = []
    while frame is not None and len(frames) < limit:
        frames.append(_where(frame))
        frame = frame.f_back
    return frames


def _top(frame) -> str:
    """A thread's top frame; when that frame is not the App's own code (threading's wait, a socket read), also the
    App frame under it, so a pile of parked threads is named by where in the App they wait."""
    top, inner = _where(frame), frame
    while frame is not None:
        if frame.f_code.co_filename.startswith(APP_ROOT):
            return top if frame is inner else f'{top} < {_where(frame)}'
        frame = frame.f_back
    return top


# @beacon[
#   id=opc-pane@PaneSampler,
#   slice_labels=opc-pane,opc-host-callers,
#   kind=ast,
#   comment=The App's own CPU witness (P3 W2.0), started by main as the pane-sampler thread. record() takes each request's timing from Handler._route after its reply: one deque append, plus a `route` line when over 250 ms wall or 100 ms CPU. Reads /proc/self and sys._current_frames only; never signals a thread or holds a lock a request needs.,
# ]
class PaneSampler:
    """Every route timed (`route` and `route-minute` lines) and, past one core, a `sampler` block."""

    def __init__(self, *, out=None, clock=time.monotonic, proc: str = '/proc/self', every: float = EVERY_S):
        self.out = out or _log
        self.clock, self.proc, self.every = clock, proc, every
        self._done = deque(maxlen=50_000)  # (route, wall s, CPU s) per finished request; the sampler drains it
        self._minute: dict[str, list] = {}  # route -> [count, wall, wall max, CPU, CPU max], the sampler's own
        self._minute_at = None
        self._samples = deque()  # (at, process ticks, {native id: ticks}): the last minute and the one before it
        self._block_at = None
        self._failed_at = None
        self._stop = threading.Event()
        self.thread = None

    def start(self) -> PaneSampler:
        self.thread = threading.Thread(target=self._run, name='pane-sampler', daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self.thread is not None:
            self.thread.join(5)

    def _run(self) -> None:
        while not self._stop.wait(self.every):
            try:
                self.step()
            except Exception as error:  # noqa: BLE001 - a witness never dies of one bad lap; one line a minute at most
                now = self.clock()
                if self._failed_at is None or now - self._failed_at >= 60:
                    self._failed_at = now
                    self.out(f'pane sampler lap failed: {error!r}')

    def record(self, path: str, method: str, status, wall_s: float, cpu_s: float, nbytes, tab, threads: int) -> None:
        """One finished request, on its own thread after its reply was written."""
        route = route_name(path)
        self._done.append((route, wall_s, cpu_s))
        if wall_s > SLOW_WALL_S or cpu_s > SLOW_CPU_S:
            line = {'route': route, 'method': method, 'status': status, 'wall_ms': _ms(wall_s), 'cpu_ms': _ms(cpu_s),
                    'bytes': nbytes, **({'tab': tab} if tab else {}), 'threads': threads}
            self.out('route ' + json.dumps(line, ensure_ascii=False))

    # @beacon[
    #   id=opc-pane@PaneSampler.step,
    #   slice_labels=opc-pane,opc-host-callers,
    #   kind=ast,
    #   comment=The pane-sampler thread's 5 s lap: folds finished requests into the minute (one `route-minute` line per route each minute: count, total and max wall and CPU); reads /proc/self/stat and every task's stat; when the last 60 s used over one core, writes at most one `sampler` block a minute: the 12 busiest threads (name, CPU, top 8 frames) and, at 30 threads or more, a count by top frame.,
    # ]
    def step(self) -> None:
        now = self.clock()
        self._fold(now)
        try:
            ticks, threads = _ticks(self.proc + '/stat'), self._threads()
        except OSError:
            return  # no /proc to read: the route lines go on, the CPU judgement waits
        samples = self._samples
        samples.append((now, ticks, threads))
        while len(samples) > 1 and now - samples[1][0] >= WINDOW_S:
            samples.popleft()  # keep the newest sample that is at least a minute old as the baseline
        at, base, base_threads = samples[0]
        span = now - at
        if span < WINDOW_S:
            return
        cores = (ticks - base) / CLOCK_TICKS / span
        if cores <= 1 or (self._block_at is not None and now - self._block_at < BLOCK_GAP_S):
            return
        self._block_at = now
        self.out(self._block(cores, span, (ticks - base) / CLOCK_TICKS, threads, base_threads))

    def _fold(self, now: float) -> None:
        table = self._minute
        while True:
            try:
                route, wall, cpu = self._done.popleft()
            except IndexError:
                break
            row = table.get(route)
            if row is None:
                table[route] = [1, wall, wall, cpu, cpu]
            else:
                row[0] += 1
                row[1] += wall
                row[2] = max(row[2], wall)
                row[3] += cpu
                row[4] = max(row[4], cpu)
        if self._minute_at is None:
            self._minute_at = now
        if now - self._minute_at < 60:
            return
        self._minute_at, self._minute = now, {}
        if table:
            self.out('\n'.join('route-minute ' + json.dumps({
                'route': route, 'count': count, 'wall_ms': _ms(wall), 'wall_max_ms': _ms(wall_max),
                'cpu_ms': _ms(cpu), 'cpu_max_ms': _ms(cpu_max)}, ensure_ascii=False)
                for route, (count, wall, wall_max, cpu, cpu_max)
                in sorted(table.items(), key=lambda item: (-item[1][3], item[0]))))

    def _threads(self) -> dict[int, int]:
        task, used = self.proc + '/task', {}
        for name in os.listdir(task):
            try:
                used[int(name)] = _ticks(f'{task}/{name}/stat')
            except (OSError, ValueError):
                pass  # the thread ended between the listing and its read
        return used

    def _comm(self, native_id: int):
        try:
            with open(f'{self.proc}/task/{native_id}/comm', encoding='utf-8', errors='replace') as handle:
                return handle.read().strip()
        except OSError:
            return None

    def _block(self, cores: float, span: float, cpu_s: float, threads: dict, base_threads: dict) -> str:
        named = {thread.native_id: thread for thread in threading.enumerate()}
        frames = sys._current_frames()
        used = []
        for native_id, ticks in threads.items():
            before = base_threads.get(native_id, 0)
            used.append((ticks - (before if before <= ticks else 0), native_id))  # a reused id started over
        used.sort(reverse=True)
        lines = ['sampler ' + json.dumps({'cores': round(cores, 2), 'window_s': round(span, 1), 'cpu_s': round(cpu_s, 1),
                                          'threads': len(named), 'tasks': len(threads)})]
        for ticks, native_id in used[:BUSIEST]:
            if ticks <= 0:
                break
            thread = named.get(native_id)
            frame = frames.get(thread.ident) if thread is not None else None
            lines.append('sampler-thread ' + json.dumps({
                'name': thread.name if thread is not None else self._comm(native_id), 'native_id': native_id,
                'cpu_s': round(ticks / CLOCK_TICKS, 2), 'frames': _stack(frame, FRAMES)}, ensure_ascii=False))
        if len(named) >= PILE:
            piles: dict[str, int] = {}
            for thread in named.values():
                frame = frames.get(thread.ident)
                if frame is not None:
                    key = _top(frame)
                    piles[key] = piles.get(key, 0) + 1
            lines.append('sampler-waiters ' + json.dumps({'threads': len(named), 'top_frames': [
                {'frame': key, 'count': count} for key, count in sorted(piles.items(), key=lambda item: -item[1])]},
                ensure_ascii=False))
        del frames
        return '\n'.join(lines)
