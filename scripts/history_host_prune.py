"""15-minute host-store retention for closed, History-captured Claude and Neon sessions.

Runs on the existing History capture cadence (oc-history-capture.timer) and via
`oc.sh history host-prune`. Reuses history_trim's adapters, verified full-original
publication, Room star/Keep checks, freestanding/relay holds, Host.forget /
Host.forget_neon deleters, and completion observation before stamping pruned_at.

Never touches running or idle-open sessions, OpenCode, rows.sqlite3.bad-*, or any
unverified/uncaptured session, and never runs VACUUM (auto_vacuum=INCREMENTAL +
Host.maintain_working_store's reclaim_pages reuses and returns freed pages).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import time

import history_trim as trim
import oc_history as history
import oc_history_settings
import oc_seal_ledger
from claude_headless.catalog.rules import program_of as list_program
from opencode_programs import _core

DEFAULT_NEON_GRACE_MINUTES = 30.0
DEFAULT_CLAUDE_SEALED_GRACE_MINUTES = 30.0
DEFAULT_CLAUDE_FREE_GRACE_MINUTES = 60.0
CAPTURE_MAX_SESSIONS = 50
CAPTURE_TIME_BUDGET_SECONDS = 120.0
CLAUDE_FREE_ROLES = frozenset({'worker', 'helper'})
NEON_HELD_ROLES = frozenset({'manager', 'conductor'})


def _claude_raw_missing(record, state_root, eid):
    """True only when both stdout.bin and prompt.md are absent across all generations."""
    run_dir = record.get('run_dir')
    if run_dir and (Path(run_dir) / 'prompt.md').is_file():
        return False
    sid = record.get('native_uuid') or eid.removeprefix('cc-')
    sdir = Path(state_root) / sid if state_root else (Path(run_dir).parent if run_dir else None)
    if sdir is None or not sdir.is_dir():
        return True
    try:
        for child in sdir.iterdir():
            if child.is_dir() and ((child / 'stdout.bin').exists() or (child / 'prompt.md').is_file()):
                return False
    except OSError:
        return False
    return True


def _persisted_programs():
    """Program cores tagged #oc-persist from Room.programs (pure local SQLite; fails closed)."""
    from engine.room import Room
    from oc_sessions import PERSIST_RE
    room = Room.open()
    try:
        cores = set()
        cursor = None
        while True:
            page = room.programs(limit=100, cursor=cursor)
            if trim._page_refused(page):
                trim._raise_mark_page(page)
            for item in trim._mark_page_rows(page):
                if isinstance(item, dict) and PERSIST_RE.search(item.get('name') or ''):
                    core = _core(item.get('program'))
                    if core:
                        cores.add(core)
            if not trim._page_more(page):
                break
            cursor = trim._page_cursor(page)
        return cores
    finally:
        room.store.close()


def _claude_inventory(sources, archived, adapter):
    """All Claude host sessions via one incremental RememberedHostRows read, plus subagents."""
    rows = []
    for record in sources.host_list(all=True):
        if not isinstance(record, dict) or not record.get('execution_id'):
            continue
        eid = record['execution_id']
        core = list_program(record) or _core((record.get('labels') or {}).get('program'))
        adapter.records[eid] = record
        key = 'claude:' + eid
        unit = 'program:' + core if core else archived.get(key, {}).get('unit_key') or 'session:' + key
        path = record.get('native_transcript_path_expected')
        if not path:
            transcript = sources.transcripts().get(key)
            path = str(transcript.path) if transcript else None
        rows.append({
            **archived.get(key, {}),
            'key': key, 'id': eid, 'backend': 'claude', 'unit_key': unit,
            'program_core': core, 'parent_key': None, 'kind': 'session',
            'role': record.get('role'), 'title': (record.get('labels') or {}).get('title') or eid,
            'evidence': 'live', 'transcript_path': path,
            'already_archived': bool(record.get('archived')),
            'forget_pending': bool(record.get('forget_pending')),
        })
        if path:
            for child in sorted((Path(path).with_suffix('') / 'subagents').glob('agent-*.jsonl')):
                child_key = key + '/' + child.stem
                rows.append({
                    **archived.get(child_key, {}),
                    'key': child_key, 'id': child_key.removeprefix('claude:'), 'backend': 'claude',
                    'unit_key': unit, 'program_core': core, 'parent_key': key,
                    'kind': 'subagent', 'role': 'subagent', 'title': child.stem,
                    'evidence': 'live', 'delete_with': key, 'transcript_path': str(child),
                })
    return rows


def _neon_inventory(sources, archived, adapter):
    """All Neon host executions via one incremental changes-feed inventory view."""
    rows = []
    for card in sources.antigravity_list():
        if not isinstance(card, dict) or not card.get('execution_id'):
            continue
        eid = card['execution_id']
        core = _core(card.get('program'))
        adapter.agy_cards[eid] = card
        key = 'antigravity:' + eid
        unit = 'program:' + core if core else archived.get(key, {}).get('unit_key') or 'session:' + key
        forgotten = history._neon_forgotten(card)
        rows.append({
            **archived.get(key, {}),
            'key': key, 'id': eid, 'backend': 'antigravity', 'unit_key': unit,
            'program_core': core, 'parent_key': None, 'kind': 'session',
            'role': card.get('role'),
            'title': (card.get('labels') or {}).get('title') or archived.get(key, {}).get('title') or eid,
            'evidence': 'live',
            'already_archived': forgotten is not None,
            'forget_pending': forgotten == 'pending',
        })
    return rows


def _is_manager(row, archived):
    return bool(row.get('manager') or str(row.get('role') or '').lower() == 'manager'
                or str(archived.get(row['key'], {}).get('role') or '').lower() == 'manager')


def _within_grace(adapter, row, now, minutes):
    """True when activity is missing/recent or first_launched_at is inside the same floor."""
    last, launched = adapter.activity(row), adapter.launched(row)
    floor = now - minutes * 60000
    return last is None or last > floor or (launched is not None and launched > floor)


def _sealed_program_busy(rows_by_core, adapters):
    """Cores with any live or non-ended member (matching history_trim.plan's sealed-program guard)."""
    busy = set()
    for core, members in rows_by_core.items():
        for row in members:
            if row.get('delete_with') or row.get('already_archived'):
                continue
            adapter = adapters[row['backend']]
            if adapter.live(row) or not adapter.ended(row):
                busy.add(core)
                break
    return busy


def _observe_and_mark(con, settings, pairs, adapters, result, pending_reason, *, chunk_size=50):
    """Observe completed forgets and stamp pruned_at in bounded batches (avoiding one 1.1 GB scan per row)."""
    ready: list[tuple[str, list[str]]] = []
    for row, removed in pairs:
        try:
            if adapters[row['backend']].observe(row):
                ready.append((row['key'], removed))
            else:
                result['pending'].append({'key': row['key'], 'reason': pending_reason})
        except Exception as error:
            result['failures'].append({'key': row['key'], 'reason': str(error)})
    for idx in range(0, len(ready), chunk_size):
        chunk = ready[idx:idx + chunk_size]
        keys = [k for _root, rem in chunk for k in rem]
        try:
            with history.history_session_locks(settings, keys, 'host-prune', wait_seconds=0):
                result['deleted'].extend(trim._mark_pruned(con, keys))
        except history.HistoryBusy:
            for root_key, rem in chunk:
                try:
                    with history.history_session_locks(settings, rem, 'host-prune', wait_seconds=0):
                        result['deleted'].extend(trim._mark_pruned(con, rem))
                except history.HistoryBusy:
                    result['pending'].append({'key': root_key, 'reason': 'session lock busy during observe'})
                except Exception as error:
                    result['failures'].append({'key': root_key, 'reason': str(error)})
        except Exception as error:
            for root_key, _rem in chunk:
                result['failures'].append({'key': root_key, 'reason': str(error)})
        if idx + chunk_size < len(ready):
            time.sleep(0.05)


# @beacon[
#   id=history-host-prune@prune_host,
#   slice_labels=opc-history,opc-host-store,opc-stores,
#   kind=ast,
#   comment=Prune closed, compact-History-verified host sessions via Host.forget and Host.forget_neon: refuses when Room.active_session_references or Host.health's open-escalation state is unreadable, holds every referenced session eid and session with an open escalation (rechecked again before each forget), relaxes R2/R1 age holds for closed Neon workers (after usage-ingest and first-launch grace), missing-raw Claude orphans, sealed-plain Claude sessions, and freestanding closed Claude workers/helpers while keeping every running/open, structural, starred, Keep, persist, relay, wait, and uncaptured guard intact. Writes and reads back each full original before calling the host deleter.,
# ]
def prune_host(con=None, settings=None, *, sources=None, host=None, pins=None, ledger=None,
               keeps=None, relay=None, persisted=None, now=None, dry_run=False, automatic=True,
               wait=False, max_sessions=None, time_budget_seconds=None, lock_held=False,
               lock_wait_seconds=None, neon_grace_minutes=DEFAULT_NEON_GRACE_MINUTES,
               claude_sealed_grace_minutes=DEFAULT_CLAUDE_SEALED_GRACE_MINUTES,
               claude_free_grace_minutes=DEFAULT_CLAUDE_FREE_GRACE_MINUTES, active_refs=None):
    """Plan and execute safe host-DB pruning through Host.forget / Host.forget_neon.

    Room.active_session_references() and Host.health's open escalation state are
    required: an unreadable answer refuses the whole pass. active_refs is the test
    seam (a dict answer or a callable returning one). Referenced and escalated
    sessions are held at planning and checked again before each forget.
    """
    from oc_backend import HostConnection, host_socket
    started = time.monotonic()
    now = history.now_ms() if now is None else now
    settings = settings or oc_history_settings.load()
    result = {
        'state': 'ok', 'dry_run': bool(dry_run), 'eligible': [], 'deleted': [], 'admitted': [],
        'pending': [], 'skipped': [], 'failures': [], 'originals': [],
        'counts_by_bucket': {}, 'held_by_reason': {}, 'duration_seconds': 0.0,
    }
    if not dry_run and (halted := history.tripwire_halt()):
        result.update(state='skipped', reason=halted, duration_seconds=time.monotonic() - started)
        return result

    sources = sources or history.Sources()
    host = host or HostConnection(host_socket())
    standing = trim._room_pins() if pins is None else pins.standing()
    if standing.get('state') != 'ok':
        raise RuntimeError(f"star store {standing.get('state')}: {standing.get('detail') or standing.get('path')}")
    pinned = standing['pins']
    ledger = oc_seal_ledger.read() if ledger is None else ledger
    persisted_cores = _persisted_programs() if persisted is None else set(persisted)
    keeps_doc = trim._freestanding_keeps() if keeps is None else keeps
    if keeps_doc.get('error'):
        raise RuntimeError('current Managers, standing agents and live waits unreadable: ' + str(keeps_doc['error']))
    relay_names = trim._relay_named() if relay is None else set(relay)

    from contextlib import ExitStack
    locks = ExitStack()
    if not dry_run and not lock_held:
        wait_s = history.HISTORY_LOCK_WAIT_SECONDS if lock_wait_seconds is None else lock_wait_seconds
        locks.enter_context(history.history_lock(settings, 'host-prune', wait_seconds=wait_s))
    owned = con is None
    try:
        if owned:
            if not dry_run:
                history.seed_missing(settings)
            con = history.open_archive(settings.archive_path, readonly=dry_run)
        sources._history_con, sources._history_writable = con, not dry_run
        health = host.call('health', wait=False)
        escalations, escalation_error = trim._escalation_state(health)
        if escalation_error:
            raise RuntimeError('host escalation state unreadable: ' + escalation_error)
        references, reference_error = trim._reference_state(active_refs)
        if reference_error:
            raise RuntimeError('active session references unreadable: ' + reference_error)
        state_root = health.get('state_root')
        implemented = set(health.get('implemented') or ())
        agy_ops = set(health.get('antigravity_operations') or ())
        columns = 'key,unit_key,backend,id,native_uuid,program_core,parent_key,kind,role,title,source_json,raw_bytes,pruned_at,witness'
        if 'restored_at' in {r[1] for r in con.execute('PRAGMA table_info(sessions)')}:
            columns += ',restored_at'
        archived = {r['key']: dict(r) for r in con.execute('SELECT ' + columns + ' FROM sessions')}

        claude_ad = trim.ClaudeTrim(sources=sources, host=host, health=health, archived=archived, settings=settings)
        neon_ad = trim.NeonTrim(sources=sources, host=host, health=health, archived=archived, settings=settings)
        adapters = {'claude': claude_ad, 'antigravity': neon_ad}

        claude_rows = _claude_inventory(sources, archived, claude_ad)
        neon_rows = _neon_inventory(sources, archived, neon_ad)
        all_rows = claude_rows + neon_rows
        live_by_key = {r['key']: r for r in all_rows}
        rows_by_core: dict[str, list[dict]] = {}
        for row in all_rows:
            if row.get('program_core'):
                rows_by_core.setdefault(row['program_core'], []).append(row)

        # Observe any previously admitted tombstones whose completion was not yet stamped in History.
        if not dry_run:
            prior_pairs = []
            for row in all_rows:
                if row.get('delete_with') or not row.get('already_archived') or row.get('pruned_at') is not None:
                    continue
                if row['key'] not in archived:
                    continue
                removed = trim._trim_descendants(
                    {k: r for k, r in live_by_key.items() if r['backend'] == row['backend']}, row['key'])
                prior_pairs.append((row, removed))
            if prior_pairs:
                _observe_and_mark(con, settings, prior_pairs, adapters, result, 'forget still pending')

        # Collect active structural parent/base references across unforgotten host sessions.
        fork_bases = set()
        neon_parents = set()
        for row in all_rows:
            if row.get('already_archived') or row.get('delete_with'):
                continue
            labels = adapters[row['backend']].labels(row)
            for field in ('seat_base', 'warm_sid'):
                if labels.get(field):
                    fork_bases.add(labels[field])
            if row['backend'] == 'antigravity':
                card = neon_ad.agy_cards.get(row['id']) or {}
                for ref in (card.get('parent'), labels.get('parent'), labels.get('seat_base'), labels.get('warm_sid')):
                    if ref:
                        neon_parents.add(ref)

        sealed_busy = _sealed_program_busy(rows_by_core, adapters)
        held_counts: Counter[str] = Counter()
        bucket_counts: Counter[str] = Counter()
        candidates: list[tuple[str, dict]] = []

        def hold(reason):
            held_counts[reason] += 1

        for row in all_rows:
            if row.get('delete_with') or row.get('already_archived'):
                continue
            key, eid, backend = row['key'], row['id'], row['backend']
            adapter = adapters[backend]
            core = row.get('program_core')
            labels = adapter.labels(row)
            role = str(row.get('role') or '').lower()

            if key not in archived:
                hold(f'{backend}:not-in-history')
                continue
            if eid in references:
                hold(f'{backend}:active-session-reference')
                continue
            if eid in escalations:
                hold(f'{backend}:open-escalation')
                continue
            if automatic and archived[key].get('restored_at') is not None:
                hold(f'{backend}:restored-by-hand')
                continue
            if 'session:' + key in pinned:
                hold(f'{backend}:session-starred')
                continue
            if core and core in persisted_cores:
                hold(f'{backend}:oc-persist')
                continue
            if core and core in ledger:
                pin = pinned.get('program:' + core)
                if pin is not None:
                    hold(f"{backend}:sealed-program-{'keep' if pin.get('mark') == 'keep' else 'starred'}")
                    continue
                if core in sealed_busy:
                    hold(f'{backend}:sealed-program-has-live')
                    continue
            if eid in keeps_doc['conversations'] or trim._waited_on(eid, adapter.socket(row), keeps_doc['targets']):
                hold(f'{backend}:freestanding-keep-or-wait')
                continue
            if trim._named(eid, relay_names):
                hold(f'{backend}:relay-leg')
                continue
            if adapter.live(row):
                hold(f'{backend}:live-or-waiting')
                continue
            if not adapter.ended(row):
                hold(f'{backend}:not-ended')
                continue

            if backend == 'antigravity':
                if 'forget_neon' not in implemented or 'export_original' not in agy_ops:
                    hold('antigravity:host-capability-missing')
                    continue
                if _is_manager(row, archived) or role in NEON_HELD_ROLES:
                    hold('antigravity:manager-or-conductor')
                    continue
                if labels.get('kind') == 'warm' or labels.get('pre_pass') or eid in fork_bases or eid in neon_parents:
                    hold('antigravity:base-or-parent')
                    continue
                if _within_grace(adapter, row, now, neon_grace_minutes):
                    hold('antigravity:within-grace')
                    continue
                ok_cap, _r, reason_cap, _by = adapter.can_trim(row)
                if not ok_cap:
                    hold(f'antigravity:{reason_cap}')
                    continue
                bucket = 'neon_closed'
            else:
                if 'forget' not in implemented:
                    hold('claude:host-capability-missing')
                    continue
                rec = claude_ad.records.get(eid) or {}
                raw_missing = _claude_raw_missing(rec, state_root, eid)
                if raw_missing:
                    if _is_manager(row, archived) and eid in keeps_doc['conversations']:
                        hold('claude:current-manager')
                        continue
                    launched = adapter.launched(row)
                    grace = claude_sealed_grace_minutes if core else claude_free_grace_minutes
                    if launched is not None and launched > now - grace * 60000:
                        hold('claude:orphan-within-launch-grace')
                        continue
                    bucket = 'claude_orphan_missing_raw'
                elif core and core in ledger:
                    if _is_manager(row, archived):
                        hold('claude:manager')
                        continue
                    if labels.get('kind') == 'warm' or labels.get('pre_pass') or eid in fork_bases:
                        hold('claude:base-or-prepass')
                        continue
                    if _within_grace(adapter, row, now, claude_sealed_grace_minutes):
                        hold('claude:sealed-within-grace')
                        continue
                    bucket = 'claude_sealed_plain'
                elif not core:
                    if _is_manager(row, archived) or role not in CLAUDE_FREE_ROLES:
                        hold('claude:free-non-worker')
                        continue
                    if labels.get('kind') == 'warm' or labels.get('pre_pass') or eid in fork_bases:
                        hold('claude:base-or-prepass')
                        continue
                    if _within_grace(adapter, row, now, claude_free_grace_minutes):
                        hold('claude:free-within-grace')
                        continue
                    bucket = 'claude_free_worker'
                else:
                    hold('claude:unsealed-intact-kept')
                    continue

            candidates.append((bucket, row))
            bucket_counts[bucket] += 1

        # Prioritize Neon (highest live growth rate) then missing-raw Claude orphans, then sealed/free Claude.
        order_rank = {
            'neon_closed': 0,
            'claude_orphan_missing_raw': 1,
            'claude_sealed_plain': 2,
            'claude_free_worker': 3,
        }
        candidates.sort(key=lambda item: (order_rank.get(item[0], 9), adapters[item[1]['backend']].activity(item[1]) or 0, item[1]['key']))
        result['counts_by_bucket'] = dict(bucket_counts)
        result['held_by_reason'] = dict(held_counts)
        result['eligible'] = [row['key'] for _, row in candidates]

        if dry_run:
            result['duration_seconds'] = time.monotonic() - started
            return result

        stamp = datetime.fromtimestamp(now / 1000, timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        admitted_rows: list[tuple[dict, list[str]]] = []
        processed = 0
        for bucket, row in candidates:
            if max_sessions is not None and processed >= max_sessions:
                break
            if time_budget_seconds is not None and (time.monotonic() - started) >= time_budget_seconds:
                break
            key, eid, backend = row['key'], row['id'], row['backend']
            adapter = adapters[backend]
            removed = trim._trim_descendants(
                {k: r for k, r in live_by_key.items() if r['backend'] == backend}, key)
            # Check closure members are not starred/restored.
            blocked_member = next((m for m in removed if 'session:' + m in pinned
                                   or (automatic and (archived.get(m) or {}).get('restored_at') is not None)), None)
            if blocked_member:
                result['skipped'].append({'key': key, 'reason': 'closure member held', 'blocked_by': blocked_member})
                continue
            try:
                with history.history_session_locks(settings, removed, 'host-prune', wait_seconds=0):
                    # Verify compact History copy matches live source BEFORE writing original.
                    bad = None
                    for member in removed:
                        ok, reason = history.verified(member, con=con, settings=settings, sources=sources,
                                                      require_export=False)
                        if not ok:
                            bad = (member, reason)
                            break
                    if bad is not None:
                        result['skipped'].append({'key': key, 'reason': bad[1], 'blocked_by': bad[0]})
                        continue
                    # Re-check closure freshness on the host right before writing the original.
                    if backend == 'antigravity':
                        fresh_card = trim.NeonTrim._neon_read_card(host, eid, health, wait=False)
                        if (history._neon_forgotten(fresh_card) is not None
                                or history._neon_live(fresh_card) or not history._neon_ended(fresh_card)):
                            result['skipped'].append({'key': key, 'reason': 'no longer closed-with-proof', 'blocked_by': key})
                            continue
                    else:
                        fresh_state = host.call('state', execution_id=eid, wait=False)
                        from claude_headless.settlement import owner_proved_gone
                        from oc_backend import seat_busy
                        if (fresh_state.get('archived') or seat_busy(fresh_state)
                                or not owner_proved_gone(fresh_state)):
                            result['skipped'].append({'key': key, 'reason': 'no longer closed on host', 'blocked_by': key})
                            continue
                    # The Room reference and host escalation gates are read again inside the closure lock.
                    fresh_references, reference_error = trim._reference_state(active_refs)
                    if reference_error:
                        result['skipped'].append({'key': key, 'reason': 'active session references unreadable: '
                                                  + reference_error, 'blocked_by': key})
                        continue
                    referenced = next((member for member in removed
                                       if member.removeprefix(backend + ':') in fresh_references), None)
                    if referenced:
                        result['skipped'].append({'key': key, 'reason': 'an active session reference',
                                                  'blocked_by': referenced})
                        continue
                    fresh_escalations, escalation_error = trim._escalation_state(host.call('health', wait=False))
                    if escalation_error:
                        result['skipped'].append({'key': key, 'reason': 'host escalation state unreadable: '
                                                  + escalation_error, 'blocked_by': key})
                        continue
                    escalated = next((member for member in removed
                                      if member.removeprefix(backend + ':') in fresh_escalations), None)
                    if escalated:
                        result['skipped'].append({'key': key, 'reason': 'an open escalation',
                                                  'blocked_by': escalated})
                        continue
                    # Write & SHA-256 read back full original before calling the host deleter.
                    try:
                        originals = trim._write_originals(con, settings, row, removed, sources=sources,
                                                          host=host, state_root=state_root)
                        result['originals'].extend(originals)
                    except trim.OriginalChanged as error:
                        result['skipped'].append({'key': key, 'reason': str(error), 'blocked_by': key})
                        continue
                    # Re-verify compact History right after full original publication.
                    bad = None
                    for member in removed:
                        ok, reason = history.verified(member, con=con, settings=settings, sources=sources,
                                                      require_export=False)
                        if not ok:
                            bad = (member, reason)
                            break
                    if bad is not None:
                        result['skipped'].append({'key': key, 'reason': bad[1], 'blocked_by': bad[0]})
                        continue
                    orig_by_key = {o['key']: o for o in originals}
                    action = {**row, '_ref': f'host-prune:{stamp}:{bucket}'}
                    answer = adapter.forget(action, orig_by_key.get(key))
                    refusal = next((r for r in answer.get('skipped', []) if r['id'] == eid), None)
                    if refusal:
                        result['skipped'].append({'key': key, 'reason': refusal['reason'],
                                                  'blocked_by': refusal.get('blocked_by') or key})
                    elif eid in answer.get('accepted', []):
                        processed += 1
                        result['admitted'].append(key)
                        admitted_rows.append((row, removed))
                    else:
                        result['skipped'].append({'key': key, 'reason': 'forget did not accept this id', 'blocked_by': key})
            except history.HistoryBusy as error:
                result['skipped'].append({'key': key, 'reason': str(error), 'blocked_by': key})
            except Exception as error:
                result['failures'].append({'key': key, 'reason': str(error)})
                result['skipped'].append({'key': key, 'reason': str(error), 'blocked_by': key})

        # Observe completion for admitted sessions (wait for host background worker if wait=True).
        if admitted_rows:
            if wait:
                deadline = time.monotonic() + max(60.0, len(admitted_rows) * 2.0)
                while time.monotonic() < deadline:
                    fhealth = (host.call('health', wait=False) or {}).get('forget') or {}
                    if (not fhealth or (fhealth.get('status') in ('idle', 'complete', 'failed')
                                        and not fhealth.get('queued') and not fhealth.get('current'))):
                        break
                    time.sleep(0.5)
            _observe_and_mark(con, settings, admitted_rows, adapters, result,
                              'forget accepted; completion observed next run')

        result['duration_seconds'] = time.monotonic() - started
        if result['failures']:
            result['state'] = 'partial'
        history.history_log('host-prune ' + history.compact({
            'state': result['state'], 'eligible': len(result['eligible']),
            'admitted': len(result['admitted']), 'deleted': len(result['deleted']),
            'pending': len(result['pending']), 'skipped': len(result['skipped']),
            'failures': len(result['failures']), 'counts_by_bucket': result['counts_by_bucket'],
            'originals_bytes': sum(o.get('bytes', 0) for o in result['originals']),
            'duration_seconds': round(result['duration_seconds'], 2),
        }), settings)
        return result
    finally:
        if owned and con is not None:
            con.close()
        locks.close()


# @beacon[
#   id=history-host-prune@run_after_capture,
#   slice_labels=opc-history,opc-host-store,opc-stores,
#   kind=ast,
#   comment=Non-blocking, bounded 15-minute host-retention pass invoked immediately after oc.sh history capture releases the capture lock: skips cleanly if maintenance lock is busy or tripwire is halted, caps per-tick work so capture stays well inside TimeoutStartSec, and never fails capture on a non-fatal prune skip.,
# ]
def run_after_capture(settings, *, max_sessions=CAPTURE_MAX_SESSIONS,
                      time_budget_seconds=CAPTURE_TIME_BUDGET_SECONDS):
    """Bounded, non-blocking 15-minute host-prune hook invoked after `history capture`."""
    try:
        res = prune_host(
            settings=settings,
            dry_run=False,
            automatic=True,
            wait=False,
            max_sessions=max_sessions,
            time_budget_seconds=time_budget_seconds,
            lock_wait_seconds=0,
        )
        return {
            'state': res['state'],
            'eligible': len(res['eligible']),
            'admitted': len(res['admitted']),
            'deleted': len(res['deleted']),
            'pending': len(res['pending']),
            'skipped': len(res['skipped']),
            'failures': len(res['failures']),
            'counts_by_bucket': res['counts_by_bucket'],
            'duration_seconds': round(res['duration_seconds'], 2),
            **({'reason': res['reason']} if res.get('reason') else {}),
        }
    except history.HistoryBusy as busy:
        return {'state': 'skipped', 'reason': str(busy)}
    except Exception as error:
        history.history_log(f'host-prune after capture failed: {type(error).__name__}: {error}', settings)
        return {'state': 'error', 'reason': f'{type(error).__name__}: {str(error)[:160]}'}
