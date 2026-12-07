"""The pane's one background card projection and immutable, revisioned pages."""
import asyncio
from copy import deepcopy
from dataclasses import dataclass, replace
import logging
import os
import re
import threading
import time
from types import MappingProxyType
import uuid

import oc_seal_ledger
from program_cards import GROUPS, QUIET_GRACE, core_of, group

PAUSE_FIELDS = ('since', 'by', 'via', 'why', 'underlying')   # the cards answer's pauses block (U03 2UPBBM §6.8)


def seal_block(owner, *, default_queue=None, default_scan=None):
    """The ten-second answer's seal facts: every sealed program (the index), the reopened ones (Seal again),
    and the queue. Never a Workflowy read."""
    latest = oc_seal_ledger.latest()
    queue = getattr(owner, 'seal_queue', None) or default_queue
    sealed = {core: {key: entry.get(key) for key in ('sealed_at', 'seal', 'via')}
              | {'outcome': oc_seal_ledger.outcome(entry)}
              for core, entry in latest.items() if entry.get('state') != 'reopened'}
    scan = getattr(owner, 'seal_scan', None) or default_scan
    return {'sealed': sealed, 'reopened': sorted(core for core, entry in latest.items()
                                                  if entry.get('state') == 'reopened'),
            'queue': queue.status() if queue else None,
            'scan_as_of': scan.status()['as_of'] if scan else None}


def pauses(owner, cards, pins, evidence, core=None, *, default_reader=None, default_scan=None):
    """Program Core's pauses in force (U03 [ap:2UPBBM] §5.4: program_cards.pauses, one read of Meta's index, never
    a root note) for one program, or for every program the cards answer and the rows can show: the local cards'
    (their file names only, no card read), the starred programs, the session universe's and the status scan's (an
    unsealed program outside the live list). {} when no reader is wired or Program Core cannot answer: no pause is
    shown, never one guessed (§7)."""
    reader = getattr(owner, 'pause_reader', None) or default_reader
    if reader is None:
        return {}
    cores = {core} if core else set()
    if not core:
        try:
            with os.scandir(cards.folder) as names:
                cores.update(entry.name[:-5] for entry in names if re.fullmatch(r'[A-Z0-9]{6}\.json', entry.name))
        except (AttributeError, OSError):
            pass  # no local cards folder: the other sources still name every program the rows can show
        cores.update(key[len('program:'):] for key in pins.all() if key.startswith('program:'))
        cores.update(row['program'] for side in evidence.snapshot() for row in side
                     if isinstance(row.get('program'), str))
        scan = getattr(owner, 'seal_scan', None) or default_scan
        cores.update(row['core'] for row in (scan.status()['programs'] if scan else ())
                     if isinstance(row, dict) and isinstance(row.get('core'), str))
    try:
        return reader(sorted(cores)) or {}
    except Exception:  # noqa: BLE001 — Program Core unreadable: the cards answer still comes, without pauses
        return {}


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _plain(value):
    if isinstance(value, (dict, MappingProxyType)):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


@dataclass(frozen=True)
class Snapshot:
    """Private publication: every nested projection is frozen before the pointer swap."""
    as_of: float
    cores: tuple
    positions: object
    programs: object
    card_cores: frozenset
    reports: object
    pauses: object
    seals: object
    queue_entries: object
    witnesses: object


# @beacon[
#   id=opc-pane@pane_program_cards.snapshot,
#   slice_labels=opc-programs,opc-host-callers,
#   kind=ast,
#   comment=The builder's local-only evidence join indexes liveness once by core and reuses every unchanged core projection. Cards stars lifecycle pauses and quiet-grace crossings feed the existing group rule; report and seal indexes join the same immutable publication. Never called by an HTTP request.,
# ]
def snapshot(cards, pins, evidence, *, pauses=None, seals=None, previous=None):
    """Build one immutable projection on the builder thread; project changed cores only.

    The input witness contains exactly the facts the existing card rule reads. The quiet
    grace is also a fact: crossing it changes a group without a new file or evidence row.
    No published object is mutated, including when the next lap reuses its projections.
    """
    from engine.meta import rules
    stored = cards.all()
    stars = pins.all()
    ledger = evidence.ledger()
    live_by_core, clocks = {}, {}
    for side in evidence.snapshot():
        for row in side:
            identity = row.get('program')
            if not identity or type(row.get('live')) is not bool:
                continue
            live_by_core[identity] = live_by_core.get(identity, False) or row['live']
            if row.get('last_at'):
                clocks[identity] = max(clocks.get(identity, row['last_at']), row['last_at'])
    seals = deepcopy(seals or {'sealed': {}, 'reopened': [], 'queue': None, 'scan_as_of': None})
    seals['reopened'] = frozenset(seals.get('reopened', ()))
    # Queue.status's observation clock is not a change in the queue.
    queue = seals.get('queue')
    queue_entries = {}
    if queue is not None:
        queue.pop('as_of', None)
        for n, entry in enumerate(queue.pop('entries', ())):
            queue_entries.setdefault(entry['core'], []).append((n, entry))
    cores = set(stored) | set(live_by_core) | set(ledger) | set(seals.get('sealed', ()))
    cores.update(seals.get('reopened', ()))
    cores.update(queue_entries)
    cores.update(key[len('program:'):] for key in stars if key.startswith('program:'))
    pauses = pauses(cores) if callable(pauses) else pauses or {}
    cores.update(pauses)
    shown = {identity: {key: pause.get(key) for key in PAUSE_FIELDS}
             for identity, pause in pauses.items() if isinstance(pause, dict) and pause.get('in_force')}
    now = time.time()
    programs, witnesses = {}, {}
    for identity in cores:
        card = stored.get(identity)
        entry = stars.get('program:' + identity)
        live = live_by_core.get(identity)
        quiet_since = clocks.get(identity, 0) / 1000 if identity in clocks and live is False else None
        seal = ledger.get(identity)
        witness = _freeze((card, entry, live, quiet_since, seal, pauses.get(identity),
                           quiet_since is not None and now - quiet_since >= QUIET_GRACE))
        witnesses[identity] = witness
        if previous is not None and previous.witnesses.get(identity) == witness:
            programs[identity] = previous.programs[identity]
            continue
        card = card or {}
        life = rules.lifecycle(seal, request=card.get('seal_request'))
        outcome = life['sealed']
        mark = (entry or {}).get('mark')
        key, reason = group(card or None, live=live, quiet_since=quiet_since, sealed=life, mark=mark,
                            pause=pauses.get(identity))
        programs[identity] = _freeze({
            'core': identity, 'title': card.get('title') or identity,
            'kind': card.get('kind'), 'group': key, 'reason': reason, 'live': live,
            'sealed': outcome is not None, 'seal_outcome': outcome,
            'sealed_at': (seal or {}).get('sealed_at') if outcome else None,
            'mark': mark, 'starred': entry is not None,
            **{part: card.get(part) for part in ('purpose', 'progress', 'result', 'reports', 'owed', 'card')},
            'root': card.get('root') or f'[ap:{identity}]',
            'from_workflowy_at': card.get('workflowy_modified'),
        })
    grouped = {key: [] for key in GROUPS}
    for key in sorted(stars, key=lambda key: (stars[key]['pinned_at'], key)):
        if key.startswith('program:'):
            identity = key[len('program:'):]
            grouped[programs[identity]['group']].append(identity)
    ordered = [identity for key in GROUPS for identity in grouped[key]]
    ordered.extend(sorted(cores - set(ordered)))
    reports = {identity: program['reports']['items'] for identity, program in programs.items() if program.get('reports')}
    return Snapshot(now, tuple(ordered), MappingProxyType({core: n for n, core in enumerate(ordered)}),
                    MappingProxyType(programs), frozenset(stored), MappingProxyType(reports),
                    _freeze(shown), _freeze(seals), _freeze(queue_entries), MappingProxyType(witnesses))


# @beacon[
#   id=opc-pane@SnapshotBuilder,
#   slice_labels=opc-programs,opc-host-callers,
#   kind=ast,
#   comment=One program-cards-builder thread gathers local card star evidence pause and seal inputs and publishes one immutable revision for every tab. Quiet laps keep the revision; requests copy only their page or answer the marks unchanged envelope in constant time. No request thread joins evidence and no old full-read path remains.,
# ]
class SnapshotBuilder:
    """The sole snapshot writer; HTTP readers take a pointer and copy at most 100 cores."""
    def __init__(self, cards, pins, evidence, *, pauses=None, seals=None, interval=1):
        self.cards, self.pins, self.evidence = cards, pins, evidence
        self.pauses, self.seals, self.interval = pauses, seals, interval
        self._condition = threading.Condition()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._asked = self._finished = 0
        self._current = Snapshot(time.time(), (), MappingProxyType({}), MappingProxyType({}), frozenset(),
                                 MappingProxyType({}), MappingProxyType({}),
                                 _freeze({'sealed': {}, 'reopened': frozenset(), 'queue': None, 'scan_as_of': None}),
                                 MappingProxyType({}), MappingProxyType({}))
        self._instance, self._seq = uuid.uuid4().hex, 0
        self.thread = None

    def start(self):
        with self._condition:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name='program-cards-builder', daemon=True)
                self.thread.start()
        return self

    def refresh(self, *, wait=False):
        """Wake the one writer; waiting is for explicit fresh reads and deterministic fixtures."""
        with self._condition:
            self._asked += 1
            asked = self._asked
            self._wake.set()
            if wait:
                self._condition.wait_for(lambda: self._finished >= asked or self._stop.is_set())

    def close(self):
        self._stop.set()
        self._wake.set()
        with self._condition:
            self._condition.notify_all()
        if self.thread is not None:
            self.thread.join(5)

    def _run(self):
        while not self._stop.is_set():
            with self._condition:
                asked = self._asked
                self._wake.clear()
            try:
                previous = self._current
                built = snapshot(self.cards, self.pins, self.evidence, pauses=self.pauses,
                                 seals=self.seals() if self.seals else None, previous=previous)
                changed = previous is None or any(
                    getattr(previous, name) != getattr(built, name)
                    for name in ('cores', 'programs', 'card_cores', 'reports', 'pauses', 'seals', 'queue_entries'))
                with self._condition:
                    self._current = built if changed else replace(built, as_of=previous.as_of)
                    if changed:
                        self._seq += 1
            except Exception:
                logging.exception('Program cards snapshot build failed; keeping the last publication')
            finally:
                with self._condition:
                    self._finished = asked
                    self._condition.notify_all()
            self._wake.wait(self.interval)

    def read(self, *, rev=None, after=None, limit=100, core=None):
        """Read a bounded page, restarting at the first page when its revision moved."""
        if isinstance(limit, bool):
            raise ValueError('limit must be a positive integer')
        try:
            size = min(100, int(limit))
        except (TypeError, ValueError):
            raise ValueError('limit must be a positive integer') from None
        if size < 1:
            raise ValueError('limit must be a positive integer')
        with self._condition:
            current, revision = self._current, f'{self._instance}.{self._seq}'
        if rev == revision and after is None and core is None:
            return {'schemaVersion': 1, 'revision': revision, 'unchanged': True}
        start = current.positions.get(after, -1) + 1 if after is not None and rev == revision else 0
        selected = (core_of(core),) if core is not None else current.cores[start:start + size]
        shown = [current.programs[identity] for identity in selected if identity in current.programs]
        seals = {'sealed': {identity: _plain(current.seals['sealed'][identity]) for identity in selected
                            if identity in current.seals.get('sealed', {})},
                 'reopened': [identity for identity in selected if identity in current.seals.get('reopened', ())],
                 'queue': _plain(current.seals.get('queue')), 'scan_as_of': current.seals.get('scan_as_of')}
        if seals['queue'] is not None:
            queued = sorted(entry for identity in selected for entry in current.queue_entries.get(identity, ()))
            seals['queue'].update(entries=[_plain(entry) for _, entry in queued], as_of=current.as_of)
        answer = {'schemaVersion': 1, 'revision': revision, 'as_of': current.as_of,
                  'card_cores': [identity for identity in selected if identity in current.card_cores],
                  'reports': {identity: _plain(current.reports[identity]) for identity in selected if identity in current.reports},
                  'pauses': {identity: _plain(current.pauses[identity]) for identity in selected if identity in current.pauses},
                  'seals': seals}
        if core is not None:
            # A missing local card has always been an honest unjudged program, not a failed route.
            answer['program'] = _plain(shown[0]) if shown else {
                'core': selected[0], 'title': selected[0], 'root': f'[ap:{selected[0]}]',
                'kind': None, 'group': 'unjudged', 'reason': 'not yet judged', 'live': None,
                'sealed': False, 'seal_outcome': None, 'sealed_at': None, 'mark': None, 'starred': False,
                **{part: None for part in ('purpose', 'progress', 'result', 'reports', 'owed', 'card', 'from_workflowy_at')}}
        else:
            answer['groups'] = [{'key': key, 'programs': [_plain(program) for program in shown
                                 if program['starred'] and program['group'] == key]} for key in GROUPS]
            answer['nextAfter'] = selected[-1] if selected and start + size < len(current.cores) else None
        return answer

    def forgettable(self):
        """The existing group Clear uses the published group, never a second evidence join."""
        with self._condition:
            current = self._current
        return [identity for identity in current.cores
                if current.programs[identity]['starred'] and current.programs[identity]['group'] == 'forgettable'] if current else []


def progress(cards, cores):
    """Read the listed programs' progress and report items together from the stat-keyed local store."""
    lines, reports = {}, {}
    for core in cores:
        card = cards.load(core)
        if card and card.get('progress'):
            lines[core] = card['progress']
        if card and card.get('reports'):
            reports[core] = card['reports']['items']
    return {'schemaVersion': 1, 'as_of': time.time(), 'progress': lines, 'reports': reports}


class FreshWorkflowy:
    """Thin async adapter for A's sync; a late transport read cannot heal a file.

    The request's two-second deadline covers initialization, transport and waiting
    for A's program lock. A synchronous MCP read runs in a daemon thread so an
    unresponsive observer cannot make asyncio.run wait for executor shutdown.
    Cancellation leaves that thread read-only; only the awaiting sync can save.
    """
    def __init__(self, factory, deadline):
        self.factory, self.deadline = factory, deadline

    async def call(self, family, verb, params):
        ready, result = threading.Event(), []

        def read():
            try:
                client = self.factory()
                client.timeout = max(.001, self.deadline - time.monotonic())
                result.append((True, client.call(family, verb, params)))
            except Exception as error:
                result.append((False, error))
            finally:
                ready.set()

        threading.Thread(target=read, daemon=True).start()
        while not ready.is_set():
            await asyncio.sleep(.01)
        success, value = result[0]
        if not success:
            raise value
        return value


def fresh(cards, core, factory, seconds=2):
    """Fail soft, using A's locked heal and never a second parser or save path."""
    async def read():
        try:
            await asyncio.wait_for(cards.sync(FreshWorkflowy(factory, time.monotonic() + seconds),
                                             f'[ap:{core}]', source='fresh'), timeout=seconds)
            return 'checked'
        except Exception:
            return 'unavailable'

    return asyncio.run(read())
