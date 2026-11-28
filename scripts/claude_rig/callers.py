"""The rig's 200 callers: the mix of reads after line C, replayed against the scratch host (contract rev 1 §11).

Each row of ``MIX`` is one kind of caller: how many run at once on the rig, how often each asks, and what it asks:
the calls its code makes on ``host-architecture`` once lines C1-C4 moved the scripts onto the six questions (§4). The
kinds and the counts are the problem statement's caller table ([ap:ZEQ6GN] §2) scaled to the 200 concurrent callers
§7 targets, as before line C; only what each asks changed. Each row's source:

- ``app_*``: the Manager App (``transcription-pane/claude_live.py``: ``_host_list``, ``health``, ``rows_changed``,
  ``state``). Line D's, not converted yet, so today's v1 calls.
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
maintenance, once per restart, C4) and ``oc.sh search`` by substring (a whole read on purpose, C4): per run, by hand
or on slow timers. The rig keeps no annual enrolment: each ``quota_rows`` ask is a plain ``quota`` question (an
annual lane adds a few index rows; the stored lane every answer carries is the same).

Every caller is closed-loop (one unit of work at a time, then its cadence with ±20% jitter, starts spread over its
first cadence), so what it offers is bounded by what the host answers. A **walk** (every page of one selection, as
``list_all`` or ``oc_backend.question_pages`` reads it) gives each page the App's 12 s and the whole walk
``WALK_DEADLINE``; past it the walk is abandoned and recorded so, never retried at once. Each call is one attempt, as
the converted observers make it (a ``ReaderUnavailable`` is UNKNOWN to them, items 92-93); a failed call ends its
unit, except where its source goes on (a seat start's run number and socket guard). When a line converts another
caller, its row here changes to its question.
"""
import random
import statistics
import threading
import time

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

MIX = (
    # kind, callers, every (s), what it replays (each row's source: the module docstring)
    ('app_live', 8, 3.0, 'the App, each visible tab: the live set as summaries, every page'),
    ('app_programs', 8, 10.0, 'the App: the Programs inventory (7-day window), health, then those programs by core'),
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


# @beacon[
#   id=opc@rig.Callers,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The rig's callers replaying the mix of reads after line C (MIX: the App's live set, Programs, Managers, open conversation and state, still v1; wait loops with their quota question; seat starts asking inventory by socket, seat_facts, quota and the live set; views and tools asking the NOW window, inventory by fault and by role, quota, or every record for view --running; timers; agents' context readings), closed-loop threads with walks of v1 pages or question pages bounded at 60 s, every host call and walk recorded; a line that converts a caller to a question changes its row.,
# ]
class Callers:
    """The mix's threads over one rig: ``start()``, ``stop()``; ``calls`` holds one entry per host call and one per
    walk: ``{kind, verb, at, ms, ok, rows?, pages?, complete?, error?}``."""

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

    def counts(self):
        return {kind: max(1, round(count * self.scale)) for kind, count, _, _ in MIX}

    def start(self):
        self.started_at = time.time()
        for kind, _, every, _ in MIX:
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
        self.calls.append({'kind': kind, 'verb': verb, 'at': time.time(), 'ms': round((time.monotonic() - began) * 1000, 3),
                           'ok': ok, **extra})

    def call(self, client, kind, method, **params):
        began = time.monotonic()
        try:
            answer = client.request(method, deadline=time.monotonic() + PAGE_DEADLINE, **params)
        except (OSError, HostError, TimeoutError, ValueError) as error:
            self.note(kind, method, began, False, error=f'{type(error).__name__}: {str(error)[:120]}')
            raise
        self.note(kind, method, began, True)
        return answer

    def walk(self, client, kind, label, method='list', **params):
        """Every page of one selection, abandoned after WALK_DEADLINE: a v1 ``list`` selection as ``list_all`` reads
        it (``paged``, its ``records``), or a ``live``/``inventory`` question as ``oc_backend.question_pages`` reads
        it (its ``rows``, the cursor sent only to continue, as the client's helpers send it)."""
        began = time.monotonic()
        deadline = began + WALK_DEADLINE
        cursor, rows, pages = None, [], 0
        key = 'records' if method == 'list' else 'rows'
        while True:
            if time.monotonic() >= deadline or self.stop_event.is_set():
                self.note(kind, 'walk:' + label, began, False, rows=len(rows), pages=pages, complete=False,
                          error='abandoned' if time.monotonic() >= deadline else 'stopped')
                return rows
            page_began = time.monotonic()
            paging = ({'paged': True, 'cursor': cursor} if method == 'list'
                      else {'cursor': cursor} if cursor is not None else {})
            try:
                page = client.request(method, deadline=min(deadline, time.monotonic() + PAGE_DEADLINE), **paging,
                                      **params)
            except (OSError, HostError, TimeoutError, ValueError) as error:
                self.note(kind, method, page_began, False, error=f'{type(error).__name__}: {str(error)[:120]}')
                self.note(kind, 'walk:' + label, began, False, rows=len(rows), pages=pages, complete=False,
                          error=type(error).__name__)
                return rows
            pages += 1
            self.note(kind, method, page_began, True, rows=len(page.get(key) or []))
            rows.extend(page.get(key) or [])
            if not page.get('has_more'):
                self.note(kind, 'walk:' + label, began, True, rows=len(rows), pages=pages, complete=True)
                return rows
            cursor = page['cursor']

    # --- the mix (one method per kind) ---------------------------------------------------------------------
    def app_live(self, client, rng, mine, streamer, state):
        self.walk(client, 'app_live', 'live', summary=True, live=True)

    def app_programs(self, client, rng, mine, streamer, state):
        rows = self.walk(client, 'app_programs', 'window7', summary=True, window_days=7)
        self.call(client, 'app_programs', 'health')
        cores = sorted({(row.get('program') or '')[4:10] for row in rows if (row.get('program') or '').startswith('[ap:')})
        cores = (cores or self.programs)[:30]
        if cores:
            self.walk(client, 'app_programs', 'programs', summary=True, programs=cores)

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
            self.walk(client, 'view_tool', 'managers', 'inventory', by='role', value='Manager', fields='summary')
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
