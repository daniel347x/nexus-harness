"""What the core's one thread spends its time on: per-verb counters and the slow-step recorder (contract rev 1
[ap:HHYXMF] §6 `verbs` and `slow_steps`; line F, phase 0). Cheap enough to leave on; it observes and decides nothing.

``attach(host)`` builds one ``Metrics`` and plugs it into K0's seams: ``Host.connection`` calls ``begin(packet,
peer_pid)`` just before dispatch, ``end(token, reply_bytes, ok)`` once the reply is written and ``release()`` as the
connection ends; its health part adds ``verbs`` (per verb since this host started: requests, errors, lost replies,
total and largest time from the parsed request to the written reply, a fixed-bucket latency histogram with p50/p99, the
largest and total reply size), the same fields per operation and per caller (``verbs_by_operation``,
``verbs_by_caller``: P1 [ap:NQ6Z23] §5.2, each map at most 64 keys) and ``slow_steps`` to ``health``; its serve part
times every step of the serving loop.

How steps are seen: asyncio's event loop runs every ready handle (a task step, a callback, a timer) through
``asyncio.events.Handle._run``. The serve part wraps that one method, once per process; the wrapper times only handles
of the loop it was started for (one dictionary lookup otherwise) and records each step that holds the thread at least
``STALL_MS`` (50 ms): when, how long, which coroutine or callback, the verb, operation and caller its connection was
answering, that caller's pid and where it suspended. Its totals give the thread's busy fraction. If a future Python renames the method, ``slow_steps`` says
unavailable and the host runs exactly as before.
"""
import asyncio
import os
import re
import time
from bisect import bisect_left
from collections import deque

STALL_MS = 50
RECENT_STALLS = 200          # the newest stalls kept in memory, oldest dropped
STEP_KINDS = 64              # distinct step names aggregated; the rest are counted under '(other)'
VERB_KINDS = 128             # distinct verb names counted; the rest are counted under '(other)'
MAP_KEYS = 64                # P1 §5.2: each per-operation and per-caller map holds at most 64 keys, '(other)' among them
CALLER = re.compile(r'[a-z0-9_.-]{1,32}')  # P1 §5.1: a caller label; anything else counts as '(invalid)'
BUCKETS_MS = (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000)  # upper bounds; one more bucket is beyond

_perf = time.perf_counter
_RECORDERS = {}               # loop -> StepRecorder
_ORIGINAL_RUN = None


def _timed_run(handle):
    recorder = _RECORDERS.get(handle._loop)
    if recorder is None:
        return _ORIGINAL_RUN(handle)
    started = _perf()
    _ORIGINAL_RUN(handle)
    elapsed = _perf() - started
    recorder.steps += 1
    recorder.busy += elapsed
    if elapsed >= recorder.threshold:
        recorder.stall(handle, elapsed)


def bucket_p(buckets, fraction):
    """The upper bound (ms) of the bucket holding the given fraction of observations; None when empty, and the
    string '>10000' when it falls beyond the last bound."""
    total = sum(buckets)
    if not total:
        return None
    need, seen = fraction * total, 0
    for index, count in enumerate(buckets):
        seen += count
        if seen >= need:
            return BUCKETS_MS[index] if index < len(BUCKETS_MS) else f'>{BUCKETS_MS[-1]}'
    return f'>{BUCKETS_MS[-1]}'


class VerbStats:
    __slots__ = ('count', 'errors', 'total', 'longest', 'reply_max', 'reply_total', 'lost', 'buckets')

    def __init__(self):
        self.count = self.errors = self.reply_max = self.reply_total = self.lost = 0
        self.total = self.longest = 0.0
        self.buckets = [0] * (len(BUCKETS_MS) + 1)

    def add(self, elapsed, reply_bytes, ok):
        self.count += 1
        self.errors += 0 if ok else 1
        self.total += elapsed
        self.longest = max(self.longest, elapsed)
        self.buckets[bisect_left(BUCKETS_MS, elapsed * 1000)] += 1
        if reply_bytes is None:
            self.lost += 1
        else:
            self.reply_total += reply_bytes
            self.reply_max = max(self.reply_max, reply_bytes)

    def view(self, verb):
        return {'verb': verb, 'count': self.count, 'errors': self.errors, 'lost_replies': self.lost,
                'total_ms': round(self.total * 1000, 3), 'mean_ms': round(self.total * 1000 / self.count, 3)
                if self.count else None, 'max_ms': round(self.longest * 1000, 3),
                'p50_ms': bucket_p(self.buckets, .5), 'p99_ms': bucket_p(self.buckets, .99),
                'reply_max_bytes': self.reply_max, 'reply_total_bytes': self.reply_total, 'buckets': list(self.buckets)}


class Request:
    """One request in flight on one connection: what ``VerbCounters.end`` needs, and what a stall names."""
    __slots__ = ('verb', 'operation', 'caller', 'peer_pid', 'started', 'task')

    def __init__(self, verb, started, task, operation=None, caller=None, peer_pid=None):
        self.verb, self.started, self.task = verb, started, task
        self.operation, self.caller, self.peer_pid = operation or verb, caller or '(unlabelled)', peer_pid


def caller_key(packet):
    """P1 §5.1: the packet's caller label as the counters key it, ``(unlabelled)`` without one and ``(invalid)`` for
    one that is not ``^[a-z0-9_.-]{1,32}$``. A label refuses nothing."""
    caller = packet.get('caller') if isinstance(packet, dict) else None
    if caller is None:
        return '(unlabelled)'
    return caller if isinstance(caller, str) and CALLER.fullmatch(caller) else '(invalid)'


# @beacon[
#   id=opc@VerbCounters,
#   slice_labels=opc-host-callers,
#   kind=ast,
#   comment=Aggregates core IPC timings per top-level method, per operation (antigravity.<operation> checked against the advertised list, else antigravity.(other)) and per caller label (P1 section 5.1; unlabelled and invalid counted apart), each map capped at 64 keys; requests handed to the Reader never enter them. The peer pid is kept only for the slow-step record.,
# ]
class VerbCounters:
    def __init__(self, operations=None):
        self.verbs = {}
        self.by_operation, self.by_caller = {}, {}
        self.operations = operations  # () -> the advertised Antigravity operations (Runtime.health), read once
        self.advertised = None
        self.inflight = {}  # task -> verb it is answering (the stall recorder names it)
        self.requests = {}  # task -> that Request: its operation, caller and peer pid (the stall recorder names them)

    def operation_key(self, verb, packet):
        """P1 §5.2: ``antigravity.<operation>`` for an advertised Neon operation, ``antigravity.(other)`` for any
        other; every other method is its own key."""
        if verb != 'antigravity':
            return verb
        if self.advertised is None:
            try:
                self.advertised = frozenset(self.operations() if self.operations is not None else ())
            except Exception:  # not read yet: asked again at the next Neon request, never a request failure
                return 'antigravity.(other)'
        params = packet.get('params')
        operation = params.get('operation') if isinstance(params, dict) else None
        return f'antigravity.{operation}' if isinstance(operation, str) and operation in self.advertised \
            else 'antigravity.(other)'

    @staticmethod
    def _slot(table, key):
        """The key a request counts under in a capped map, its entry made now so the cap holds under concurrency."""
        if key not in table and len(table) >= MAP_KEYS - 1:
            key = '(other)'
        if key not in table:
            table[key] = VerbStats()
        return key

    def begin(self, packet, peer_pid=None):
        method = packet.get('method') if isinstance(packet, dict) else None
        verb = method if isinstance(method, str) and len(method) <= 64 else '(invalid)'
        if verb not in self.verbs and len(self.verbs) >= VERB_KINDS:
            verb = '(other)'
        operation = self._slot(self.by_operation, self.operation_key(verb, packet))
        caller = self._slot(self.by_caller, caller_key(packet))
        task = asyncio.current_task()
        request = Request(verb, _perf(), task, operation, caller, peer_pid)
        if task is not None:
            self.inflight[task], self.requests[task] = verb, request
        return request

    def end(self, request, reply_bytes, ok):
        """From the parsed request to the written reply (None: the reply could not be written), counted under its
        verb, its operation and its caller. The task keeps its request in ``inflight`` and ``requests`` until the
        connection ends
        (``Metrics.release``): a reply written without yielding ends inside the very step a stall is measured in, and
        the stall must still name it."""
        elapsed = _perf() - request.started
        stats = self.verbs.get(request.verb)
        if stats is None:
            stats = self.verbs[request.verb] = VerbStats()
        stats.add(elapsed, reply_bytes, ok)
        for table, key in ((self.by_operation, request.operation), (self.by_caller, request.caller)):
            (table.get(key) or table.setdefault(key, VerbStats())).add(elapsed, reply_bytes, ok)

    def view(self):
        rows = [stats.view(verb) for verb, stats in self.verbs.items()]
        return sorted(rows, key=lambda row: (-row['total_ms'], row['verb']))

    @staticmethod
    def view_map(table):
        """One capped map as ``{key: today's per-verb fields}``, the busiest first."""
        rows = sorted(((key, stats.view(key)) for key, stats in table.items()),
                      key=lambda item: (-item[1]['total_ms'], item[0]))
        return dict(rows)


# @beacon[
#   id=opc@StepRecorder,
#   slice_labels=opc-basic,opc-host-core,
#   kind=ast,
#   comment=Times every step the host's event loop runs by wrapping asyncio's Handle._run once per process (only the installed loop's handles are timed); keeps the thread's busy time and every step of 50 ms or more with its coroutine, the verb, operation and caller its connection was answering, the caller's peer pid and where it suspended; an unknown asyncio shape leaves it unavailable, never a host failure.,
# ]
class StepRecorder:
    def __init__(self, threshold_ms=STALL_MS, inflight=None, clock=time.time, requests=None):
        self.threshold = threshold_ms / 1000
        self.clock = clock
        self.inflight = inflight if inflight is not None else {}
        self.requests = requests if requests is not None else {}
        self.steps = 0
        self.busy = 0.0
        self.stalls = 0
        self.stall_total = 0.0
        self.longest = None
        self.recent = deque(maxlen=RECENT_STALLS)
        self.by_step = {}
        self.loop = None
        self.available, self.reason = None, 'not installed'

    def install(self, loop):
        """Time this loop's steps; idempotent. Never raises: an unknown asyncio shape leaves the host as it was."""
        global _ORIGINAL_RUN
        try:
            handle_class = asyncio.events.Handle
            current = handle_class.__dict__.get('_run')
            if current is None:
                raise AttributeError('asyncio.events.Handle._run is missing')
            if _ORIGINAL_RUN is None and current is not _timed_run:
                _ORIGINAL_RUN = current
                handle_class._run = _timed_run
            if _ORIGINAL_RUN is None:
                raise RuntimeError('step timing wrapper present without its original')
        except Exception as error:
            self.available, self.reason = False, f'{type(error).__name__}: {error}'
            return False
        self.loop = loop
        _RECORDERS[loop] = self
        self.available, self.reason = True, None
        return True

    def uninstall(self):
        if self.loop is not None:
            _RECORDERS.pop(self.loop, None)
        self.loop = None

    def stall(self, handle, elapsed):
        callback = getattr(handle, '_callback', None)
        owner = getattr(callback, '__self__', None)
        verb = where = request = None
        if isinstance(owner, asyncio.Task):
            coro = owner.get_coro()
            what = getattr(coro, '__qualname__', None) or type(coro).__name__
            verb, request = self.inflight.get(owner), self.requests.get(owner)
            frame = getattr(coro, 'cr_frame', None)
            if frame is not None:
                where = f'{os.path.basename(frame.f_code.co_filename)}:{frame.f_lineno}'
        else:
            what = (getattr(callback, '__qualname__', None) or getattr(callback, '__name__', None)
                    or type(callback).__name__)
        name = f'{what} [{verb}]' if verb else what
        self.stalls += 1
        self.stall_total += elapsed
        entry = {'at': round(self.clock(), 3), 'ms': round(elapsed * 1000, 3), 'step': what,
                 **({'verb': verb} if verb else {}), **({'suspended_at': where} if where else {}),
                 'operation': getattr(request, 'operation', None), 'caller': getattr(request, 'caller', None),
                 'peer_pid': getattr(request, 'peer_pid', None)}  # P1 §5.2: None for a step no request owns
        self.recent.append(entry)
        if self.longest is None or elapsed * 1000 > self.longest['ms']:
            self.longest = entry
        key = name if name in self.by_step or len(self.by_step) < STEP_KINDS else '(other)'
        aggregate = self.by_step.setdefault(key, [0, 0.0, 0.0])
        aggregate[0] += 1
        aggregate[1] += elapsed
        aggregate[2] = max(aggregate[2], elapsed)

    def view(self, uptime, recent=20):
        steps = sorted(({'step': key, 'count': count, 'total_ms': round(total * 1000, 3),
                         'max_ms': round(longest * 1000, 3)}
                        for key, (count, total, longest) in self.by_step.items()),
                       key=lambda row: (-row['total_ms'], row['step']))
        return {'available': self.available, 'reason': self.reason, 'threshold_ms': round(self.threshold * 1000, 3),
                'steps': self.steps, 'busy_s': round(self.busy, 3),
                'busy_fraction': round(self.busy / uptime, 4) if uptime > 0 else None,
                'stalls': self.stalls, 'stall_s': round(self.stall_total, 3), 'longest': self.longest,
                'by_step': steps, 'recent': list(self.recent)[-recent:] if recent else []}


# @beacon[
#   id=opc@metrics.Metrics,
#   slice_labels=opc-basic,opc-host-core,
#   kind=ast,
#   comment=Publishes core request duration and reply counters separately from callback wall-time occupancy and slow steps; Reader handoffs bypass the core verb timer, and accumulated request time is not core CPU time.,
# ]
class Metrics:
    """K0's metrics seam: begin/end/release around dispatch, one health part, one serve part."""

    def __init__(self, threshold_ms=STALL_MS, clock=time.time, operations=None):
        self.clock = clock
        self.started_at = clock()
        self.started = _perf()
        self.verbs = VerbCounters(operations)
        self.steps = StepRecorder(threshold_ms, self.verbs.inflight, clock, self.verbs.requests)

    def begin(self, packet, peer_pid=None):
        return self.verbs.begin(packet, peer_pid)

    def end(self, token, reply_bytes, ok):
        self.verbs.end(token, reply_bytes, ok)

    def release(self):
        """A connection ending: forget the request its task was answering."""
        task = asyncio.current_task()
        if task is not None:
            self.verbs.inflight.pop(task, None)
            self.verbs.requests.pop(task, None)

    def health(self, recent=20):
        """``health``'s ``verbs`` and ``slow_steps`` (contract rev 1 §6), and the core's ``verbs_by_operation`` and
        ``verbs_by_caller`` (P1 [ap:NQ6Z23] §5.2)."""
        uptime = _perf() - self.started
        return {'verbs': {'version': 1, 'since': round(self.started_at, 3), 'uptime_s': round(uptime, 3),
                          'buckets_ms': list(BUCKETS_MS), 'rows': self.verbs.view()},
                'verbs_by_operation': self.verbs.view_map(self.verbs.by_operation),
                'verbs_by_caller': self.verbs.view_map(self.verbs.by_caller),
                'slow_steps': self.steps.view(uptime, recent)}


class StepPart:
    """The serve part: time the serving loop's steps from the top of ``Host.serve`` to its end."""

    def __init__(self, steps):
        self.steps = steps

    async def start(self):
        self.steps.install(asyncio.get_running_loop())

    async def stop(self):
        self.steps.uninstall()


def attach(host):
    runtime = getattr(host, 'antigravity', None)
    metrics = Metrics(operations=(lambda: runtime.health()['antigravity_operations']) if runtime is not None else None)
    host.health_parts.append(metrics.health)
    host.serve_parts.append(StepPart(metrics.steps))
    return metrics


def render(health, *, limit=40):
    """The verbs table and the slow steps from one ``health`` answer, as plain text (the rig's report, an operator),
    and below them line B's Reader, when the host has one: what it was handed and what it refused."""
    lines = []
    load = (health or {}).get('load') or {}
    startup = load.get('startup') or {}
    lines.append(f"Claude host pid {health.get('host_pid')} · socket {health.get('socket_path')} · "
                 f"loop lag max 60 s {load.get('loop_lag_ms_max_60s')} ms · reconstructed "
                 f"{startup.get('reconstructed')} · finished skipped {startup.get('finished_skipped')}")
    verbs, steps = health.get('verbs'), health.get('slow_steps')
    if not verbs or not steps:
        lines.append('This host keeps no verb counters (it predates them): restart it on a newer commit to see them.')
        return '\n'.join(lines)
    busy = steps.get('busy_fraction')
    lines.append(f"since {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(verbs['since']))} "
                 f"({verbs['uptime_s'] / 60:.1f} min) · thread busy "
                 f"{'unknown' if busy is None else f'{busy:.1%}'} · steps over {steps['threshold_ms']:g} ms: "
                 f"{steps['stalls']} ({steps['stall_s']:.1f} s)")
    header = f"{'verb':<26} {'count':>8} {'errors':>6} {'total s':>9} {'mean ms':>9} {'p99 ms':>8} {'max ms':>9} " \
             f"{'max reply':>11} {'replies MB':>10}"
    lines += ['', header, '-' * len(header)]
    for row in verbs['rows'][:limit]:
        mean = '' if row['mean_ms'] is None else f"{row['mean_ms']:.1f}"
        lines.append(f"{row['verb'][:26]:<26} {row['count']:>8} {row['errors']:>6} {row['total_ms'] / 1000:>9.2f} "
                     f"{mean:>9} {str(row['p99_ms'] or ''):>8} {row['max_ms']:>9.1f} {row['reply_max_bytes']:>11,} "
                     f"{row['reply_total_bytes'] / 1e6:>10.2f}")
    if len(verbs['rows']) > limit:
        lines.append(f"… {len(verbs['rows']) - limit} more verbs")
    if health.get('reader'):
        lines.append('(requests handed off to the Reader are not in this table: see Reader below)')
    if steps.get('available') is False:
        lines.append(f"\nstep recorder unavailable: {steps.get('reason')}")
    if steps['by_step']:
        lines += ['', f"steps over {steps['threshold_ms']:g} ms, by step:"]
        for row in steps['by_step'][:15]:
            lines.append(f"  {row['count']:>6} × · {row['total_ms'] / 1000:>8.2f} s · max {row['max_ms']:>8.1f} ms · "
                         f"{row['step']}")
    if steps['recent']:
        lines += ['', 'newest:']
        for entry in steps['recent'][-10:]:
            lines.append(f"  {time.strftime('%H:%M:%S', time.localtime(entry['at']))} {entry['ms']:>8.1f} ms "
                         f"{entry['step']}{' [' + entry['verb'] + ']' if entry.get('verb') else ''}"
                         f"{' @ ' + entry['suspended_at'] if entry.get('suspended_at') else ''}")
    if health.get('reader'):
        lines += ['', render_reader(health['reader'])]
    return '\n'.join(lines)


def render_reader(reader):
    """Line B's Reader from ``health.reader`` (its own health part, [ap:BQKQDF] item 37): the requests its front door
    hands off never reach the verbs table, so its hand-offs, refusals and drops are counted here. The core's counts
    (hand-offs, refusals) carry across a Reader's restart; the Reader's own (answered, busy, cut, dropped) are this
    Reader's since it started."""
    if reader.get('state') == 'failed':
        return (f"Reader: failed this run ({reader.get('error')}); every verb is answered by the core · stored switch "
                f"{reader.get('mode')}")
    refused, dropped = reader.get('refused') or {}, reader.get('dropped') or {}

    def n(table, key):
        return f"{table.get(key) or 0:,}"
    lines = [f"Reader: {reader.get('state')} · switch {reader.get('mode')} · pid {reader.get('pid')} (fork parent "
             f"{reader.get('fork_parent_pid')}, {reader.get('fork_parent')}) · restarts {reader.get('restarts') or 0}"
             f"{' · spawn failures ' + n(reader, 'spawn_failed') if reader.get('spawn_failed') else ''}",
             f"  handed off {n(reader, 'handed_off')} · refused at the core: not running {n(refused, 'not_running')} · "
             f"not answering {n(refused, 'not_answering')} · a second request on a connection {n(refused, 'one_request')}",
             f"  this Reader: answered {n(reader, 'answered')} · busy {n(reader, 'busy')} · cut {n(reader, 'cut')} · "
             f"dropped slow {n(dropped, 'slow')} / gone {n(dropped, 'gone')} / idle {n(dropped, 'idle')} · later "
             f"refused {n(reader, 'later_refused')}",
             f"  now: queued {n(reader, 'queued')} · running {n(reader, 'running')} · sending {n(reader, 'sending')} · "
             f"held {n(reader, 'held')} (peak {n(reader, 'held_peak')}) · in flight {n(reader, 'in_flight')}"]
    for name, child in sorted((reader.get('children') or {}).items()):
        lines.append(f"  child {name}: {child.get('state')} · pid {child.get('pid')} · restarts "
                     f"{child.get('restarts') or 0}")
    return '\n'.join(lines)
