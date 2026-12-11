"""Lifecycle record helpers and read-only host telemetry.

The engine owns admission and scheduling. This module neither selects sessions
to close nor starts readbacks, timers, final closes or private reapers.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import math
from pathlib import Path

from session_card import (
    CAPS, CLASSES, GRACE, HOLD_CLASSES, PAST_GRACE_SLACK,
    add_item, collection_bound, decider, end_item, hold as make_hold,
    item as make_item, lifetime_class, may_close, settled,
)
from .card_writer import claude_card, neon_card

BOOT_ID = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
EPOCH_META_KEY = 'lifecycle.collector_epoch'
OPERATOR_FORBIDDEN_DECIDER_KINDS = frozenset(('unknown', 'collector', 'keeper'))


def validate_decider(value, *, default_kind='unknown', allow_attested=False) -> dict:
    """Validate the existing typed decider payload; external callers cannot self-attest."""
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


def _live_binding_session(host, binding):
    digest = hashlib.sha256(binding.encode()).hexdigest()
    for owner, owned, field in ((host, 'host', 'context_binding_sha256'),
                               (getattr(host, 'antigravity', None), 'owned', 'context_binding_hash')):
        for session in getattr(owner, 'sessions', {}).values():
            record = session.record
            proc = session.process
            if record.get('owner') != owned or (proc is not None and proc.returncode is not None):
                continue
            expected = record.get(field)
            if isinstance(expected, str) and hmac.compare_digest(digest, expected):
                return record
    return None


def resolve_close_decider(host, given_decider=None, *, binding=None, force=False, allow_attested=False):
    """Preserve binding-derived operator authority and the existing forced-close decider fence."""
    resolved = validate_decider(given_decider, allow_attested=allow_attested)
    if binding is not None:
        if not isinstance(binding, str) or not binding:
            raise ValueError('binding must be a nonempty string')
        caller = _live_binding_session(host, binding)
        if caller is not None:
            kind = 'manager' if lifetime_class(caller.get('labels'), caller.get('role')) == 'manager' else 'session'
            resolved = decider(kind, caller['execution_id'], attested=True)
    if force and resolved['kind'] in OPERATOR_FORBIDDEN_DECIDER_KINDS:
        raise ValueError(f"a forced close requires an operator decider, not {resolved['kind']!r}")
    return resolved


def _cap_holds(holds):
    if len(holds) <= CAPS['holds']:
        return holds
    opened = [row for row in holds if row.get('released') is None]
    ended = sorted((row for row in holds if row.get('released') is not None),
                   key=lambda row: row.get('admitted_at') or 0)
    keep = {id(row) for row in (opened + ended[::-1])[:CAPS['holds']]}
    return [row for row in holds if id(row) in keep]


def _cap_items(items):
    if len(items) <= CAPS['items']:
        return items
    opened = [row for row in items if row.get('disposed') is None]
    ended = sorted((row for row in items if row.get('disposed') is not None),
                   key=lambda row: row.get('raised_at') or 0)
    keep = {id(row) for row in (opened + ended[::-1])[:CAPS['items']]}
    return [row for row in items if id(row) in keep]


def admit_hold_on_record(record, *, hold_class, ref, expiry=None, decider_obj=None, now):
    """Admit a session hold with the existing vocabulary, validation and retained history."""
    if hold_class not in HOLD_CLASSES:
        raise ValueError(f"a hold's class is one of {', '.join(HOLD_CLASSES)}, not {hold_class!r}")
    if expiry is not None:
        if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or not math.isfinite(expiry):
            raise ValueError("a hold's expiry must be a finite wall time or None")
        if expiry <= now:
            raise ValueError("a hold's expiry must be in the future")
    entry = make_hold(hold_class, ref, admitted_at=now,
                      admitted_by=validate_decider(decider_obj), expiry=expiry, released=None)
    holds = copy.deepcopy(record.get('holds') or [])
    for existing in holds:
        if existing.get('released') is None and existing.get('class') == hold_class and existing.get('ref') == entry['ref']:
            changed = existing.get('expiry') != entry['expiry'] or existing.get('admitted_by') != entry['admitted_by']
            if changed:
                existing.update(expiry=entry['expiry'], admitted_at=entry['admitted_at'],
                                admitted_by=copy.deepcopy(entry['admitted_by']))
            record['holds'] = holds
            return changed, copy.deepcopy(existing)
    holds.append(entry)
    record['holds'] = _cap_holds(holds)
    return True, copy.deepcopy(entry)


def release_hold_on_record(record, *, ref, decider_obj, now, allow_attested=False):
    """Release a matching hold without changing close authority."""
    if ref is None:
        raise ValueError("a hold's ref is required")
    resolved = validate_decider(decider_obj, default_kind=None, allow_attested=allow_attested)
    holds = copy.deepcopy(record.get('holds') or [])
    released = None
    for row in holds:
        if row.get('released') is None and row.get('ref') == ref:
            row['released'] = {'at': now, 'decider': copy.deepcopy(resolved)}
            if released is None:
                released = copy.deepcopy(row)
    if released is None:
        return False, None
    record['holds'] = holds
    return True, released


def write_item(record, reason, *, subtype=None, raised_at, detail=None):
    """Raise at most one open item per existing subject, generation and reason key."""
    entry = make_item(record['execution_id'], record.get('generation'), reason, subtype=subtype,
                      raised_at=raised_at, detail=detail)
    for row in record.get('items') or ():
        if row.get('disposed') is None and row.get('key') == entry['key']:
            return False, copy.deepcopy(row)
    record['items'] = _cap_items(add_item(record.get('items') or [], entry))
    return True, copy.deepcopy(entry)


def end_items_on_record(record, predicate, *, at):
    """End matching causes without writing an operator disposition."""
    changed, rows = False, []
    for row in record.get('items') or ():
        if row.get('disposed') is None and predicate(row):
            rows.append(end_item(row, at=at))
            changed = True
        else:
            rows.append(row)
    if changed:
        record['items'] = rows
    return changed


def _read_smaps_rollup(pid):
    try:
        text = Path(f'/proc/{pid}/smaps_rollup').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    values = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in ('Rss:', 'Pss:') and parts[1].isdigit():
            values[parts[0]] = int(parts[1]) * 1024
    return (values.get('Rss:', 0), values.get('Pss:', 0)) if values else None


def measure_lifecycle_memory(sessions_info):
    """Read RSS and PSS off the core loop; never use memory pressure as close policy."""
    from .collection import _proc_children
    children = _proc_children()
    def bucket():
        return {'sessions': 0, 'processes': 0, 'rss_bytes': 0, 'pss_bytes': 0}
    by_class = {cls: bucket() for cls in CLASSES}
    past_grace, total = bucket(), bucket()
    for info in sessions_info:
        cls = info.get('class') if info.get('class') in by_class else 'unknown'
        pid = info.get('pid')
        seen, stack = set(), [pid] if isinstance(pid, int) and pid > 0 else []
        rss = pss = count = 0
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(children.get(current, ()))
            mem = _read_smaps_rollup(current)
            if mem is not None:
                rss += mem[0]
                pss += mem[1]
                count += 1
        for target in [by_class[cls], total] + ([past_grace] if info.get('past_grace') else []):
            target['sessions'] += 1
            target['processes'] += count
            target['rss_bytes'] += rss
            target['pss_bytes'] += pss
    return {'by_class': by_class, 'past_grace': past_grace, 'total': total}


def normalize_grace_override(override):
    """Retain the fixture-only grace override used by existing host telemetry."""
    if override is None:
        return None
    if type(override) in (int, float):
        override = {cls: override for cls in CLASSES}
    if not isinstance(override, dict):
        raise ValueError('grace_override must be None, a number, or a dict of {class: seconds}')
    for key, value in override.items():
        if key not in CLASSES or type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError('grace_override must contain known classes and finite non-negative values')
    return {key: float(value) for key, value in override.items()}


# @beacon[
#   id=opc@collector.Collector,
#   slice_labels=opc-session-lifecycle,opc-host-core,
#   kind=ast,
#   comment=Read-only lifecycle telemetry and legacy card-change notification sink; never schedules closes, readbacks, deadlines or stalled promotions. The engine alone owns lifecycle policy and slots.,
# ]
class Collector:
    """Compatibility home for resident counts, not a lifecycle authority."""

    def __init__(self, host, *, grace_override=None):
        self.host = host
        self.grace_override = normalize_grace_override(grace_override)
        self._init_mono = host.monotonic()
        self.tasks = {}

    def grace_for(self, cls):
        return (self.grace_override or {}).get(cls, GRACE.get(cls, GRACE['unknown']))

    def ensure_epoch(self):
        """Read the historical epoch without creating or refreshing any policy state."""
        stored = self.host.store.meta_get(EPOCH_META_KEY)
        if (isinstance(stored, dict) and stored.get('boot_id') == BOOT_ID
                and type(stored.get('mono')) in (int, float)):
            return float(stored['mono'])
        return self._init_mono

    def check_automatic(self, card, now_mono):
        """The existing pure gate with fixture grace mapping; no admission or scheduling."""
        cls = card.get('class', 'unknown')
        shift = GRACE.get(cls, GRACE['unknown']) - self.grace_for(cls)
        result = may_close(card, mode='automatic', now_mono=now_mono + shift,
                           boot_id=BOOT_ID, not_before=self.ensure_epoch())
        if result.get('eligible_at') is not None:
            result = {**result, 'eligible_at': result['eligible_at'] - shift}
        return result

    def note(self, eid_or_sid):
        """Legacy notification sink; callers no longer enqueue private lifecycle work."""

    def _live_index(self):
        rows = {}
        for sid, session in self.host.sessions.items():
            card = claude_card(session.record, live=(True, None, session.collection_in_progress, None))
            rows['cc-' + sid] = (session, card)
        for sid, session in getattr(getattr(self.host, 'antigravity', None), 'sessions', {}).items():
            rows['agy-' + sid] = (session, neon_card(session.record, source={}))
        return rows

    def _is_past_grace(self, card):
        if card['process']['state'] in ('absent', 'none') or card['close']['state'] != 'none':
            return False
        if any(row.get('released') is None for row in card.get('holds') or ()):
            return False
        since = card.get('settled_since')
        if settled(card) and isinstance(since, dict) and since.get('boot_id') == BOOT_ID:
            mono = since.get('mono')
            return type(mono) in (int, float) and self.host.monotonic() >= (
                max(mono, self.ensure_epoch()) + self.grace_for(card.get('class')) + PAST_GRACE_SLACK)
        return False

    def health(self):
        """Compute lightweight lifecycle counts without store walks or native traffic."""
        resident = {cls: 0 for cls in CLASSES}
        by_class, causes, oldest, pg, without = {}, 0, None, 0, 0
        close_stuck = 0
        for session, card in self._live_index().values():
            cls = card['class'] if card['class'] in resident else 'unknown'
            if not card.get('forgotten') and card['process']['state'] not in ('absent', 'none'):
                resident[cls] += 1
            opened = [row for row in card.get('items') or () if row.get('disposed') is None]
            causes += len(opened)
            for row in opened:
                reason = row.get('reason')
                close_stuck += (reason.get('code') if isinstance(reason, dict) else reason) == 'close_stuck'
                at = row.get('raised_at')
                if type(at) in (int, float):
                    oldest = at if oldest is None else min(oldest, at)
            if self._is_past_grace(card):
                pg += 1
                by_class[cls] = by_class.get(cls, 0) + 1
                without += not opened
        defunct = {}
        for owner in (self.host, getattr(self.host, 'antigravity', None)):
            for row in getattr(owner, 'defunct_children', ()) or ():
                if isinstance(row, dict) and 'pid' in row:
                    defunct[row['pid']] = row
        return {'resident': resident, 'past_grace': {'count': pg, 'by_class': by_class, 'without_item': without},
                'causes_open': causes, 'close_stuck': close_stuck,
                'oldest_cause_age_s': max(0, self.host.supervisor.clock() - oldest) if oldest is not None else None,
                'defunct_children': list(defunct.values())}

    def memory_snapshot_inputs(self):
        return [{'id': eid, 'class': card['class'], 'pid': session.record.get('pid'),
                 'past_grace': self._is_past_grace(card)}
                for eid, (session, card) in self._live_index().items()
                if card['process']['state'] not in ('absent', 'none')]
