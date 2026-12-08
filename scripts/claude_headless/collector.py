"""One lifecycle collector, hold/release/item writer, and binding-attested decider layer over Claude and Neon.

Part 2 of the destination build ([ap:DSXMTG] rev 2.5 LOCKED, §4.1, §4.8, §4.10–§4.12):
- Judges sessions on card change or deadline (grace, stalled, own-item bound, final bound, hold expiry), never on a
  180 s sweep or timer loop, capped at 16 judgements per tick and 4 closes in flight across both runtimes.
- Reads cards only (built from the in-memory record and, for Neon, the current generation's stored source row — one
  keyed read): never calls Runtime.state, Transcript.observe, Delivery.reconcile, or an agy_records walk (N4).
- Persists its boot epoch in ``meta['lifecycle.collector_epoch']`` and host-wide unreviewed envelope names in
  ``meta['lifecycle.envelope_unreviewed_raised']`` (no new table).
- Never forces an operator close; reaches ``may_close(mode='final')`` only after ``FINAL_S`` (48 h) with no native
  boundary, no unreleased hold, class != 'manager', automatic gate unable to close, and never an absent frontend.
"""
from __future__ import annotations

import asyncio
from collections import deque
import contextlib
import copy
import hashlib
import heapq
import hmac
import math
from pathlib import Path
import time

import native_surface

from session_card import (
    CAPS,
    CLASSES,
    DECIDER_KINDS,
    FINAL_S,
    GRACE,
    HOLD_CLASSES,
    PAST_GRACE_SLACK,
    QUIET,
    add_item,
    decider,
    end_item,
    hold as make_hold,
    item as make_item,
    lifetime_class,
    may_close,
    settled,
    stalled_bound,
)

from . import census, close_task
from .card_writer import claude_card, neon_card
from .catalog import rules

BOOT_ID = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
EPOCH_META_KEY = 'lifecycle.collector_epoch'
MAX_JUDGEMENTS_PER_TICK = 16
MAX_CLOSES_IN_FLIGHT = 4
OPERATOR_FORBIDDEN_DECIDER_KINDS = frozenset(('unknown', 'collector', 'keeper'))

_FINAL_ITEM_PREFIXES = ('stalled:', 'collection_refused:')
_FINAL_ITEM_EXACT = frozenset((
    'work_unknown',
    'self_started_turn',
    'schedule',
    'schedule_unknown',
    'never_started',
    'owner_uncertain',
))


# ---------------------------------------------------------------------------- decider, binding, holds, items (§4.8, §4.11)

def validate_decider(value, *, default_kind='unknown', allow_attested=False) -> dict:
    """Validate a typed decider payload; external callers cannot self-attest."""
    if value is None:
        if default_kind is None:
            raise ValueError('decider is required')
        return decider(default_kind, None, attested=False)
    if not isinstance(value, dict) or set(value) - {'kind', 'ref', 'attested'} or 'kind' not in value:
        raise ValueError('decider must be a typed {kind, ref, attested} object')
    checked = decider(value.get('kind'), value.get('ref'), attested=value.get('attested', False))
    if not allow_attested:
        checked['attested'] = False
    return checked


def _live_binding_session(host, binding: str):
    """Find the live Claude or Neon session of ``host`` whose private binding matches ``binding``, else None."""
    digest = hashlib.sha256(binding.encode()).hexdigest()
    for session in getattr(host, 'sessions', {}).values():
        record = getattr(session, 'record', None) or {}
        if record.get('owner') != 'host':
            continue
        proc = getattr(session, 'process', None)
        if proc is not None and getattr(proc, 'returncode', None) is not None:
            continue
        expected = record.get('context_binding_sha256')
        if isinstance(expected, str) and hmac.compare_digest(digest, expected):
            return record
    antigravity = getattr(host, 'antigravity', None)
    if antigravity is not None:
        for session in getattr(antigravity, 'sessions', {}).values():
            record = getattr(session, 'record', None) or {}
            if record.get('owner') != 'owned':
                continue
            proc = getattr(session, 'process', None)
            if proc is not None and getattr(proc, 'returncode', None) is not None:
                continue
            expected = record.get('context_binding_hash')
            if isinstance(expected, str) and hmac.compare_digest(digest, expected):
                return record
    return None


def resolve_close_decider(host, given_decider=None, *, binding=None, force: bool = False,
                          allow_attested: bool = False) -> dict:
    """Resolve the typed decider for an operator close (§4.11).

    When ``binding`` verifies against a live session of ``host``, the host sets ``attested=True`` and derives
    ``kind`` ('manager' or 'session') and ``ref`` (the caller's execution_id) itself, whatever kind was passed.
    A forced operator close refuses ``unknown``, ``collector`` and ``keeper`` with ``ValueError``.
    """
    if given_decider is not None:
        validated = validate_decider(given_decider, default_kind='unknown', allow_attested=allow_attested)
    else:
        validated = decider('unknown', None, attested=False)
    resolved = validated
    if binding is not None:
        if not isinstance(binding, str) or not binding:
            raise ValueError('binding must be a nonempty string')
        caller = _live_binding_session(host, binding)
        if caller is not None:
            cls = lifetime_class(caller.get('labels'), caller.get('role'))
            kind = 'manager' if cls == 'manager' else 'session'
            resolved = decider(kind, caller['execution_id'], attested=True)
    if force and resolved['kind'] in OPERATOR_FORBIDDEN_DECIDER_KINDS:
        raise ValueError(f"a forced close requires an operator decider, not {resolved['kind']!r}")
    return resolved


def _cap_holds(holds: list[dict]) -> list[dict]:
    if len(holds) <= CAPS['holds']:
        return holds
    open_holds = [row for row in holds if row.get('released') is None]
    released = sorted((row for row in holds if row.get('released') is not None),
                      key=lambda row: row.get('admitted_at') or 0)
    keep = set(id(row) for row in (open_holds + released[::-1])[:CAPS['holds']])
    return [row for row in holds if id(row) in keep]


def _cap_items(items: list[dict]) -> list[dict]:
    if len(items) <= CAPS['items']:
        return items
    open_items = [row for row in items if row.get('disposed') is None]
    ended = sorted((row for row in items if row.get('disposed') is not None),
                   key=lambda row: row.get('raised_at') or 0)
    keep = set(id(row) for row in (open_items + ended[::-1])[:CAPS['items']])
    return [row for row in items if id(row) in keep]


def admit_hold_on_record(record: dict, *, hold_class: str, ref, expiry=None, decider_obj=None, now: float) -> tuple[bool, dict]:
    """Validate and admit a hold onto ``record['holds']`` (§4.11).

    Raises ``ValueError`` for an unknown hold class, a bad reference, an expiry in the past, or a bad decider.
    Returns ``(changed, entry)``.
    """
    if hold_class not in HOLD_CLASSES:
        raise ValueError(f"a hold's class is one of {', '.join(HOLD_CLASSES)}, not {hold_class!r}")
    if expiry is not None:
        if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or not math.isfinite(expiry):
            raise ValueError("a hold's expiry must be a finite wall time or None")
        if expiry <= now:
            raise ValueError("a hold's expiry must be in the future")
    admitted_by = validate_decider(decider_obj, default_kind='unknown')
    entry = make_hold(hold_class, ref, admitted_at=now, admitted_by=admitted_by, expiry=expiry, released=None)
    holds = [copy.deepcopy(row) for row in (record.get('holds') or ())]
    for existing in holds:
        if existing.get('released') is None and existing.get('class') == hold_class and existing.get('ref') == entry['ref']:
            if existing.get('expiry') == entry['expiry'] and existing.get('admitted_by') == entry['admitted_by']:
                record['holds'] = holds
                return False, copy.deepcopy(existing)
            existing['expiry'] = entry['expiry']
            existing['admitted_at'] = entry['admitted_at']
            existing['admitted_by'] = copy.deepcopy(entry['admitted_by'])
            record['holds'] = holds
            return True, copy.deepcopy(existing)
    holds.append(entry)
    record['holds'] = _cap_holds(holds)
    return True, copy.deepcopy(entry)


def release_hold_on_record(record: dict, *, ref, decider_obj, now: float, allow_attested: bool = False) -> tuple[bool, dict | None]:
    """Release an unreleased hold matching ``ref`` on ``record['holds']`` (§4.11)."""
    if ref is None:
        raise ValueError("a hold's ref is required")
    resolved = validate_decider(decider_obj, default_kind=None, allow_attested=allow_attested)
    holds = [copy.deepcopy(row) for row in (record.get('holds') or ())]
    released_entry = None
    for row in holds:
        if row.get('released') is None and row.get('ref') == ref:
            row['released'] = {'at': now, 'decider': copy.deepcopy(resolved)}
            if released_entry is None:
                released_entry = copy.deepcopy(row)
    if released_entry is None:
        return False, None
    record['holds'] = holds
    return True, released_entry


def write_item(record: dict, reason: str, *, raised_at: float, detail=None) -> tuple[bool, dict]:
    """Raise at most one open item per ``[subject, generation, reason]`` key on ``record['items']`` (§3.4, §4.8)."""
    entry = make_item(record['execution_id'], record.get('generation'), reason, raised_at=raised_at, detail=detail)
    existing_items = record.get('items') or []
    for row in existing_items:
        if row.get('disposed') is None and row.get('key') == entry['key']:
            return False, copy.deepcopy(row)
    updated = _cap_items(add_item(existing_items, entry))
    record['items'] = updated
    return True, copy.deepcopy(entry)


def end_items_on_record(record: dict, predicate, *, at: float) -> bool:
    """End every open item matching ``predicate(entry)`` with ``cause_gone`` (§3.4, §4.8)."""
    items = record.get('items')
    if not items:
        return False
    changed = False
    updated = []
    for row in items:
        if row.get('disposed') is None and predicate(row):
            updated.append(end_item(row, at=at))
            changed = True
        else:
            updated.append(row)
    if changed:
        record['items'] = updated
    return changed


# ------------------------------------------------------------------------------------ lifecycle_memory worker (§4.12)

def _read_smaps_rollup(pid: int) -> tuple[int, int] | None:
    """Return ``(rss_bytes, pss_bytes)`` from ``/proc/<pid>/smaps_rollup``, or None when unavailable."""
    try:
        text = Path(f'/proc/{pid}/smaps_rollup').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    rss = pss = 0
    found = False
    for line in text.splitlines():
        if line.startswith('Rss:'):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                rss = int(parts[1]) * 1024
                found = True
        elif line.startswith('Pss:'):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                pss = int(parts[1]) * 1024
                found = True
    return (rss, pss) if found else None


def measure_lifecycle_memory(sessions_info: list[dict]) -> dict:
    """Worker-thread RSS/PSS sum from ``/proc/*/smaps_rollup`` per class and over past-grace sessions (§4.12)."""
    from .collection import _proc_children
    children = _proc_children()
    by_class = {cls: {'sessions': 0, 'processes': 0, 'rss_bytes': 0, 'pss_bytes': 0} for cls in CLASSES}
    past_grace = {'sessions': 0, 'processes': 0, 'rss_bytes': 0, 'pss_bytes': 0}
    total = {'sessions': 0, 'processes': 0, 'rss_bytes': 0, 'pss_bytes': 0}

    def tree_pids(root_pid: int) -> list[int]:
        seen, stack = set(), [root_pid]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for child in children.get(current, ()):
                if child not in seen:
                    stack.append(child)
        return list(seen)

    for info in sessions_info:
        cls = info.get('class') if info.get('class') in by_class else 'unknown'
        pid = info.get('pid')
        is_pg = bool(info.get('past_grace'))
        pids = tree_pids(pid) if isinstance(pid, int) and pid > 0 else []
        rss_sum = pss_sum = proc_count = 0
        for p in pids:
            mem = _read_smaps_rollup(p)
            if mem is not None:
                rss_sum += mem[0]
                pss_sum += mem[1]
                proc_count += 1
        for bucket in (by_class[cls], total):
            bucket['sessions'] += 1
            bucket['processes'] += proc_count
            bucket['rss_bytes'] += rss_sum
            bucket['pss_bytes'] += pss_sum
        if is_pg:
            past_grace['sessions'] += 1
            past_grace['processes'] += proc_count
            past_grace['rss_bytes'] += rss_sum
            past_grace['pss_bytes'] += pss_sum
    return {'by_class': by_class, 'past_grace': past_grace, 'total': total}


# --------------------------------------------------------------------------------------------------- Collector (§4.1)

def normalize_grace_override(override):
    """Validate optional test-only ``grace_override`` (None, non-negative finite number, or {class: seconds})."""
    if override is None:
        return None
    if not isinstance(override, bool) and isinstance(override, (int, float)):
        if not math.isfinite(override) or override < 0:
            raise ValueError('grace_override must be finite and non-negative')
        return {cls: float(override) for cls in CLASSES}
    if isinstance(override, dict):
        out = {}
        for key, value in override.items():
            if key not in CLASSES:
                raise ValueError(f'unknown grace_override class: {key!r}')
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f'grace_override[{key!r}] must be finite and non-negative')
            out[key] = float(value)
        return out
    raise ValueError('grace_override must be None, a number, or a dict of {class: seconds}')


def _is_final_item_reason(reason: str) -> bool:
    return reason in _FINAL_ITEM_EXACT or reason.startswith(_FINAL_ITEM_PREFIXES)


def _open_items(card: dict) -> list[dict]:
    return [row for row in (card.get('items') or ()) if row.get('disposed') is None]


def _open_holds(card: dict) -> list[dict]:
    return [row for row in (card.get('holds') or ()) if row.get('released') is None]


@contextlib.contextmanager
def _deferred(store):
    if store is not None and hasattr(store, 'deferred'):
        with store.deferred():
            yield
    else:
        yield


@contextlib.contextmanager
def _batch(store):
    if store is not None and hasattr(store, 'batch'):
        with _deferred(store), store.batch(defer_sync=True):
            yield
    else:
        with _deferred(store):
            yield


# @beacon[
#   id=opc@collector.Collector,
#   slice_labels=opc-session-lifecycle,opc-host-core,
#   kind=ast,
#   comment=One collector over both registries: judge on card change or deadline (grace, stalled), queue immediate seed-only readback for never-tasked Claude seats, pace, close, raise items, and commit deferred through the Syncer group round (never inline); reads an unknown owner's evidence again (rev 2.4).,
# ]
class Collector:
    """One reaper over Claude and Neon, owned by ``Host`` and driven from ``Host.lifecycle_tick``."""

    def __init__(self, host, *, grace_override=None):
        self.host = host
        self.grace_override = normalize_grace_override(grace_override)
        self._init_mono = host.monotonic()
        self.epoch_mono: float | None = None
        self.seeded = False
        self.queue: deque[str] = deque()
        self.queued: set[str] = set()
        self.deadlines: dict[str, tuple[float, str]] = {}
        self._heap: list[tuple[float, int, str]] = []
        self._seq = 0
        self.first_seen: dict[str, tuple[int | None, float]] = {}
        self.last_state: dict[str, dict] = {}
        self.judged_times: deque[float] = deque()
        self.in_flight: set[str] = set()
        self.pending_rereads: set[str] = set()
        self.owner_reread_at: dict[str, float] = {}
        self.seed_attempted: dict[str, tuple[int | None, int]] = {}
        self.item_raised_mono: dict[tuple[str, str, float], float] = {}
        self.stays_released_mono: dict[tuple[str, float], float] = {}
        self.tasks: dict[str, asyncio.Task] = {}

    def grace_for(self, cls: str) -> float:
        base = GRACE.get(cls, GRACE['unknown'])
        if self.grace_override is not None and cls in self.grace_override:
            return self.grace_override[cls]
        return base

    def ensure_epoch(self) -> float:
        """Load or create this boot's collector epoch in ``meta['lifecycle.collector_epoch']`` (§4.1 FA-1)."""
        if self.epoch_mono is not None:
            return self.epoch_mono
        now_mono = self.host.monotonic()
        stored = self.host.store.meta_get(EPOCH_META_KEY)
        if (isinstance(stored, dict) and stored.get('boot_id') == BOOT_ID
                and type(stored.get('mono')) in (int, float) and not isinstance(stored.get('mono'), bool)
                and math.isfinite(stored['mono']) and 0 <= stored['mono'] <= now_mono):
            self.epoch_mono = float(stored['mono'])
            return self.epoch_mono
        epoch = min(self._init_mono, now_mono)
        with _deferred(self.host.store):
            self.host.store.meta_set(EPOCH_META_KEY, {'boot_id': BOOT_ID, 'mono': epoch})
        self.epoch_mono = float(epoch)
        return self.epoch_mono

    def check_automatic(self, card: dict, now_mono: float) -> dict:
        """Evaluate ``session_card.may_close(card, mode='automatic', ...)`` using the collector's epoch and any
        test-only ``grace_override`` without duplicating ``may_close`` (N1)."""
        epoch = self.ensure_epoch()
        cls = card.get('class', 'unknown')
        default_grace = GRACE.get(cls, GRACE['unknown'])
        effective_grace = self.grace_for(cls)
        shift = default_grace - effective_grace
        result = may_close(card, mode='automatic', now_mono=now_mono + shift, boot_id=BOOT_ID, not_before=epoch)
        if result.get('eligible_at') is not None and shift != 0:
            result = {**result, 'eligible_at': result['eligible_at'] - shift}
        return result

    def note(self, eid_or_sid: str) -> None:
        """Enqueue one session for judgement at most once on card change (§4.1)."""
        if not isinstance(eid_or_sid, str) or not eid_or_sid:
            return
        eid = eid_or_sid if eid_or_sid.startswith(('cc-', 'agy-')) else 'cc-' + eid_or_sid
        if eid not in self.queued:
            self.queued.add(eid)
            self.queue.append(eid)

    def _schedule_deadline(self, eid: str, when: float, tag: str) -> None:
        existing = self.deadlines.get(eid)
        if existing is not None and existing[0] <= when:
            return
        self.deadlines[eid] = (when, tag)
        self._seq += 1
        heapq.heappush(self._heap, (when, self._seq, eid))

    def _set_earliest_deadline(self, eid: str, candidates: list[tuple[float, str]]) -> None:
        if not candidates:
            self.deadlines.pop(eid, None)
            return
        when, tag = min(candidates, key=lambda pair: pair[0])
        self.deadlines[eid] = (when, tag)
        self._seq += 1
        heapq.heappush(self._heap, (when, self._seq, eid))

    def closes_in_flight(self) -> int:
        active = set(self.in_flight)
        for sid, task in getattr(self.host, 'collection_tasks', {}).items():
            if not task.done():
                active.add('cc-' + sid)
        for sid, task in getattr(self.host, 'close_tasks', {}).items():
            if not task.done():
                active.add('cc-' + sid)
        antigravity = getattr(self.host, 'antigravity', None)
        if antigravity is not None:
            for sid, task in getattr(antigravity, 'close_tasks', {}).items():
                if not task.done():
                    active.add('agy-' + sid)
        return len(active)

    def _now_wall(self) -> float:
        return self.host.supervisor.clock()

    def _seed_initial(self) -> None:
        self.ensure_epoch()
        for sid in list(self.host.sessions):
            self.note('cc-' + sid)
        for bucket in ('uncertain', 'pipe'):
            for eid in self.host.warm.get(bucket, ()):
                self.note(eid)
        antigravity = getattr(self.host, 'antigravity', None)
        if antigravity is not None:
            for sid in list(antigravity.sessions):
                self.note('agy-' + sid)
            for bucket in ('uncertain', 'pipe'):
                for eid in antigravity.warm.get(bucket, ()):
                    self.note(eid)
        self.seeded = True

    def _load_candidate(self, eid: str):
        """Return ``(runtime_kind, sid, session_or_none, record, card)`` or None; never observes or walks tables (N4)."""
        if eid.startswith('cc-'):
            sid = eid[3:]
            session = self.host.sessions.get(sid)
            record = session.record if session is not None else self.host.store.get('sessions', sid)
            if record is None:
                return None
            live = (session is not None, None, bool(session and session.collection_in_progress), None)
            return 'claude', sid, session, record, claude_card(record, live=live)
        if eid.startswith('agy-'):
            antigravity = getattr(self.host, 'antigravity', None)
            if antigravity is None:
                return None
            sid = eid[4:]
            session = antigravity.sessions.get(sid)
            record = session.record if session is not None else self.host.store.agy_get('execution', sid)
            if record is None:
                return None
            source = self.host.store.agy_get('source', sid, record.get('generation')) or {}
            return 'neon', sid, session, record, neon_card(record, source=source)
        return None

    def _persist(self, kind: str, sid: str, session, record: dict) -> None:
        with _batch(self.host.store):
            if kind == 'claude':
                if session is not None:
                    session.update()
                else:
                    self.host.store.put('sessions', sid, record)
                    if getattr(self.host, 'catalog', None) is not None:
                        self.host.catalog.touch(sid)
            else:
                if session is not None:
                    session.save()
                else:
                    self.host.store.agy_put('execution', sid, record)
                    self.host.changed.set()

    def _rebuild_card(self, kind: str, sid: str, session, record: dict) -> dict:
        if kind == 'claude':
            live = (session is not None, None, bool(session and session.collection_in_progress), None)
            return claude_card(record, live=live)
        source = self.host.store.agy_get('source', sid, record.get('generation')) or {}
        return neon_card(record, source=source)

    def _boundary_mono(self, kind: str, session, card: dict) -> float | None:
        if kind == 'neon':
            boundary = (card.get('turn') or {}).get('boundary_at')
            if (isinstance(boundary, dict) and boundary.get('boot_id') == BOOT_ID
                    and type(boundary.get('mono')) in (int, float) and not isinstance(boundary.get('mono'), bool)):
                return float(boundary['mono'])
            return None
        mono = getattr(session, 'boundary_mono', None) if session is not None else None
        return float(mono) if type(mono) in (int, float) and not isinstance(mono, bool) else None

    def _track_task(self, eid: str, coro, *, counts_as_close: bool = True) -> None:
        if counts_as_close:
            self.in_flight.add(eid)
        task = asyncio.create_task(coro, name=f'collector:{eid}')
        self.tasks[eid] = task

        def done(finished):
            if self.tasks.get(eid) is finished:
                self.tasks.pop(eid, None)
            if counts_as_close:
                self.in_flight.discard(eid)
            try:
                finished.result()
            except asyncio.CancelledError:
                pass
            except Exception as error:
                if eid.startswith('cc-'):
                    self.host.supervisor.session_failure(eid[3:], 'collection', error)
            self.note(eid)

        task.add_done_callback(done)

    async def _run_claude_collect(self, session, decider_obj) -> None:
        from .collection import collect_session
        await collect_session(self.host, session, decider_obj=decider_obj)

    async def _run_neon_close(self, eid: str, generation: int, decider_obj: dict, mode: str) -> None:
        try:
            await self.host.antigravity.close(
                eid, generation=generation, decider=decider_obj, _internal_mode=mode)
        except Exception:
            pass  # a refusal under the session's lock leaves the card updated for the next change/deadline

    async def _run_claude_final_close(self, sid: str, generation: int, decider_obj: dict) -> None:
        try:
            await self.host._collector_final_close(sid, generation, decider_obj)
        except Exception:
            pass

    async def _reread_unknown_owner(self, kind: str, sid: str, eid: str) -> None:
        """Worker-thread re-read of an unknown owner's evidence, ending absent-frontend orphans first (§4.1, §4.9)."""
        try:
            if kind == 'neon':
                antigravity = self.host.antigravity
                session = antigravity.sessions.get(sid)
                record = session.record if session is not None else self.host.store.agy_get('execution', sid)
                if record is None or record.get('owner') != 'unknown':
                    return
                snapshot_record = copy.deepcopy(record)

                def probe():
                    from .antigravity import owner_evidence
                    evidence = owner_evidence(snapshot_record)
                    found = census.snapshot(snapshot_record)
                    outcomes = []
                    frontend_absent = bool(evidence.get('process_absent')) or not census.frontend_alive(snapshot_record)
                    if frontend_absent and (evidence.get('lock_held') is True or found['processes']):
                        outcomes = census.end_orphans(snapshot_record)
                        evidence = owner_evidence(snapshot_record)
                        found = census.snapshot(snapshot_record)
                    evidence.update(
                        census_checked=True,
                        binding_processes=len(found['processes']),
                        frontend='absent' if evidence.get('process_absent') else 'alive',
                        lock_holders=[{'pid': r['pid'], 'binding': r['binding']} for r in found['lock_holders']],
                    )
                    return evidence, found, outcomes

                evidence, found, outcomes = await asyncio.to_thread(probe)
                session = antigravity.sessions.get(sid)
                record = session.record if session is not None else self.host.store.agy_get('execution', sid)
                if record is None or record.get('owner') != 'unknown':
                    return
                now_wall = self._now_wall()
                need_terminal = False
                with _batch(self.host.store):
                    if outcomes:
                        self.host.store.agy_event(sid, record['generation'], 'orphans_ended', {
                            'processes': outcomes,
                            'decider': decider('collector', 'census:orphans', attested=True),
                        })
                        stuck = [row for row in outcomes if row['outcome'] == 'close_stuck']
                        if stuck:
                            write_item(record, 'close_stuck', raised_at=now_wall,
                                       detail={'processes': stuck[:20], 'step': 'kill'})
                    record['owner_evidence'] = evidence
                    source = self.host.store.agy_get('source', sid, record.get('generation')) or {}
                    probed_card = neon_card({**record, 'owner': 'gone'}, source=source)
                    if probed_card['process']['absence_proved']:
                        record['owner'] = 'gone'
                        end_items_on_record(record, lambda row: row.get('reason') in ('owner_uncertain', 'orphan_descendant'),
                                            at=now_wall)
                        self._persist('neon', sid, session, record)
                        need_terminal = session is not None
                    else:
                        detail = {
                            'frontend': evidence.get('frontend', 'unknown'),
                            'pid': record.get('pid'),
                            'binding_processes': [r['pid'] for r in found['processes'][:8]],
                            'lock_holders': evidence.get('lock_holders', [])[:8],
                        }
                        # Refresh open owner_uncertain item detail or raise it if not open yet.
                        updated = False
                        for row in record.get('items') or ():
                            if row.get('disposed') is None and row.get('reason') == 'owner_uncertain':
                                row['detail'] = detail
                                updated = True
                        if not updated:
                            write_item(record, 'owner_uncertain', raised_at=now_wall, detail=detail)
                        self._persist('neon', sid, session, record)
                        self.owner_reread_at[eid] = self.host.monotonic() + QUIET
                if need_terminal:
                    await close_task.terminal(antigravity, session, finished_by='natural_exit')
            else:
                session = self.host.sessions.get(sid)
                record = session.record if session is not None else self.host.store.get('sessions', sid)
                if record is None or record.get('owner') != 'unknown':
                    return
                snapshot_record = copy.deepcopy(record)
                snapshot_record['owner_lock_path'] = str(self.host.root / sid / 'owner.lock')

                def probe_claude():
                    from .host import owner_lock
                    alive = census.frontend_alive(snapshot_record)
                    found = census.snapshot(snapshot_record)
                    outcomes = []
                    if not alive and found['processes']:
                        outcomes = census.end_orphans(snapshot_record)
                        found = census.snapshot(snapshot_record)
                    lock_held = False
                    lock_file = Path(snapshot_record['owner_lock_path'])
                    if lock_file.exists():
                        try:
                            fd = owner_lock(lock_file)
                        except RuntimeError:
                            lock_held = True
                        else:
                            import os
                            os.close(fd)
                    return alive, lock_held, found, outcomes

                alive, lock_held, found, outcomes = await asyncio.to_thread(probe_claude)
                session = self.host.sessions.get(sid)
                record = session.record if session is not None else self.host.store.get('sessions', sid)
                if record is None or record.get('owner') != 'unknown':
                    return
                now_wall = self._now_wall()
                with _batch(self.host.store):
                    if outcomes:
                        self.host.store.event(sid, record['generation'], 'orphans_ended', {
                            'processes': outcomes,
                            'decider': decider('collector', 'census:orphans', attested=True),
                        })
                    if not alive and not lock_held and not found['processes']:
                        record['owner'] = 'gone'
                        if record.get('state') == 'ownership_unknown':
                            record['state'] = 'exited'
                        end_items_on_record(record, lambda row: row.get('reason') in ('owner_uncertain', 'orphan_descendant'),
                                            at=now_wall)
                        self._persist('claude', sid, session, record)
                    else:
                        detail = {
                            'frontend': 'alive' if alive else 'absent',
                            'pid': record.get('pid'),
                            'binding_processes': [r['pid'] for r in found['processes'][:8]],
                            'lock_holders': [{'pid': r['pid'], 'binding': r['binding']} for r in found['lock_holders'][:8]],
                        }
                        updated = False
                        for row in record.get('items') or ():
                            if row.get('disposed') is None and row.get('reason') == 'owner_uncertain':
                                row['detail'] = detail
                                updated = True
                        if not updated:
                            write_item(record, 'owner_uncertain', raised_at=now_wall, detail=detail)
                        self._persist('claude', sid, session, record)
                        self.owner_reread_at[eid] = self.host.monotonic() + QUIET
        finally:
            self.pending_rereads.discard(eid)
            self.note(eid)

    def _judge_one(self, eid: str, now_mono: float, now_wall: float) -> None:
        loaded = self._load_candidate(eid)
        if loaded is None:
            self.last_state.pop(eid, None)
            self.deadlines.pop(eid, None)
            self.first_seen.pop(eid, None)
            self.owner_reread_at.pop(eid, None)
            self.seed_attempted.pop(eid, None)
            return
        kind, sid, session, record, card = loaded
        gen = record.get('generation')
        dirty = False
        deadlines: list[tuple[float, str]] = []

        # 1. H2.3 handoff: post-serve paced close for setup_failed / abandoned Neon records.
        if (kind == 'neon' and record.get('close_pending') in ('setup_failed', 'abandoned')
                and (record.get('close') or {}).get('state') != 'closed'):
            runtime = self.host.antigravity
            if sid not in getattr(runtime, 'close_tasks', {}):
                if self.closes_in_flight() >= MAX_CLOSES_IN_FLIGHT:
                    self._set_earliest_deadline(eid, [(now_mono + 1.0, 'pace')])
                    return
                if session is None:
                    from .antigravity import Native
                    session = Native(runtime, record, None, None)
                    runtime.sessions[sid] = session
                task = close_task.start(runtime, session, first_step='terminate')
                self.in_flight.add(eid)
                task.add_done_callback(lambda _t, e=eid: (self.in_flight.discard(e), self.note(e)))
            self._record_index(eid, kind, session, record, card, None, None, None)
            return

        # 2. Track first watch per (eid, generation).
        seen = self.first_seen.get(eid)
        if seen is None or seen[0] != gen:
            self.first_seen[eid] = (gen, now_mono)
            first_watch = now_mono
        else:
            first_watch = seen[1]

        # 3. Release any expired holds (stays holds with expiry <= now_wall) and schedule future hold expiries.
        holds = record.get('holds') or []
        expired_refs = [
            row['ref'] for row in holds
            if row.get('released') is None and row.get('expiry') is not None and row['expiry'] <= now_wall
        ]
        if expired_refs:
            exp_decider = decider('collector', 'expiry', attested=True)
            with _batch(self.host.store):
                for ref in expired_refs:
                    released_ok, entry = release_hold_on_record(
                        record, ref=ref, decider_obj=exp_decider, now=now_wall, allow_attested=True)
                    if released_ok:
                        dirty = True
                        if kind == 'claude':
                            self.host.store.event(sid, gen, 'hold_released', {'ref': ref, 'decider': exp_decider})
                        else:
                            self.host.store.agy_event(sid, gen, 'hold_released', {'ref': ref, 'decider': exp_decider})
                if dirty:
                    self._persist(kind, sid, session, record)
                    card = self._rebuild_card(kind, sid, session, record)
                    dirty = False
        for row in (record.get('holds') or ()):
            if row.get('released') is None and row.get('expiry') is not None and row['expiry'] > now_wall:
                deadlines.append((now_mono + (row['expiry'] - now_wall), 'hold_expiry'))

        # 4. Terminal / gone / closing records: clean up and update index.
        if card.get('forgotten') or card['process']['state'] in ('absent', 'none'):
            self.owner_reread_at.pop(eid, None)
            self.seed_attempted.pop(eid, None)
            if end_items_on_record(record, lambda row: row.get('reason') == 'class_unknown', at=now_wall):
                self._persist(kind, sid, session, record)
                card = self._rebuild_card(kind, sid, session, record)
            self._set_earliest_deadline(eid, deadlines)
            self._record_index(eid, kind, session, record, card, 'gone', None, None)
            return
        if card['close']['state'] != 'none':
            self._set_earliest_deadline(eid, deadlines)
            self._record_index(eid, kind, session, record, card, 'closing', None, None)
            return

        # 5. Claude §4.10 envelope unreviewed names (host-wide once) and idle-proof refusal items.
        claude_refusal = None
        if kind == 'claude':
            unreviewed = rules.unreviewed_envelope_names(record)
            # P5 §5.2 sites 3 and 4: the record's own evidence enters the register with no new frame. No transaction is
            # open here (`_deferred` is the only writer below), so each write is its own and confirms at once. The item
            # path that follows (and collector.py's claim) is untouched.
            for surface, name in rules.unreviewed_envelope_pairs(record):
                self.host.native_register.observe('claude', surface, name, effect='recorded', session=eid,
                                                  version=record.get('native_cli_version'))
            for subtype in record.get('unknown_system_subtypes') or ():
                if not (isinstance(subtype, str) and native_surface.known('claude', 'system_subtype', subtype)):
                    self.host.native_register.observe('claude', 'system_subtype', str(subtype),
                                                      effect='refuses_collection', session=eid,
                                                      version=record.get('native_cli_version'))
            unreviewed_set = set(unreviewed)
            if end_items_on_record(
                record,
                lambda row: row.get('reason', '').startswith('envelope_unreviewed:')
                and row['reason'][len('envelope_unreviewed:'):] not in unreviewed_set,
                at=now_wall,
            ):
                dirty = True
            if unreviewed:
                with _deferred(self.host.store):
                    fresh_names = self.host.store.claim_envelope_unreviewed(unreviewed)
                for name in fresh_names:
                    raised, _ = write_item(record, f'envelope_unreviewed:{name}', raised_at=now_wall,
                                           detail={'name': name})
                    if raised:
                        dirty = True
            claude_refusal = rules.collection_refusal(record, gen)
            if claude_refusal is not None:
                code_str = claude_refusal['code']
                reason_key = f'collection_refused:{code_str}'
                if end_items_on_record(
                    record,
                    lambda row: row.get('reason', '').startswith('collection_refused:')
                    and row.get('reason') != reason_key,
                    at=now_wall,
                ):
                    dirty = True
                raised, _ = write_item(record, reason_key, raised_at=now_wall,
                                       detail={'code': code_str, 'text': claude_refusal['text']})
                if raised:
                    dirty = True
            else:
                if end_items_on_record(
                    record,
                    lambda row: row.get('reason', '').startswith('collection_refused:'),
                    at=now_wall,
                ):
                    dirty = True
            if dirty:
                self._persist(kind, sid, session, record)
                card = self._rebuild_card(kind, sid, session, record)
                dirty = False

        # 6. Native boundary anchor (§4.1, Tower G1-Q2).
        last_boundary = self._boundary_mono(kind, session, card)
        boundary_anchor = max(last_boundary, first_watch) if last_boundary is not None else first_watch

        # 7. Neon self_started_turn (§4.6).
        if kind == 'neon':
            if (card['process']['state'] == 'alive' and card['turn']['state'] == 'in_progress'
                    and card['turn']['started_by'] == 'runtime'):
                self_deadline = boundary_anchor + QUIET
                if now_mono >= self_deadline:
                    record['own_turn'] = 'unknown'
                    write_item(record, 'self_started_turn', raised_at=now_wall,
                               detail={'started_by': 'runtime', 'quiet_s': QUIET})
                    self._persist(kind, sid, session, record)
                    card = self._rebuild_card(kind, sid, session, record)
                else:
                    deadlines.append((self_deadline, 'self_started_turn'))
            elif card['turn']['state'] == 'idle':
                if end_items_on_record(record, lambda row: row.get('reason') == 'self_started_turn', at=now_wall):
                    self._persist(kind, sid, session, record)
                    card = self._rebuild_card(kind, sid, session, record)

        # 8. Neon unwitnessed not-ready setup past QUIET -> abandoned (§4.3 No witness).
        if (kind == 'neon' and (card['process']['state'] == 'starting' or not card['process']['ready'])
                and not record.get('process_witness') and card['close']['state'] == 'none'):
            abandon_at = boundary_anchor + QUIET
            if now_mono >= abandon_at:
                if self.closes_in_flight() >= MAX_CLOSES_IN_FLIGHT:
                    deadlines.append((now_mono + 1.0, 'pace'))
                else:
                    record['close_pending'] = 'abandoned'
                    self._persist(kind, sid, session, record)
                    runtime = self.host.antigravity
                    if session is None:
                        from .antigravity import Native
                        session = Native(runtime, record, None, None)
                        runtime.sessions[sid] = session
                    task = close_task.start(runtime, session, first_step='terminate')
                    self.in_flight.add(eid)
                    task.add_done_callback(lambda _t, e=eid: (self.in_flight.discard(e), self.note(e)))
                    self._set_earliest_deadline(eid, deadlines)
                    self._record_index(eid, kind, session, record, card, 'not_ready', None, None)
                    return
            else:
                deadlines.append((abandon_at, 'abandoned'))

        # 9. Evaluate may_close(mode='automatic').
        gate = self.check_automatic(card, now_mono)
        code = gate['code']
        cls = card['class']

        # End items whose cause has cleared (§4.8).
        def cause_gone(row: dict) -> bool:
            r = row.get('reason', '')
            if r == 'class_unknown':
                return cls != 'unknown'
            if r == 'never_started':
                return card['episode']['state'] != 'none'
            if r == 'work_unknown':
                return card['work']['coverage'] == 'complete' and card['work']['wake'] != 'unknown'
            if r == 'schedule_unknown':
                return card['schedule']['coverage'] == 'complete'
            if r == 'owner_uncertain':
                return card['process']['state'] != 'unknown'
            if r.startswith('stalled:'):
                return code != r[len('stalled:'):]
            return False

        if end_items_on_record(record, cause_gone, at=now_wall):
            dirty = True

        # K1: class_unknown raised once when the collector first judges a class=='unknown' card settled (§4.8).
        if cls == 'unknown' and settled(card):
            raised, _ = write_item(record, 'class_unknown', raised_at=now_wall,
                                   detail={'role': card['identity'].get('role'), 'labels': card.get('labels')})
            if raised:
                dirty = True

        if dirty:
            self._persist(kind, sid, session, record)
            card = self._rebuild_card(kind, sid, session, record)
            dirty = False

        # Claude seed-only readback immediately on never-tasked process (§4.3 Claude).
        # card_writer.claude_card maps background_level_unknown into work.advisories (code=='advisory') so
        # operator closes waive it while the collector still requires one seed readback to start settled_since.
        if kind == 'claude' and record.get('background_level_known') is True:
            self.seed_attempted.pop(eid, None)
        if (kind == 'claude' and code in ('advisory', 'work_unknown') and claude_refusal is None
                and session is not None and session.process is not None and session.process.returncode is None
                and not session.collection_in_progress and eid not in self.in_flight):
            from .collection import UNKNOWN_LEVEL
            from .settlement import settlement_blockers
            if settlement_blockers(record, require_native=True) == [UNKNOWN_LEVEL]:
                seed_key = (gen, getattr(session, 'work_revision', 0))
                if self.seed_attempted.get(eid) != seed_key:
                    cmd_lock = getattr(session, 'command_lock', None)
                    if cmd_lock is not None and cmd_lock.locked():
                        deadlines.append((now_mono + 1.0, 'pace'))
                    elif self.closes_in_flight() < MAX_CLOSES_IN_FLIGHT:
                        self.seed_attempted[eid] = seed_key
                        self._track_task(eid, self._run_claude_collect(session, None), counts_as_close=True)
                        self._set_earliest_deadline(eid, deadlines)
                        self._record_index(eid, kind, session, record, card, code, None, None)
                        return
                    else:
                        deadlines.append((now_mono + 1.0, 'pace'))

        # Automatic close admitted!
        if gate['ok'] and claude_refusal is None:
            if eid not in self.in_flight:
                if self.closes_in_flight() >= MAX_CLOSES_IN_FLIGHT:
                    deadlines.append((now_mono + 1.0, 'pace'))
                else:
                    grace_s = self.grace_for(cls)
                    grace_str = str(int(grace_s)) if grace_s == int(grace_s) else f'{grace_s:g}'
                    close_decider = decider('collector', f'grace:{cls}:{grace_str}', attested=True)
                    if kind == 'claude':
                        if session is not None and session.process is not None and session.process.returncode is None:
                            self._track_task(eid, self._run_claude_collect(session, close_decider), counts_as_close=True)
                    else:
                        self._track_task(eid, self._run_neon_close(eid, gen, close_decider, 'automatic'),
                                         counts_as_close=True)
            self._set_earliest_deadline(eid, deadlines)
            self._record_index(eid, kind, session, record, card, None, None, None)
            return

        # 10. Non-ok codes: schedule deadlines and raise items at their bounds (§4.1, §4.8, §4.8.1).
        stalled_dl = None
        own_item_dl = None
        epoch = self.ensure_epoch()
        if code == 'grace' and gate.get('eligible_at') is not None:
            deadlines.append((gate['eligible_at'], 'grace'))
        elif code == 'never_started':
            own_item_dl = first_watch + QUIET
            if now_mono >= own_item_dl:
                raised, _ = write_item(record, 'never_started', raised_at=now_wall, detail={'class': cls})
                if raised:
                    dirty = True
            else:
                deadlines.append((own_item_dl, 'never_started'))
        elif code == 'work_unknown':
            own_item_dl = boundary_anchor + QUIET
            if now_mono >= own_item_dl:
                raised, _ = write_item(record, 'work_unknown', raised_at=now_wall,
                                       detail={'coverage': card['work']['coverage'], 'wake': card['work']['wake'],
                                               'unknown': list(card.get('unknown') or ())})
                if raised:
                    dirty = True
            else:
                deadlines.append((own_item_dl, 'work_unknown'))
        elif code in ('schedule', 'schedule_unknown'):
            since = card.get('settled_since')
            since_mono = (since['mono'] if isinstance(since, dict) and since.get('boot_id') == BOOT_ID
                          and type(since.get('mono')) in (int, float) else boundary_anchor)
            own_item_dl = max(since_mono, epoch) + self.grace_for(cls)
            if now_mono >= own_item_dl:
                detail = ({'calls': card['schedule']['calls'][:8]} if code == 'schedule'
                          else {'coverage': 'unknown'})
                raised, _ = write_item(record, code, raised_at=now_wall, detail=detail)
                if raised:
                    dirty = True
            else:
                deadlines.append((own_item_dl, code))
        elif code == 'owner_uncertain':
            reread_at = self.owner_reread_at.get(eid)
            if reread_at is None:
                reread_at = boundary_anchor + QUIET
                self.owner_reread_at[eid] = reread_at
            own_item_dl = reread_at
            if now_mono >= reread_at:
                raised, _ = write_item(record, 'owner_uncertain', raised_at=now_wall,
                                       detail={'pid': record.get('pid')})
                if raised:
                    dirty = True
                if eid not in self.pending_rereads:
                    self.pending_rereads.add(eid)
                    self.owner_reread_at[eid] = now_mono + QUIET
                    self._track_task(eid + ':reread', self._reread_unknown_owner(kind, sid, eid),
                                     counts_as_close=False)
                deadlines.append((now_mono + QUIET, 'owner_uncertain'))
            else:
                deadlines.append((reread_at, 'owner_uncertain'))
        elif code is not None:
            bound = stalled_bound(card, code)
            if bound is not None:
                if code == 'advisory':
                    bound = self.grace_for(cls)
                stalled_dl = boundary_anchor + bound
                if now_mono >= stalled_dl:
                    raised, _ = write_item(record, f'stalled:{code}', raised_at=now_wall,
                                           detail={'code': code, 'bound_s': bound})
                    if raised:
                        dirty = True
                else:
                    deadlines.append((stalled_dl, f'stalled:{code}'))

        if dirty:
            self._persist(kind, sid, session, record)
            card = self._rebuild_card(kind, sid, session, record)
            dirty = False

        # 11. Final bound (§4.1, rev 2.4 Tower G1): mode='final' after FINAL_S (48 h) with no native boundary.
        automatic_unable = (not gate['ok'] and code != 'grace') or claude_refusal is not None
        if automatic_unable and cls != 'manager' and not _open_holds(card):
            final_candidates = []
            items = card.get('items') or []
            for idx, row in enumerate(items, start=1):
                if row.get('disposed') is not None:
                    continue
                reason = row.get('reason', '')
                if not _is_final_item_reason(reason):
                    continue
                if reason == 'owner_uncertain':
                    # Frontend witnessed absent is NEVER final-closed (§4.1 rule 3).
                    ev = record.get('owner_evidence') or {}
                    det = row.get('detail') or {}
                    if ev.get('frontend') == 'absent' or ev.get('process_absent') is True or det.get('frontend') == 'absent':
                        continue
                final_candidates.append((idx, row))
            if final_candidates:
                # Latest of: item raised, release of last stays hold naming it (or any stays hold), last boundary.
                stays_monos = []
                for h in (card.get('holds') or ()):
                    if (h.get('class') == 'stays' and isinstance(h.get('released'), dict)
                            and type(h['released'].get('at')) in (int, float)):
                        rel_wall = h['released']['at']
                        skey = (eid, rel_wall)
                        if skey not in self.stays_released_mono:
                            self.stays_released_mono[skey] = now_mono - max(0.0, now_wall - rel_wall)
                        stays_monos.append(self.stays_released_mono[skey])
                last_stays_mono = max(stays_monos) if stays_monos else None
                earliest_final_at = None
                chosen = None
                for idx, row in final_candidates:
                    raised_at = row.get('raised_at')
                    if type(raised_at) in (int, float):
                        ikey = (eid, row.get('reason', ''), raised_at)
                        if ikey not in self.item_raised_mono:
                            self.item_raised_mono[ikey] = now_mono - max(0.0, now_wall - raised_at)
                        raised_mono = self.item_raised_mono[ikey]
                    else:
                        raised_mono = first_watch
                    anchors = [raised_mono, boundary_anchor]
                    if last_stays_mono is not None:
                        anchors.append(last_stays_mono)
                    final_at = max(anchors) + FINAL_S
                    if earliest_final_at is None or final_at < earliest_final_at:
                        earliest_final_at = final_at
                        chosen = (idx, row, final_at)
                if chosen is not None:
                    idx, row, final_at = chosen
                    if now_mono >= final_at:
                        final_gate = may_close(card, mode='final')
                        if final_gate['ok']:
                            if self.closes_in_flight() >= MAX_CLOSES_IN_FLIGHT:
                                deadlines.append((now_mono + 1.0, 'pace'))
                            elif eid not in self.in_flight:
                                ref = f"final:{row['reason']}:item:{idx}"
                                final_decider = decider('collector', ref, attested=True)
                                if kind == 'neon':
                                    self._track_task(eid, self._run_neon_close(eid, gen, final_decider, 'final'),
                                                     counts_as_close=True)
                                else:
                                    self._track_task(eid, self._run_claude_final_close(sid, gen, final_decider),
                                                     counts_as_close=True)
                    else:
                        deadlines.append((final_at, 'final'))

        self._set_earliest_deadline(eid, deadlines)
        self._record_index(eid, kind, session, record, card, code, stalled_dl, own_item_dl)

    def _record_index(self, eid: str, kind: str, session, record: dict, card: dict,
                      code: str | None, stalled_dl: float | None, own_item_dl: float | None) -> None:
        self.last_state[eid] = {
            'kind': kind,
            'class': card['class'],
            'resident': not card.get('forgotten') and card['process']['state'] not in ('absent', 'none'),
            'card': card,
            'code': code,
            'pid': (getattr(getattr(session, 'process', None), 'pid', None)
                    if session is not None else record.get('pid')),
            'stalled_deadline': stalled_dl,
            'own_item_deadline': own_item_dl,
        }

    # @beacon[
    #   id=opc@collector.Collector.tick,
    #   slice_labels=opc-session-lifecycle,opc-host-core,
    #   kind=ast,
    #   comment=One-second collector tick: fire expired deadlines and judge at most 16 queued sessions, pacing closes to at most 4 in flight across Claude and Neon; routes collector record, event and meta writes through deferred Syncer batches so ticks never force _inline().,
    # ]
    def tick(self) -> int:
        """Drive due deadlines and queued card changes; returns the number of sessions judged this tick."""
        if getattr(self.host, 'stopping', False):
            return 0
        now_mono = self.host.monotonic()
        now_wall = self._now_wall()
        if not self.seeded:
            self._seed_initial()
        # Fire expired deadlines from the min-heap.
        while self._heap and self._heap[0][0] <= now_mono:
            when, _seq, eid = heapq.heappop(self._heap)
            current = self.deadlines.get(eid)
            if current is None or current[0] != when:
                continue
            self.deadlines.pop(eid, None)
            self.note(eid)
        judged = 0
        while self.queue and judged < MAX_JUDGEMENTS_PER_TICK:
            eid = self.queue.popleft()
            self.queued.discard(eid)
            self._judge_one(eid, now_mono, now_wall)
            self.judged_times.append(now_mono)
            judged += 1
        cutoff = now_mono - 60.0
        while self.judged_times and self.judged_times[0] < cutoff:
            self.judged_times.popleft()
        return judged

    def _is_past_grace(self, entry: dict, now_mono: float) -> bool:
        """Whether a resident unheld session is past its grace or stalled/item bound (§4.12, rev 2.4 L5)."""
        card = entry['card']
        if not entry['resident'] or card.get('forgotten') or _open_holds(card):
            return False
        if card['close']['state'] != 'none':
            return False
        cls = card['class']
        if cls not in GRACE:
            return False
        epoch = self.epoch_mono if self.epoch_mono is not None else self._init_mono
        if settled(card):
            since = card.get('settled_since')
            if (isinstance(since, dict) and since.get('boot_id') == BOOT_ID
                    and type(since.get('mono')) in (int, float)
                    and now_mono >= max(since['mono'], epoch) + self.grace_for(cls) + PAST_GRACE_SLACK):
                return True
        for dl in (entry.get('stalled_deadline'), entry.get('own_item_deadline')):
            if dl is not None and now_mono >= dl:
                return True
        return False

    def _live_index(self, now_mono: float) -> dict[str, dict]:
        """In-memory snapshot for ``health.lifecycle`` with zero store reads (§4.12)."""
        entries = dict(self.last_state)
        for sid, session in self.host.sessions.items():
            eid = 'cc-' + sid
            prev = entries.get(eid)
            card = claude_card(session.record, live=(True, None, session.collection_in_progress, None))
            entries[eid] = {
                'kind': 'claude', 'class': card['class'],
                'resident': not card.get('forgotten') and card['process']['state'] not in ('absent', 'none'),
                'card': card, 'code': prev['code'] if prev else None,
                'pid': getattr(getattr(session, 'process', None), 'pid', None) or session.record.get('pid'),
                'stalled_deadline': prev['stalled_deadline'] if prev else None,
                'own_item_deadline': prev['own_item_deadline'] if prev else None,
            }
        antigravity = getattr(self.host, 'antigravity', None)
        if antigravity is not None:
            for sid, session in antigravity.sessions.items():
                eid = 'agy-' + sid
                prev = entries.get(eid)
                if prev is None:
                    card = neon_card(session.record, source={})
                    entries[eid] = {
                        'kind': 'neon', 'class': card['class'],
                        'resident': not card.get('forgotten') and card['process']['state'] not in ('absent', 'none'),
                        'card': card, 'code': None,
                        'pid': getattr(getattr(session, 'process', None), 'pid', None) or session.record.get('pid'),
                        'stalled_deadline': None, 'own_item_deadline': None,
                    }
                else:
                    # Keep live holds/items/close/settled_since fresh from in-memory record with zero store reads.
                    refreshed = dict(prev['card'])
                    refreshed['holds'] = list(session.record.get('holds') or ())
                    refreshed['items'] = list(session.record.get('items') or ())
                    refreshed['settled_since'] = session.record.get('settled_since')
                    if isinstance(session.record.get('close'), dict):
                        refreshed['close'] = session.record['close']
                    entries[eid] = {**prev, 'card': refreshed}
        return entries

    def health(self) -> dict:
        """Compute ``health.lifecycle`` from the collector's in-memory index with zero store reads (§4.12)."""
        now_mono = self.host.monotonic()
        now_wall = self._now_wall()
        cutoff = now_mono - 60.0
        while self.judged_times and self.judged_times[0] < cutoff:
            self.judged_times.popleft()
        entries = self._live_index(now_mono)
        resident = {cls: 0 for cls in CLASSES}
        pg_count = 0
        pg_by_class: dict[str, int] = {}
        pg_without_item = 0
        causes_open = 0
        oldest_raised: float | None = None
        close_stuck = 0
        for entry in entries.values():
            card = entry['card']
            cls = card['class'] if card['class'] in resident else 'unknown'
            if entry['resident']:
                resident[cls] += 1
            open_list = _open_items(card)
            for row in open_list:
                causes_open += 1
                if row.get('reason') == 'close_stuck':
                    close_stuck += 1
                raised = row.get('raised_at')
                if type(raised) in (int, float) and (oldest_raised is None or raised < oldest_raised):
                    oldest_raised = raised
            if self._is_past_grace(entry, now_mono):
                pg_count += 1
                pg_by_class[cls] = pg_by_class.get(cls, 0) + 1
                if not open_list:
                    pg_without_item += 1
        defunct_map = {}
        for owner in (self.host, getattr(self.host, 'antigravity', None)):
            for row in getattr(owner, 'defunct_children', ()) or ():
                if isinstance(row, dict) and 'pid' in row:
                    defunct_map[row['pid']] = row
        oldest_age = round(max(0.0, now_wall - oldest_raised), 1) if oldest_raised is not None else None
        return {
            'resident': resident,
            'past_grace': {'count': pg_count, 'by_class': pg_by_class, 'without_item': pg_without_item},
            'causes_open': causes_open,
            'oldest_cause_age_s': oldest_age,
            'closes_in_flight': self.closes_in_flight(),
            'close_stuck': close_stuck,
            'defunct_children': list(defunct_map.values()),
            'deadlines': len(self.deadlines),
            'judged_last_minute': len(self.judged_times),
        }

    def memory_snapshot_inputs(self) -> list[dict]:
        """Plain snapshot of resident sessions on the core loop for ``measure_lifecycle_memory`` in a worker thread."""
        now_mono = self.host.monotonic()
        entries = self._live_index(now_mono)
        out = []
        for eid, entry in entries.items():
            if not entry['resident']:
                continue
            out.append({
                'id': eid,
                'class': entry['class'],
                'pid': entry.get('pid'),
                'past_grace': self._is_past_grace(entry, now_mono),
            })
        return out
