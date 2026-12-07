"""The rig's 200 callers: the mix of reads after lines C and D, replayed against the scratch host (contract rev 1 §11).

Each row of ``MIX`` is one kind of caller: how many run at once on the rig, how often each asks, and what it asks:
the calls its code makes on ``host-architecture`` once lines C1-C4 moved the scripts onto the six questions (§4) and
line D gave the Manager App's Programs list its held rows. The kinds and the counts are the problem statement's caller
table ([ap:ZEQ6GN] §2) scaled to the 200 concurrent callers §7 targets, as before line C; only what each asks
changed. Each row's source:

- ``app_*``: the Manager App (``transcription-pane/claude_live.py``). ``app_live`` (each visible tab's live poll,
  ``_host_list(live=True)``: v1 ``list live`` as summaries, every page), ``app_managers``
  (``_host_list(role='Manager')``), ``app_conversation`` (``rows_changed``) and ``app_state`` (``state``) keep their
  v1 calls; each read is the request's own, since line D retired the shared walk (``_InventoryFlight``).
  ``app_programs`` is the Programs list (``_host_list``, week view) on line D's held rows (``HeldRows``, DECISION
  [ap:VHLWIW]): ``health``, then, under the mirror's lock, the live set fresh (v1 ``list live`` as summaries, every
  page) and ``changes`` from the held version to its end (summaries); the 7-day window and its program cores answer
  from the held rows, each read whole through v1 only the first time it is asked. ``HeldMirror`` makes those calls:
  one mirror for every Programs caller, since the App's one process serves every tab, filled once before the load
  (``Callers.warm``), as line D's four-tab proof warms it. A request whose ``health`` fails takes today's walk, as
  ``_host_list`` does: the window whole and no program reads.
- ``wait_loop``: ``oc_claude.wait`` (``oc_seat wait``). A wait opens one connection (``oc_backend.connect``: one
  ``health``); each lap asks ``state``, then ``recoveries`` only for a pending recovery and ``receipt`` only once the
  session is not busy (``_recovery``, ``_receipt``: unchanged, line C1 left the one ``ask_session(include)`` read
  undone, [ap:P8HB3H]); the wait ends (``QUOTA_EVERY`` laps here) with ``_quota``: ``oc_backend.quota_rows``, the
  ``quota`` question (C1 [ap:P8HB3H]).
- ``seat_start``: ``oc_seat.start_quick_claude`` (C1 [ap:P8HB3H] [ap:USP9M4]). ``SocketRunNumber`` →
  ``oc_claude.sessions_on_socket``: ``inventory by socket`` as cards, every page; ``guard_socket`` →
  ``oc_claude.busy_on_socket``: ``seat_facts`` on the socket. Neither refuses a start (the number is decoration, an
  unreadable guard is UNKNOWN). Then ``oc_claude.start`` → ``oc_backend.quota_guard``: the ``quota`` question
  (``quota_rows``) and the cap's population (``busy_sessions``: v1 ``list live`` as summaries, every page; the
  ``live`` question drops kept tombstones, [ap:BQKQDF] item 40, so no converted caller asks it). Each of the three
  opens its own connection: three ``health``.
- ``view_tool``, one script run a turn, each with its own connection (one ``health``):
  - ``oc.sh view``: the NOW view (``oc_view_now.window_inventory`` → ``oc_claude_view.inventory``: v1 ``list
    window_days`` over its 48 hours and a minute as summaries, every page, and ``inventory by fault`` as summaries,
    C2 [ap:N2LA8W] [ap:CES698]), and on every other view turn ``oc.sh view --running``
    (``oc_running.collect_running``, a whole read kept on purpose by C4 [ap:UBT590]: v1 ``list all`` as summaries,
    every page; the allocator loop and workers' ``view --running --records`` read it too). Before line C both read
    every record, so the old row did not tell them apart; the even split is the rig's choice.
  - ``oc.sh managers``: ``oc_managers.read_conversations``, ``inventory by role`` Manager as summaries (C2).
  - ``oc.sh usage``: ``oc_usage._claude_host_rows`` → ``quota_rows(host)`` for every login: the ``quota`` question
    once per enrolled annual login, three as on the live machine (C1 [ap:P8HB3H]; C3 [ap:RTGGW2]).
  - the App's ``program_activity`` over 7 days (``claude_live.py``): unchanged, and no connection of its own.
- ``timer_bell``: one session's ``state`` by exact id (timers, the inbox bell, doorbells' waits). Line C converted no
  exact ``state`` read; the Catalog answers it (``state_v1``).
- ``agent_context``: ``get_context_usage`` (the path an agent's ``context_status`` takes to its live process,
  without the launch binding a stand-in does not hold): a core verb.

Not in the mix, as before line C: History's capture and sweep (``changes`` from its remembered version, C3), seal,
freeze, the doorbells' listing, the restart inspection (``restart.every_record``: ``inventory by all`` for
maintenance, once per restart, C4), ``oc.sh search`` by substring (a whole read on purpose, C4) and View's writer
lookup (``view_writer.WriterSources``, line D: one session by its exact id and the Managers by role, per View write):
per run, by hand or on slow timers. Nor are the Programs list's pins and the parents it follows by exact id (the
rig's stand-ins have none). The rig keeps no annual enrolment: each ``quota_rows`` ask is a plain ``quota`` question
(an annual lane adds a few index rows; the stored lane every answer carries is the same).

Every caller is closed-loop (one unit of work at a time, then its cadence with ±20% jitter, starts spread over its
first cadence), so what it offers is bounded by what the host answers. A **walk** (every page of one selection, as
``list_all`` or ``oc_backend.question_pages`` reads it) gives each page the App's 12 s and the whole walk
``WALK_DEADLINE``; past it the walk is abandoned and recorded so, never retried at once. Each call is one attempt, as
the converted observers make it (a ``ReaderUnavailable`` is UNKNOWN to them, items 92-93); a failed call ends its
unit, except where its source goes on (a seat start's run number and socket guard). When a line converts another
caller, its row here changes to its question.

**Where each caller runs** (line F leg 9): as the real ones do, so no caller's receive waits on another caller's
interpreter lock (``CallerProcesses``, the rig's default shape). The Manager App is one process serving every tab, so
its kinds (``APP_KINDS``) are threads of one process sharing its held rows (``app_main``). Each script caller is a
single-threaded process of its own, living as its script does (``SCRIPT_LIFE``): a seat start and a view or tool run
are one process per run (``oc_seat.sh quick``, ``oc.sh view|managers|usage``: a fresh process opens its connections,
asks and exits); a wait loop is one process per wait (``oc_seat.sh wait`` connects once, polls its laps and ends with
the quota question; the next wait is a new process); an agent's context reading and the timers', the inbox bell's and
the doorbells' reads come from long-lived processes (the context server lives as long as its agent's session; a
watcher polls from one process), one per caller for the whole load. The mix, its counts and its cadences are the same
in either shape; ``Callers`` alone (every caller a thread of the rig's own process) stays selectable for a before and
after.
"""
import json
import os
import random
import select
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from claude_headless.catalog import rules
from claude_headless.client import Client, HostError


def pct(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(fraction * len(ordered)))], 3)


def spread(values):
    """n, p50, p99, max and mean of a list of milliseconds (the rig's one percentile rule)."""
    return {'n': len(values), 'p50': pct(values, .5), 'p99': pct(values, .99), 'max': round(max(values), 3)
            if values else None, 'mean': round(statistics.fmean(values), 3) if values else None}

PAGE_DEADLINE = 12.0          # the App's budget per host call
WALK_DEADLINE = 60.0          # the rig's budget for one whole walk (today's scripts wait without one)
QUOTA_EVERY = 24              # a wait loop's quota read: once per 24 polls (a two-minute wait)
NOW_DAYS = 2 + 60 / 86400     # oc_view_now.WINDOW (48h) and the minute window_inventory adds to it
ANNUAL_LOGINS = 3             # quota_rows(host) for every login asks once per enrolled annual login (live: 3)
PROGRAMS_DAYS = 7             # the App's week view (settings.view_window_days)
HELD_PROBE_SINCE = 1 << 62    # claude_live.HELD_PROBE_SINCE: a fresh mirror's first changes, asked beyond the head
HELD_IDLE_SECONDS = 600.0     # claude_live: a window or program core no Programs request asked for this long is let go
HELD_SWEEP_SECONDS = 60.0     # looked at once a minute

MIX = (
    # kind, callers, every (s), what it replays (each row's source: the module docstring)
    ('app_live', 8, 3.0, 'the App, each visible tab: the live set as summaries, every page'),
    ('app_programs', 8, 10.0, "the App's Programs list on held rows: health; the live set as summaries and changes "
                              'since the held version; the 7-day window and its programs read whole only once'),
    ('app_managers', 4, 30.0, 'the App: the Manager list (role Manager, summaries)'),
    ('app_conversation', 8, 0.6, "the App: the open conversation's new rows (rows_changed)"),
    ('app_state', 4, 2.0, "the App: the open session's state"),
    ('wait_loop', 75, 5.0, 'oc_seat wait: health as it connects; a lap is state, recoveries for a pending recovery and '
                           'the last receipt once not busy; a wait ends with the quota question'),
    ('seat_start', 10, 120.0, "a seat start: its socket's inventory as cards (the run number), seat_facts on the "
                              'socket, the quota question and the live set as summaries (the cap); three health'),
    ('view_tool', 8, 60.0, 'views and tools in turn, health each: oc.sh view (the 48-hour window and inventory by '
                           'fault; every other time --running, every record), managers (inventory by role), usage '
                           '(the quota question per annual login), the App\'s program activity (7 days)'),
    ('timer_bell', 25, 5.0, "timers, the inbox bell and doorbells: one session's state"),
    ('agent_context', 50, 10.0, "an agent's own context reading from its live process"),
)
APP_KINDS = ('app_live', 'app_programs', 'app_managers', 'app_conversation', 'app_state')  # threads of the App's process
# Each script caller's own process lives (the module docstring): 'run' one unit of work, 'wait' one wait of
# QUOTA_EVERY laps, 'storm' the whole load.
SCRIPT_LIFE = {'wait_loop': 'wait', 'seat_start': 'run', 'view_tool': 'run', 'timer_bell': 'storm',
               'agent_context': 'storm'}


class WalkFailed(Exception):
    """A walk that must complete did not (the App's ``list_all`` raises: its request answers 502, nothing applied)."""


# @beacon[
#   id=opc@rig.HeldMirror,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The Manager App's one HeldRows replayed on the rig (line D, DECISION [ap:VHLWIW]): per Programs request under one lock the live set fresh as v1 summaries, any held row the core still holds live by exact id, then changes from the held version to its end; the 7-day window and each program core read whole through v1 only the first time; a fresh or reset mirror probes changes beyond the head for the store token and version; a request without health gets none. Makes the App's host calls with the state that decides them, shared by every Programs caller (one App process, every tab).,
# ]
class HeldMirror:
    """The Manager App's one ``HeldRows`` (``transcription-pane/claude_live.py``; DECISION [ap:VHLWIW]), shared by every
    Programs caller as the App's one process serves every tab: the host calls it makes, in its order, with the state
    that decides them (the store token and host process it follows, the version it is complete through, the rows it
    holds, the windows and program cores it has read whole) and nothing more. Every method runs under ``lock``, as the
    App's ``begin``, ``window`` and ``programs`` do: one follow at a time, held across its own host reads. A failed read
    raises with what was applied before it kept (complete through its version), as the App's 502 does."""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.identity = None   # (store token, host process) the held rows belong to
        self.version = None    # the card version they are complete through: the next changes' since
        self.rows = {}         # execution id -> the host's summary row, as last answered
        self.windows = {}      # window days read whole -> when a request last asked
        self.programs = {}     # program cores read whole -> when a request last asked
        self.swept = None

    def begin(self, callers, client, kind, health):
        """``HeldRows.begin``: the live set fresh (and any held row the core still holds live, by exact id), then
        ``changes`` to its end. False when the host follows no ``changes`` (no ``questions`` in ``health``, no
        ``health`` at all, or no store token): the request takes today's walk."""
        if not isinstance(health, dict) or health.get('questions') != 1:
            return False
        process = json.dumps(health.get('process_witness') or health.get('host_pid'), sort_keys=True, default=repr)
        with self.lock:
            live = callers.walk(client, kind, 'live', strict=True, summary=True, live=True)
            fresh = {row.get('execution_id') for row in live if isinstance(row, dict)}
            measured = sorted(execution for execution, row in self.rows.items()
                              if execution not in fresh and 'collection_check_in_progress' in row)
            if measured:
                live = [*live, *callers.walk(client, kind, 'measured', strict=True, summary=True,
                                             execution_ids=measured)]
            touched = self.follow(callers, client, kind, process)
            if touched is None:
                self.reset()
                return False
            for row in live:
                if isinstance(row, dict) and row.get('execution_id') not in touched:
                    self.hold(row)
            self.sweep(time.time())
        return True

    def follow(self, callers, client, kind, process):
        """``HeldRows._follow``: ``changes(since=V, fields='summary')`` page by page to its end (a walk of its own,
        ``follow``, bounded as every walk is), each row replacing the held one; the ids it named, or None with no store
        token. Another store, a version below the since or a new host process resets and probes beyond the head."""
        if self.identity is not None and self.identity[1] == process:
            touched, since = set(), self.version
            began, deadline, rows, pages = time.monotonic(), time.monotonic() + WALK_DEADLINE, 0, 0
            while True:
                if time.monotonic() >= deadline or callers.stop_event.is_set():
                    callers.note(kind, 'walk:follow', began, False, rows=rows, pages=pages, complete=False,
                                 error='abandoned' if time.monotonic() >= deadline else 'stopped')
                    raise WalkFailed('follow')
                try:
                    answer = callers.call(client, kind, 'changes', label='follow',
                                          deadline=min(deadline, time.monotonic() + PAGE_DEADLINE), since=since,
                                          fields='summary')
                except (OSError, HostError, TimeoutError, ValueError) as error:
                    callers.note(kind, 'walk:follow', began, False, rows=rows, pages=pages, complete=False,
                                 error=type(error).__name__)
                    raise
                pages += 1
                version = answer.get('version') if isinstance(answer, dict) else None
                if (not isinstance(answer, dict) or answer.get('store') != self.identity[0]
                        or type(version) is not int or version < since):
                    break
                for row in answer.get('rows') or ():
                    if self.hold(row):
                        touched.add(row['execution_id'])
                rows += len(answer.get('rows') or ())
                self.version = since = version
                if not answer.get('has_more'):
                    callers.note(kind, 'walk:follow', began, True, rows=rows, pages=pages, complete=True)
                    return touched
        self.reset()
        answer = callers.call(client, kind, 'changes', label='probe', since=HELD_PROBE_SINCE, fields='card', limit=1)
        store = answer.get('store') if isinstance(answer, dict) else None
        version = answer.get('version') if isinstance(answer, dict) else None
        if store is None or type(version) is not int:
            return None
        self.identity, self.version = (store, process), version
        return set()

    def hold(self, row):
        execution = row.get('execution_id') if isinstance(row, dict) else None
        if not isinstance(execution, str):
            return False
        self.rows[execution] = row
        return True

    def sweep(self, now):
        """``HeldRows._sweep``: once a minute, let go of the windows and cores no request asked for in
        HELD_IDLE_SECONDS, then of every row no held window or core still selects."""
        if self.swept is not None and now - self.swept < HELD_SWEEP_SECONDS:
            return
        self.swept = now
        idle = now - HELD_IDLE_SECONDS
        self.windows = {days: asked for days, asked in self.windows.items() if asked >= idle}
        self.programs = {core: asked for core, asked in self.programs.items() if asked >= idle}
        widest = max(self.windows, default=None)
        cutoff = None if widest is None else now - widest * 86400
        for execution, row in list(self.rows.items()):
            if not (rules.program_of(row) in self.programs or (cutoff is not None and rules.in_window(row, cutoff))):
                del self.rows[execution]

    def window(self, callers, client, kind, days):
        """``HeldRead.window``: the held rows a window of ``days`` selects (``rules.in_window``); a window wider than
        any held is read whole through v1 first, once."""
        with self.lock:
            if not any(have >= days for have in self.windows):
                for row in callers.walk(client, kind, f'window{days:g}', strict=True, summary=True, window_days=days):
                    self.hold(row)
            now = time.time()
            self.windows[days] = now
            cutoff = now - days * 86400
            return [self.rows[execution] for execution in sorted(self.rows)
                    if rules.in_window(self.rows[execution], cutoff)]

    def members(self, callers, client, kind, cores):
        """``HeldRead.programs``: cores not yet held are read whole through v1 first, once (the members themselves
        answer from the held rows)."""
        wanted = {core for core in cores if isinstance(core, str)}
        with self.lock:
            missing = sorted(wanted - self.programs.keys())
            if missing:
                for row in callers.walk(client, kind, 'programs', strict=True, summary=True, programs=missing):
                    self.hold(row)
            now = time.time()
            for core in wanted:
                self.programs[core] = now


# @beacon[
#   id=opc@rig.Callers,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The rig's callers replaying the mix of reads after lines C and D (MIX: the App's live set, Managers, open conversation and state in v1, its Programs list on held rows (HeldMirror: the live set and changes, the window and programs read whole once, warmed before the load); wait loops with their quota question; seat starts asking inventory by socket, seat_facts, quota and the live set; views and tools asking the NOW window, inventory by fault and by role, quota, or every record for view --running; timers; agents' context readings), closed-loop threads with walks of v1 pages or question pages bounded at 60 s, every host call (a walk's pages named by their walk) and walk recorded (in memory, or one JSON line each to a caller process's sink); a line that converts a caller changes its row. Every caller a thread of one process here: the old shape, kept for a before and after (CallerProcesses is the default).,
# ]
class Callers:
    """The mix's threads over one rig: ``warm()``, ``start()``, ``stop()``; ``calls`` holds one entry per host call
    (a walk's page also names its walk) and one per walk: ``{kind, verb, at, ms, ok, walk?, rows?, pages?,
    complete?, error?}``. In a caller process (``app_main``, ``caller_main``) each entry goes to ``sink`` instead, one
    JSON line as it ends, so a process cut off keeps what it measured."""
    shape = 'threads'

    def __init__(self, socket_path, sessions, *, streaming, managers, programs, sockets=(), scale=1.0, seed=7):
        self.socket_path = socket_path
        self.sessions = list(sessions)            # (execution_id, generation) of every live stand-in
        self.streaming = list(streaming) or self.sessions
        self.managers = list(managers)
        self.programs = list(programs)
        self.sockets = list(sockets) or ['[ap:RIGSKT]']   # a seat start's socket: a live stand-in's, at random
        self.scale = scale
        self.rng = random.Random(seed)
        self.stop_event = threading.Event()
        self.threads = []
        self.calls = []
        self.started_at = None
        self.held = HeldMirror()                  # the App's one mirror, every Programs caller's
        self.warmed = None
        self.sink, self.sink_lock = None, threading.Lock()  # a caller process's record file (else calls, in memory)

    def warm(self):
        """One Programs request before the load, its calls recorded under kind ``app_programs_warm``: the App's held
        rows filled (the 7-day window and its program cores read whole), as line D's four-tab proof warms them before
        the tabs open; what it took is ``warmed``."""
        began, client = time.monotonic(), Client(self.socket_path)
        try:
            self.app_programs(client, self.rng, None, None, {}, kind='app_programs_warm')
            error = None
        except Exception as caught:  # recorded: a load that starts unwarmed is reported so, never hidden
            error = f'{type(caught).__name__}: {str(caught)[:120]}'
        self.warmed = {'ms': round((time.monotonic() - began) * 1000, 3), 'error': error, 'rows': len(self.held.rows),
                       'windows': sorted(self.held.windows), 'programs': len(self.held.programs),
                       'version': self.held.version}
        return self.warmed

    def counts(self):
        return {kind: max(1, round(count * self.scale)) for kind, count, _, _ in MIX}

    def describe(self):
        return {'shape': self.shape, 'threads': sum(self.counts().values())}

    def start(self, kinds=None):
        """A thread for every caller of the mix, or only of ``kinds`` (the App's process starts its own)."""
        self.started_at = time.time()
        for kind, _, every, _ in MIX:
            if kinds is not None and kind not in kinds:
                continue
            for index in range(self.counts()[kind]):
                thread = threading.Thread(target=self.run, args=(kind, every, index), daemon=True,
                                          name=f'caller-{kind}-{index}')
                self.threads.append(thread)
                thread.start()

    def stop(self, join=PAGE_DEADLINE + 5):
        self.stop_event.set()
        deadline = time.monotonic() + join
        for thread in self.threads:
            thread.join(max(0, deadline - time.monotonic()))
        return sum(thread.is_alive() for thread in self.threads)

    # --- one caller ------------------------------------------------------------------------------------------
    def run(self, kind, every, index):
        rng = random.Random(f'{kind}:{index}')
        client = Client(self.socket_path)
        mine = self.sessions[(index * 7919) % len(self.sessions)] if self.sessions else None
        streamer = self.streaming[index % len(self.streaming)] if self.streaming else None
        state = {'polls': 0, 'since': 0, 'after': -1, 'turn': 0}
        if self.stop_event.wait(rng.uniform(0, every)):
            return
        while not self.stop_event.is_set():
            began = time.monotonic()
            try:
                getattr(self, kind)(client, rng, mine, streamer, state)
            except Exception as error:  # a caller never dies of one failure; it is recorded and it goes on
                self.note(kind, 'caller', began, False, error=f'{type(error).__name__}: {str(error)[:120]}')
            self.stop_event.wait(max(0.0, every * rng.uniform(.8, 1.2) - (time.monotonic() - began)))

    def note(self, kind, verb, began, ok, **extra):
        entry = {'kind': kind, 'verb': verb, 'at': time.time(), 'ms': round((time.monotonic() - began) * 1000, 3),
                 'ok': ok, **extra}
        if self.sink is None:
            self.calls.append(entry)
            return
        with self.sink_lock:  # the App's process: its threads share one file
            self.sink.write(json.dumps(entry) + '\n')

    def call(self, client, kind, method, *, label=None, deadline=None, **params):
        """One host call, recorded; ``label`` names the walk it is a page of (its cost in the report is a page of
        that walk), ``deadline`` a walk's own when it is nearer than the page's."""
        began = time.monotonic()
        mark = {'walk': label} if label else {}
        try:
            answer = client.request(method, deadline=deadline or time.monotonic() + PAGE_DEADLINE, **params)
        except (OSError, HostError, TimeoutError, ValueError) as error:
            self.note(kind, method, began, False, error=f'{type(error).__name__}: {str(error)[:120]}', **mark)
            raise
        self.note(kind, method, began, True, **mark, **({'rows': len(answer.get('rows') or [])}
                                                       if label and isinstance(answer, dict) else {}))
        return answer

    def walk(self, client, kind, label, method='list', *, strict=False, **params):
        """Every page of one selection, abandoned after WALK_DEADLINE: a v1 ``list`` selection as ``list_all`` reads
        it (``paged``, its ``records``), or a ``live``/``inventory`` question as ``oc_backend.question_pages`` reads
        it (its ``rows``, the cursor sent only to continue, as the client's helpers send it). Each page is recorded
        with its walk's ``label``. ``strict``: a walk that does not complete raises (the failed page's own error, or
        WalkFailed), as ``list_all`` does for the App; otherwise it answers the rows it read."""
        began = time.monotonic()
        deadline = began + WALK_DEADLINE
        cursor, rows, pages = None, [], 0
        key = 'records' if method == 'list' else 'rows'
        while True:
            if time.monotonic() >= deadline or self.stop_event.is_set():
                self.note(kind, 'walk:' + label, began, False, rows=len(rows), pages=pages, complete=False,
                          error='abandoned' if time.monotonic() >= deadline else 'stopped')
                if strict:
                    raise WalkFailed(label)
                return rows
            page_began = time.monotonic()
            paging = ({'paged': True, 'cursor': cursor} if method == 'list'
                      else {'cursor': cursor} if cursor is not None else {})
            try:
                page = client.request(method, deadline=min(deadline, time.monotonic() + PAGE_DEADLINE), **paging,
                                      **params)
            except (OSError, HostError, TimeoutError, ValueError) as error:
                self.note(kind, method, page_began, False, error=f'{type(error).__name__}: {str(error)[:120]}',
                          walk=label)
                self.note(kind, 'walk:' + label, began, False, rows=len(rows), pages=pages, complete=False,
                          error=type(error).__name__)
                if strict:
                    raise
                return rows
            pages += 1
            self.note(kind, method, page_began, True, rows=len(page.get(key) or []), walk=label)
            rows.extend(page.get(key) or [])
            if not page.get('has_more'):
                self.note(kind, 'walk:' + label, began, True, rows=len(rows), pages=pages, complete=True)
                return rows
            cursor = page['cursor']

    # --- the mix (one method per kind) ---------------------------------------------------------------------
    def app_live(self, client, rng, mine, streamer, state):
        self.walk(client, 'app_live', 'live', summary=True, live=True)

    def app_programs(self, client, rng, mine, streamer, state, kind='app_programs'):
        """The App's Programs list after line D (``ClaudeFacade._host_list``, week view): ``health``, then the held
        rows (``HeldMirror.begin``: the live set and ``changes`` to its end); the 7-day window and the program cores
        it shows answer from them, each core read whole only once. A ``health`` that fails, or a host that follows no
        ``changes``, takes today's walk: the window whole, then (with ``health``) those programs whole. The whole
        request is recorded as ``request:programs``."""
        began = time.monotonic()
        try:
            health = self.call(client, kind, 'health')
        except (OSError, HostError, TimeoutError, ValueError):
            health = None  # _host_list: the request goes on without the held rows, and asks no program members
        try:
            if self.held.begin(self, client, kind, health):
                rows = self.held.window(self, client, kind, PROGRAMS_DAYS)
                self.held.members(self, client, kind, self.cores(rows))
            else:
                rows = self.walk(client, kind, f'window{PROGRAMS_DAYS:g}', strict=True, summary=True,
                                 window_days=PROGRAMS_DAYS)
                cores = self.cores(rows) if health is not None else []
                if cores:
                    self.walk(client, kind, 'programs', strict=True, summary=True, programs=cores)
        except (OSError, HostError, TimeoutError, ValueError, WalkFailed) as error:
            self.note(kind, 'request:programs', began, False, error=f'{type(error).__name__}: {str(error)[:120]}')
            raise
        self.note(kind, 'request:programs', began, True)

    def cores(self, rows):
        """The program cores a Programs answer shows (``rules.program_of``), at most 30; the stand-ins' own when the
        window shows none."""
        return (sorted({core for core in map(rules.program_of, rows) if core}) or self.programs)[:30]

    def app_managers(self, client, rng, mine, streamer, state):
        self.walk(client, 'app_managers', 'managers', summary=True, role='Manager')

    def app_conversation(self, client, rng, mine, streamer, state):
        if streamer is None:
            return
        page = self.call(client, 'app_conversation', 'rows_changed', execution_id=streamer[0], scope='main',
                         since_changed=state['since'], after_seq=state['after'], limit=100)
        if page.get('rows'):
            state['since'], state['after'] = page['rows'][-1].get('changed', state['since']), page['rows'][-1].get(
                'seq', state['after'])

    def app_state(self, client, rng, mine, streamer, state):
        if streamer is not None:
            self.call(client, 'app_state', 'state', execution_id=streamer[0])

    def wait_loop(self, client, rng, mine, streamer, state):
        """``oc_claude.wait``: ``health`` as a wait connects; a lap's ``state``, ``recoveries`` for a pending recovery
        (``_recovery``), ``receipt`` once the session is not busy (``_receipt``); the wait's end ``_quota`` (the
        ``quota`` question through ``quota_rows``)."""
        if mine is None:
            return
        if state['polls'] % QUOTA_EVERY == 0:
            self.call(client, 'wait_loop', 'health')
        record = self.call(client, 'wait_loop', 'state', execution_id=mine[0])
        record = record if isinstance(record, dict) else {}
        if record.get('pending_recovery'):
            self.call(client, 'wait_loop', 'recoveries', execution_id=mine[0])
        mid = record.get('last_input_uuid')
        if mid and not rules.is_busy(record):
            self.call(client, 'wait_loop', 'receipt', execution_id=mine[0], message_uuid=mid)
        state['polls'] += 1
        if state['polls'] % QUOTA_EVERY == 0:
            self.call(client, 'wait_loop', 'quota')

    def seat_start(self, client, rng, mine, streamer, state):
        """``oc_seat.start_quick_claude``: the run number (``sessions_on_socket``: ``inventory by socket`` as cards,
        every page) and the socket guard (``busy_on_socket``: ``seat_facts``), each through its own connection and
        neither refusing; then ``oc_claude.start``'s connection and ``quota_guard``: the ``quota`` question and the
        cap's population (``busy_sessions``: v1 ``list live`` as summaries, every page)."""
        socket = self.sockets[rng.randrange(len(self.sockets))]
        for work in (lambda: self.walk(client, 'seat_start', 'socket_cards', 'inventory', by='socket', value=socket,
                                       fields='card'),
                     lambda: self.call(client, 'seat_start', 'seat_facts', socket=socket)):
            try:
                self.call(client, 'seat_start', 'health')
                work()
            except (OSError, HostError, TimeoutError, ValueError):
                pass  # recorded by call(); the start goes on (a cosmetic number; an unreadable guard is UNKNOWN)
        self.call(client, 'seat_start', 'health')
        self.call(client, 'seat_start', 'quota')
        self.walk(client, 'seat_start', 'live', summary=True, live=True)

    def view_tool(self, client, rng, mine, streamer, state):
        """One script run a turn (its connection's ``health`` first): ``oc.sh view``, the NOW view (v1's 48-hour
        window as summaries and ``inventory by fault``) or, every other view turn, ``--running``
        (``collect_running``: v1 ``list all`` as summaries); ``oc.sh managers`` (``inventory by role`` Manager);
        ``oc.sh usage`` (``quota`` once per annual login); then the App's ``program_activity`` (7 days)."""
        turn = state['turn'] % 4
        state['turn'] += 1
        if turn == 3:
            self.call(client, 'view_tool', 'program_activity', since=int((time.time() - 7 * 86400) * 1000))
            return
        self.call(client, 'view_tool', 'health')
        if turn == 0:
            state['views'] = state.get('views', 0) + 1
            if state['views'] % 2:
                self.walk(client, 'view_tool', 'now_window', summary=True, window_days=NOW_DAYS)
                self.walk(client, 'view_tool', 'faults', 'inventory', by='fault', fields='summary')
            else:
                self.walk(client, 'view_tool', 'running_all', summary=True, all=True)
        elif turn == 1:
            self.walk(client, 'view_tool', 'managers_role', 'inventory', by='role', value='Manager', fields='summary')
        else:
            for _ in range(ANNUAL_LOGINS):
                self.call(client, 'view_tool', 'quota')

    def timer_bell(self, client, rng, mine, streamer, state):
        target = self.sessions[rng.randrange(len(self.sessions))] if self.sessions else None
        if target:
            self.call(client, 'timer_bell', 'state', execution_id=target[0])

    def agent_context(self, client, rng, mine, streamer, state):
        if streamer is not None:
            self.call(client, 'agent_context', 'get_context_usage', execution_id=streamer[0], generation=streamer[1])


# --- every caller in a process, as the real ones are (line F leg 9) ---------------------------------------------------
_CHILD = ('import json, sys; sys.path[:0] = json.loads(sys.argv[1]); import callers; '
          'callers.{entry}(*json.loads(sys.argv[2]))')


class EndOfInput:
    """A single-threaded caller process's stop: its stdin at end-of-file (the parent closed it), heard by ``select``
    on its one thread. ``wait(timeout)`` is the cadence's sleep and ends early at end-of-file; it stands in for the
    ``threading.Event`` the callers' code waits on."""

    def __init__(self, fd=0):
        self.fd, self.ended = fd, False

    def is_set(self):
        return self.ended or self.wait(0)

    def set(self):
        self.ended = True

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while not self.ended:
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                break
            try:
                readable, _, _ = select.select([self.fd], [], [], left)
            except InterruptedError:
                continue
            if not readable:
                break
            if not os.read(self.fd, 4096):
                self.ended = True
        return self.ended


def _from_spec(spec_path, scale=1.0):
    with open(spec_path) as handle:
        spec = json.load(handle)
    return Callers(spec['socket'], spec['sessions'], streaming=spec['streaming'], managers=spec['managers'],
                   programs=spec['programs'], sockets=spec['sockets'], scale=scale)


def caller_main(spec_path, kind, index, life, state, generation, out_path):
    """One script caller in a process of its own (``SCRIPT_LIFE``), single-threaded: ``life`` 'run' does one unit of
    work and exits (its cadence is the parent's, ``CallerProcesses.slot``); 'wait' one wait (each lap followed by its
    cadence, until the lap that asks the quota question) and exits; 'storm' units at its cadence until its stdin
    closes. Every call is one JSON line in ``out_path`` as it ends; ``state`` (a view's turn) is printed at exit for
    the caller's next process."""
    callers = _from_spec(spec_path)
    callers.stop_event = EndOfInput()
    callers.sink = open(out_path, 'a', buffering=1)
    every = next(cadence for name, _, cadence, _ in MIX if name == kind)
    rng = random.Random(f'{kind}:{index}:{generation}')
    client = Client(callers.socket_path)
    mine = callers.sessions[(index * 7919) % len(callers.sessions)] if callers.sessions else None
    streamer = callers.streaming[index % len(callers.streaming)] if callers.streaming else None
    work = getattr(callers, kind)
    while not callers.stop_event.is_set():
        began = time.monotonic()
        try:
            work(client, rng, mine, streamer, state)
        except Exception as error:  # recorded, as a thread caller records it; a wait or a watcher goes on
            callers.note(kind, 'caller', began, False, error=f'{type(error).__name__}: {str(error)[:120]}')
        if life == 'run':
            break
        callers.stop_event.wait(max(0.0, every * rng.uniform(.8, 1.2) - (time.monotonic() - began)))
        if life == 'wait' and state.get('polls') and state['polls'] % QUOTA_EVERY == 0:
            break  # the wait ended with its quota question; the next wait is a new process
    callers.sink.close()
    print(json.dumps(state), flush=True)


def app_main(spec_path, out_path, scale):
    """The Manager App's callers in one process, as the App serves every tab from one: the threads of its kinds
    (``APP_KINDS``, ``MIX``'s counts at ``scale``) sharing one ``HeldMirror``. Fills the held rows first and prints
    what that took; starts its threads on the line ``start``; at end-of-file stops them (joined for a page's deadline)
    and prints how many were still in a call. Each call is one JSON line in ``out_path``."""
    callers = _from_spec(spec_path, scale)
    callers.sink = open(out_path, 'a', buffering=1)
    print(json.dumps({'warmed': callers.warm()}), flush=True)
    if sys.stdin.readline().strip() == 'start':
        callers.start(kinds=APP_KINDS)
        sys.stdin.read()  # until end-of-file: the load is over
    still = callers.stop()
    callers.sink.close()
    print(json.dumps({'still': still}), flush=True)


# @beacon[
#   id=opc@rig.CallerProcesses,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The rig's default callers' shape (line F leg 9): MIX unchanged, every caller in a process as the real ones are, so no caller's receive waits on another caller's interpreter lock. The Manager App's kinds are threads of one process sharing its held rows, warmed before the load (app_main); each script caller is a single-threaded process of its own living as its script does (SCRIPT_LIFE: a seat start and a view or tool run one process per run, a wait loop one per wait, a context reader and a timer or bell for the whole load), supervised by one thread a caller; each process writes its records to its own file, read into calls once all have stopped (stop closes their stdin, waits a page's deadline, ends a straggler by its exact pid); their resident memory sampled every 5 s (describe's memory). Same interface as Callers.,
# ]
class CallerProcesses:
    """``MIX`` with every caller in a process as the real ones are (the module docstring): the App's process
    (``app_main``) and one process at a time per script caller (``caller_main``, as its ``SCRIPT_LIFE`` says), each
    started from this run's copy of ``callers.py`` with ``paths`` first on its path. The interface of ``Callers``:
    ``warm()``, ``start()``, ``stop()`` (how many were still in a call), ``counts()``, ``warmed`` and ``calls``
    (every process's records in time order, read once they stopped); scratch under ``scratch``."""
    shape = 'processes'

    def __init__(self, socket_path, sessions, *, streaming, managers, programs, sockets=(), scale=1.0, scratch,
                 paths, python=None):
        self.scale, self.scratch, self.python = scale, Path(scratch), python or sys.executable
        self.paths = [str(path) for path in paths]
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.spec = self.scratch / 'spec.json'
        self.spec.write_text(json.dumps({'socket': str(socket_path), 'sessions': [list(s) for s in sessions],
                                         'streaming': [list(s) for s in streaming],
                                         'managers': [list(s) for s in managers], 'programs': list(programs),
                                         'sockets': list(sockets)}))
        self.stop_event, self.lock = threading.Event(), threading.Lock()
        self.app, self.warmed, self.calls, self.slots, self.running = None, None, [], [], {}
        self.started_at, self.spawned = None, 0
        self.memory = {'samples': 0, 'total_mb_max': 0.0, 'process_mb_max': 0.0, 'process_max_kind': None,
                       'processes_max': 0}

    def counts(self):
        return {kind: max(1, round(count * self.scale)) for kind, count, _, _ in MIX}

    def describe(self):
        counts = self.counts()
        return {'shape': self.shape, 'app_threads': sum(counts[kind] for kind in APP_KINDS),
                'script_callers': {kind: counts[kind] for kind in SCRIPT_LIFE}, 'life': dict(SCRIPT_LIFE),
                'processes_started': self.spawned, 'memory': dict(self.memory)}

    def sample_memory(self, every=5.0):
        """Every ``every`` seconds while the load runs: the resident memory of every caller process alive and the
        App's (``/proc/PID/status`` VmRSS), kept as the largest total, the largest one process and its kind."""
        while not self.stop_event.wait(every):
            with self.lock:
                procs = [(key.rsplit('-', 1)[0], proc.pid) for key, proc in self.running.items()]
            if self.app is not None:
                procs.append(('app', self.app.pid))
            sizes = []
            for kind, pid in procs:
                try:
                    status = Path(f'/proc/{pid}/status').read_text()
                    sizes.append((int(next(line.split()[1] for line in status.splitlines()
                                           if line.startswith('VmRSS'))) / 1024, kind))
                except (OSError, StopIteration, ValueError, IndexError):
                    continue
            memory = self.memory
            memory['samples'] += 1
            memory['total_mb_max'] = round(max(memory['total_mb_max'], sum(size for size, _ in sizes)), 1)
            memory['processes_max'] = max(memory['processes_max'], len(sizes))
            biggest = max(sizes, default=(0.0, None))
            if biggest[0] > memory['process_mb_max']:
                memory['process_mb_max'], memory['process_max_kind'] = round(biggest[0], 1), biggest[1]

    def spawn(self, entry, args, name):
        with open(self.scratch / f'{name}.err', 'ab') as err:
            proc = subprocess.Popen([self.python, '-I', '-c', _CHILD.format(entry=entry), json.dumps(self.paths),
                                     json.dumps(args)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                    text=True)
        with self.lock:
            self.spawned += 1
        return proc

    @staticmethod
    def end_input(proc):
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass

    @staticmethod
    def finish(proc, deadline):
        """Wait for one of this rig's own caller processes until ``deadline``; past it, end it by its exact pid."""
        try:
            proc.wait(max(0.0, deadline - time.monotonic()))
            return True
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
            return False

    def warm(self):
        """The App's process started and its held rows filled before the load (as line D's four-tab proof warms
        them); what it took is ``warmed``."""
        self.app = self.spawn('app_main', [str(self.spec), str(self.scratch / 'app.jsonl'), self.scale], 'app')
        line = self.app.stdout.readline()
        try:
            self.warmed = json.loads(line)['warmed']
        except (ValueError, KeyError, TypeError):
            self.warmed = {'error': f'the App process answered {line[:200]!r} (exit {self.app.poll()})'}
        return self.warmed

    def start(self):
        self.started_at = time.time()
        if self.app is None:
            self.warm()
        try:
            self.app.stdin.write('start\n')
            self.app.stdin.flush()
        except (OSError, ValueError):
            pass  # the App's process is gone: its records (and warmed) say so
        for kind, _, every, _ in MIX:
            if kind in APP_KINDS:
                continue
            for index in range(self.counts()[kind]):
                thread = threading.Thread(target=self.slot, args=(kind, every, index), daemon=True,
                                          name=f'callers-{kind}-{index}')
                self.slots.append(thread)
                thread.start()
        threading.Thread(target=self.sample_memory, daemon=True, name='callers-memory').start()

    def slot(self, kind, every, index):
        """One script caller's processes, one after another as its life says, until the load stops: starts spread
        over its first cadence, as a thread caller's; a 'run' caller's next run waits out its cadence from the start
        of its last; a process that failed is recorded and the next waits its cadence."""
        rng, life, key = random.Random(f'{kind}:{index}'), SCRIPT_LIFE[kind], f'{kind}-{index}'
        out = self.scratch / f'{key}.jsonl'
        state, generation = {'polls': 0, 'since': 0, 'after': -1, 'turn': 0}, 0
        if self.stop_event.wait(rng.uniform(0, every)):
            return
        while not self.stop_event.is_set():
            began = time.monotonic()
            if life == 'wait':
                state['polls'] = 0  # a new wait: health as it connects, its laps, the quota question at its end
            proc = self.spawn('caller_main', [str(self.spec), kind, index, life, state, generation, str(out)], key)
            with self.lock:
                self.running[key] = proc
                stopping = self.stop_event.is_set()
            if stopping:
                self.end_input(proc)
            proc.wait()
            with self.lock:
                self.running.pop(key, None)
            text = proc.stdout.read() or ''
            proc.stdout.close()
            generation += 1
            try:
                state.update(json.loads(text.strip().splitlines()[-1]))
            except (ValueError, IndexError, TypeError, AttributeError):
                pass
            failed = proc.returncode != 0 and not self.stop_event.is_set()
            if failed:
                with open(out, 'a') as handle:
                    handle.write(json.dumps({'kind': kind, 'verb': 'caller', 'at': time.time(), 'ok': False,
                                             'ms': round((time.monotonic() - began) * 1000, 3),
                                             'error': f'process exited {proc.returncode}'}) + '\n')
            if life == 'run' or failed:
                self.stop_event.wait(max(0.0, every * rng.uniform(.8, 1.2) - (time.monotonic() - began)))

    def stop(self, join=PAGE_DEADLINE + 5):
        """Every caller process told to stop (its stdin closed: it ends after the call in hand) and waited for up to
        ``join`` seconds, the App's up to its own threads' join; one still in a call then is ended by its exact pid
        and counted. Answers how many were still in a call; ``calls`` is then every process's records."""
        self.stop_event.set()
        deadline = time.monotonic() + join
        with self.lock:
            running = list(self.running.values())
        for proc in running + ([self.app] if self.app is not None else []):
            self.end_input(proc)
        still = sum(not self.finish(proc, deadline) for proc in running)
        if self.app is not None:
            if self.finish(self.app, deadline + 5):  # the App joins its own threads for a page's deadline first
                try:
                    still += int(json.loads((self.app.stdout.read() or '').strip().splitlines()[-1]).get('still') or 0)
                except (ValueError, IndexError, AttributeError, TypeError):
                    pass
            else:
                still += sum(self.counts()[kind] for kind in APP_KINDS)
        for thread in self.slots:
            thread.join(max(0.0, deadline - time.monotonic()) + 5)
        with self.lock:
            late = list(self.running.values())  # started as the load stopped: told to stop, ended if it would not
        for proc in late:
            self.end_input(proc)
            still += not self.finish(proc, time.monotonic() + 5)
        self.calls = self.read_calls()
        return still

    def read_calls(self):
        calls = []
        for path in sorted(self.scratch.glob('*.jsonl')):
            for line in path.read_text().splitlines():
                try:
                    calls.append(json.loads(line))
                except ValueError:
                    pass  # a line cut short by a process ended mid-write
        calls.sort(key=lambda entry: entry.get('at') or 0)
        return calls


def probe_until_eof(socket_path, idle, live_ids, out_path, every=1.0, live_every=3.0):
    """B10's own probe, run in a process of its own (no caller thread shares its interpreter lock) until its stdin
    closes: one Send a second to the idle sessions in turn (B2 at the caller), one ``session`` question a second for a
    live session (B3) and the live set as cards every ``live_every`` seconds (B4). Each call is one JSON line in
    ``out_path`` as it ends (``k`` kind, ``t`` wall time it began, ``ms``, ``ok``, ``e`` the error), so a run cut off
    keeps what it measured. Questions are observers: one attempt each, a ``ReaderUnavailable`` recorded as such."""
    import json
    import sys
    import uuid
    done, lock = threading.Event(), threading.Lock()
    threading.Thread(target=lambda: (sys.stdin.read(), done.set()), daemon=True).start()
    out = open(out_path, 'a', buffering=1)

    def note(kind, began_wall, began, ok, **extra):
        entry = {'k': kind, 't': round(began_wall, 3), 'ms': round((time.monotonic() - began) * 1000, 3), 'ok': ok,
                 **extra}
        with lock:
            out.write(json.dumps(entry) + '\n')

    def loop(kind, cadence, work):
        client, index = Client(socket_path), 0
        while not done.is_set():
            began_wall, began = time.time(), time.monotonic()
            try:
                note(kind, began_wall, began, True, **(work(client, index) or {}))
            except Exception as error:  # recorded, never fatal: the probe goes on
                note(kind, began_wall, began, False, e=f'{type(error).__name__}: {str(error)[:80]}')
            index += 1
            done.wait(max(0.0, cadence - (time.monotonic() - began)))

    def send(client, index):
        eid, generation = idle[index % len(idle)]
        client.request('send', execution_id=eid, generation=generation, mid=str(uuid.uuid4()), submitted='rig:ping',
                       original='rig:ping')

    def session(client, index):
        client.request('session', deadline=time.monotonic() + PAGE_DEADLINE, id=live_ids[(index * 7919) % len(live_ids)],
                       fields='card')

    def live(client, index):
        page = client.request('live', deadline=time.monotonic() + PAGE_DEADLINE, fields='card', limit=500)
        return {'rows': len(page.get('rows') or []), 'more': bool(page.get('has_more'))}
    threads = [threading.Thread(target=loop, args=spec, daemon=True)
               for spec in (('send', every, send), ('session', every, session), ('live', live_every, live))]
    for thread in threads:
        thread.start()
    done.wait()
    for thread in threads:
        thread.join(PAGE_DEADLINE + 5)
    out.close()
    return {'ended': time.time(), 'still_running': sum(thread.is_alive() for thread in threads)}


# line B leg 4's probe cycle ([ap:OWY4JF], its leg4/probe.py): B3's kinds most, a page of each B5 kind, B4's cards, a
# core verb
ACCEPT_KINDS = ('state', 'session', 'list', 'state', 'session', 'seat_facts', 'quota', 'inventory', 'state', 'session',
                'changes', 'get_context_usage', 'state', 'session', 'live')


def exchange(path, packet, timeout=PAGE_DEADLINE):
    """One request on a fresh connection, raw frames, each step stamped on the machine's monotonic clock: ``t0``
    before connect, ``tc`` connected, ``ts`` the packet sent, ``tf`` the reply's first byte, ``tl`` its last, ``tp``
    parsed, ``tx`` closed. Answers ``(reply, stamps, reply bytes)``."""
    stamps = {'t0': time.monotonic()}
    data = json.dumps({**packet, 'caller': 'callers'}).encode()  # P1 [ap:NQ6Z23] §5.1: this writer's stem
    conn = socket.socket(socket.AF_UNIX)
    conn.settimeout(timeout)
    try:
        conn.connect(path)
        stamps['tc'] = time.monotonic()
        conn.sendall(struct.pack('!Q', len(data)) + data)
        stamps['ts'] = time.monotonic()
        head = b''
        while len(head) < 8:
            chunk = conn.recv(8 - len(head))
            if not chunk:
                raise ConnectionError('reply lost')
            if not head:
                stamps['tf'] = time.monotonic()
            head += chunk
        length, body = struct.unpack('!Q', head)[0], bytearray()
        while len(body) < length:
            chunk = conn.recv(min(1 << 16, length - len(body)))
            if not chunk:
                raise ConnectionError('reply lost')
            body.extend(chunk)
        stamps['tl'] = time.monotonic()
        reply = json.loads(body)
        stamps['tp'] = time.monotonic()
    finally:
        conn.close()
        stamps['tx'] = time.monotonic()
    if not isinstance(reply, dict):
        raise ValueError('the reply is not an object')
    return reply, stamps, len(body)


def accept_probe_until_eof(socket_path, live_ids, idle, out_path, every=0.1):
    """§11's "at the host" needs the one stretch no host stamp sees: a caller's packet sent until the core's front
    door took it (``take()``: the core's accept and first packet on its loop). One thread, one request at a time, in a
    process of its own (line B leg 4's probe), until its stdin closes: every ``every`` seconds the next kind of
    ``ACCEPT_KINDS``, stamped by ``exchange``. A scratch host's trace (``CLAUDE_HOST_READER_TRACE``) names this
    process's pid as each request's peer, so the rig matches each request to its row there (``run.accept_matched``).
    The file's first line gives the pid; then one JSON line per request (``k`` kind, ``wall`` when it began, the
    stamps, ``ok``, ``bytes``, ``e`` the error)."""
    stop = EndOfInput()
    out = open(out_path, 'a', buffering=1)
    out.write(json.dumps({'probe_pid': os.getpid(), 'wall_minus_monotonic': time.time() - time.monotonic()}) + '\n')
    version, socket_value, index = None, '[ap:RIGSKT]', 0
    while not stop.is_set():
        due = time.monotonic() + every
        kind = ACCEPT_KINDS[index % len(ACCEPT_KINDS)]
        eid = live_ids[(index * 7919) % len(live_ids)] if live_ids else None
        params = {'state': {'execution_id': eid}, 'session': {'id': eid, 'fields': 'card'},
                  'list': {'live': True, 'summary': True, 'paged': True}, 'seat_facts': {'socket': socket_value},
                  'quota': {}, 'inventory': {'by': 'role', 'value': 'Manager', 'fields': 'summary'},
                  'changes': {'since': max(0, (version or 0) - 100), 'fields': 'summary'},
                  'live': {'fields': 'card', 'limit': 500}}.get(kind)
        if kind == 'get_context_usage':
            target = idle[index % len(idle)] if idle else [eid, 1]
            params = {'execution_id': target[0], 'generation': target[1]}
        entry = {'k': kind, 'wall': time.time()}
        try:
            reply, stamps, size = exchange(socket_path, {'method': kind, 'params': params})
            entry.update(stamps, ok=bool(reply.get('ok')), bytes=size)
            if not reply.get('ok'):
                entry['e'] = f"{reply.get('error')}: {str(reply.get('message'))[:80]}"
            result = reply.get('result') if isinstance(reply.get('result'), dict) else {}
            if kind == 'live' and reply.get('ok'):
                version = result.get('version', version)
                socket_value = next((row['socket'] for row in result.get('rows') or ()
                                     if isinstance(row, dict) and row.get('socket')), socket_value)
        except (OSError, ValueError) as error:
            entry.update(ok=False, e=f'{type(error).__name__}: {str(error)[:80]}')
        out.write(json.dumps(entry) + '\n')
        index += 1
        stop.wait(max(0.0, due - time.monotonic()))
    out.write(json.dumps({'ended_wall': time.time(), 'requests': index}) + '\n')
    out.close()


def summarize(calls, since=None, until=None):
    """Per kind and verb: count, failures, p50/p99/max ms; walks also pages, rows and how many completed."""
    groups = {}
    for entry in calls:
        if (since is not None and entry['at'] < since) or (until is not None and entry['at'] > until):
            continue
        groups.setdefault((entry['kind'], entry['verb']), []).append(entry)
    out = {}
    for (kind, verb), entries in sorted(groups.items()):
        ok = [e['ms'] for e in entries if e['ok']]
        row = {'count': len(entries), 'failed': sum(not e['ok'] for e in entries), **spread(ok)}
        if verb.startswith('walk:'):
            row['complete'] = sum(bool(e.get('complete')) for e in entries)
            row['pages_max'] = max((e.get('pages') or 0 for e in entries), default=0)
            row['rows_max'] = max((e.get('rows') or 0 for e in entries), default=0)
        errors = {}
        for e in entries:
            if e.get('error'):
                errors[e['error'][:60]] = errors.get(e['error'][:60], 0) + 1
        if errors:
            row['errors'] = dict(sorted(errors.items(), key=lambda item: -item[1])[:4])
        out[f'{kind} {verb}'] = row
    return out


def by_verb(calls, since=None, until=None):
    """Every kind together, per verb (walks per label): what a budget reads."""
    groups = {}
    for entry in calls:
        if (since is not None and entry['at'] < since) or (until is not None and entry['at'] > until):
            continue
        groups.setdefault(entry['verb'], []).append(entry)
    return {verb: {'count': len(entries), 'failed': sum(not e['ok'] for e in entries),
                   **spread([e['ms'] for e in entries if e['ok']])} for verb, entries in sorted(groups.items())}
