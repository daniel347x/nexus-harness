#!/usr/bin/env python3
"""Read-only archive measurement and retained-store census.

Only write_result publishes/retains its own measurement JSON. No source cleanup,
refresh, checkpoint, host call or network operation belongs to this module.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import resource
import secrets
import sqlite3
import stat
import statistics
import subprocess
import sys
import time

# Also on the real CLI: imported owners must not leave bytecode in their checkout.
sys.dont_write_bytecode = True
from engine.room import Room
from engine.store import StoreError, default_path as default_engine_path
import manager_session_ids
from nexus_adapter import NexusAdapterError, read_manifest_snapshot
import oc_archive_inventory
import oc_history_settings
from sqlite_errors import is_sqlite_notadb

RESULT_SCHEMA = 'oc-archive-measure'
RESULT_VERSION = 1
# The Cartographer SOURCE MAPS container, not a single repository's mapped root.
SOURCE_MAPS_ROOT = '700eb498-1fdb-392a-b6fc-8498be854db7'
# oc_common.MANAGER_SESSIONS_DOCK; copying avoids its console reconfiguration.
MANAGER_SESSIONS_DOCK = 'adee3c89-5cf4-4c77-8887-a7c08b28f5cf'
# oc_archive_cut.SCRY_DIR; do not import its Workflowy client/planner to stat files.
SCRY_DIR = Path('/mnt/c/tmp')
CLAUDE_TASK_OUTPUT_ROOT = Path('/tmp/claude-1000')
OPENCODE_NATIVE_DIR_REL = Path('.local/share/opencode')
OPENCODE_DB_NAME = 'opencode.db'
UTC = timezone.utc
RESULT_RE = re.compile(r'^measure-\d{8}T\d{6}\.\d{6}Z\.json$')
LOG_RE = re.compile(r'^workflowy-mcp-server-(\d+)\.log$')
TIME_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]')
SYNC_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] .*?\[CACHE_SYNC\] (.*)$')
START_RE = re.compile(r'^Starting /nodes-export cache refresh \(reasons=(.*)\)$')

# Declared kept table inventories (read through dbstat + direct COUNT(*), zero catalog-table probing).
# Exact-table modules (`state`, `engine`, `seats`, `warm`) plus `<module>_`-prefixed modules (`store.py` ownership).
_ENGINE_PREFIXED_TABLES: dict[str, tuple[str, ...]] = {
    'alloc': (
        'program_policy', 'look_state', 'queue', 'holds', 'hold_blockers',
        'spikes', 'spike_programs', 'spike_families', 'ladders', 'ladder_rungs',
        'directives', 'directive_seats', 'actuations', 'price_runs', 'price_cells',
        'artifacts', 'notices',
    ),
    # desk (excluding retired desk_deliveries)
    'desk': (
        'counters', 'modes', 'runs', 'run_items', 'rulings', 'ruling_bodies',
        'ruling_notes', 'ruling_evidence', 'ruling_fates', 'import_errors',
        'seq_log', 'proxy_rounds', 'proxy_answers',
    ),
    'mark': ('meta', 'marks', 'tag_defs', 'notes', 'note_parts', 'views', 'history'),
    # prog (kept records, boom, cards, reports)
    'prog': (
        'meta', 'records',
        'boom_meta', 'boom_programs', 'boom_aliases', 'boom_runs',
        'boom_accounts', 'boom_operations', 'boom_waiters', 'boom_reclaim',
        'cards_meta', 'cards', 'owed', 'owed_owners',
        'reports', 'report_links', 'report_briefs',
    ),
    'relay': (
        'meta', 'series', 'standing_lines', 'pieces', 'legs', 'leg_attempts',
        'unstarted_legs', 'leg_handups', 'leg_refs', 'evaluations',
        'piece_check_phases', 'piece_checks', 'audits', 'work_order_items',
        'test_runs', 'acceptance_recordings', 'series_orders',
    ),
}
ENGINE_DECLARED_TABLES: tuple[str, ...] = (
    'programs', 'sessions', 'messages', 'cutover', 'engine_schema',
    'seats_fork_reports', 'seats_fork_programs', 'warm_bases',
    *(f'{prefix}_{suffix}' for prefix, suffixes in _ENGINE_PREFIXED_TABLES.items() for suffix in suffixes),
)
ARCHIVE_DECLARED_TABLES: tuple[str, ...] = ('sessions', 'bodies', 'session_turns', 'facts', 'units')
ARCHIVE_BACKENDS: tuple[str, ...] = ('claude', 'opencode', 'antigravity')
HOST_DECLARED_TABLES: tuple[str, ...] = ('restart_operations', 'restart_drained_streams', 'quota_frames')

METHODS = {
    'cache': 'Manifest-named base snapshot parsed once and classified by iterative parent ancestry using locked Room.programs(include_sealed=True, live=False) + leading_ap; journals are stat-only, not replayed.',
    'downloads': 'Daemon local log start-to-first-end refresh cycles include joins, waits, publication and result sending, not standalone HTTP downloads.',
    'archive': 'Stat-only admission of immediate non-hidden regular JSON files, with all other regular files counted recursively.',
    'watch': 'Recursive regular-file lstat totals without symlink following for 23 fixed locations (including archive daily/carry/cuts.jsonl/measure); totals sum top-level rows, excluding subsets marked included_in.',
    'trimming': 'Read-only WAL-aware SQLite page/freelist and dbstat per-table measurements for engine.sqlite3, archive.sqlite3 (claude/opencode/antigravity), and remaining host.sqlite3 tables, plus recursive lstat sizes of the Claude, OpenCode, and Antigravity native stores.',
}


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def iso(value):
    return value.astimezone(UTC).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def short(value, limit=300):
    return ' '.join(str(value).split())[:limit]


def section(name, source, **values):
    return {'status': 'ok', 'method': {'id': name + ('.v2' if name == 'watch' else '.v1'),
                                       'text': METHODS[name]},
            'source': source, 'detail': None, **values}


class SourceError(Exception):
    def __init__(self, status, detail):
        self.status, self.detail = status, short(detail)
        super().__init__(self.detail)


# nexus_adapter's coded refusals map onto the measure result's own status vocabulary; a code this table does not
# name is an unexpected format, never a silently measured one.
ERROR_STATUS = {'missing': 'missing', 'unreadable': 'unreadable', 'malformed': 'malformed',
                'manifest_advanced': 'changed_during_read', 'epoch_mismatch': 'changed_during_read'}


def read_json(path):
    try:
        with Path(path).open(encoding='utf-8') as stream:
            return json.load(stream)
    except FileNotFoundError as error:
        raise SourceError('missing', error) from error
    except OSError as error:
        raise SourceError('unreadable', error) from error
    except (ValueError, UnicodeError) as error:
        raise SourceError('malformed', error) from error


def local_path(value):
    """oc_archive_cut.ScryArtifacts.local_path, without importing the cut service."""
    windows = PureWindowsPath(str(value))
    path = (Path('/mnt', windows.drive[0].lower(), *windows.parts[1:])
            if re.fullmatch(r'[a-zA-Z]:', windows.drive) else Path(str(value)))
    return Path(os.path.abspath(path))


def runtime_path():
    """The daemon runtime folder; nexus_adapter delegates to workflowy_endpoint.state_dir."""
    import nexus_adapter
    return nexus_adapter.runtime_path()


def walk_files(paths, *, accept=None, exclude=None, child_bytes=None):
    """Iterative lstat/scandir walk; no symlink roots, files or directories followed.

    Return observed totals, existence and failures. A vanished target contributes
    nothing; an unreadable subtree never masquerades as a measured whole.
    Scandir's no-follow type bits avoid statting every directory; regular files
    still use lstat-equivalent stat(follow_symlinks=False), once per file.
    """
    total, files, newest, exists, observed, errors = 0, 0, None, False, False, []
    stack = list(paths)
    while stack:
        target = stack.pop()
        entry = target if hasattr(target, 'path') else None
        path = Path(entry.path) if entry is not None else Path(target)
        if exclude and exclude(path):
            continue
        child = None
        if child_bytes is not None:
            root, tally = child_bytes
            relative = path.relative_to(root).parts
            if relative:
                child = relative[0]
                tally.setdefault(child, 0)
        try:
            if entry is not None:
                if entry.is_symlink():
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                info = None if is_dir else entry.stat(follow_symlinks=False)
            else:
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    continue
                is_dir = stat.S_ISDIR(info.st_mode)
            exists = True
            if is_dir:
                with os.scandir(path) as entries:
                    children = list(entries)
                observed = True
                stack.extend(children)
            elif stat.S_ISREG(info.st_mode) and (accept is None or accept(path)):
                observed = True
                total += info.st_size
                if child is not None:
                    tally[child] += info.st_size
                files += 1
                newest = info.st_mtime if newest is None else max(newest, info.st_mtime)
        except FileNotFoundError:
            continue
        except OSError as error:
            if len(errors) < 3:
                errors.append(short(error))
    status = ('partial' if observed else 'unreadable') if errors else ('ok' if exists else 'missing')
    known = status in ('ok', 'partial')
    return {'status': status, 'detail': short('; '.join(errors)) if errors else
            (None if exists else 'No matching path exists'),
            'bytes': total if known else None, 'files': files if known else None,
            'newest_mtime': newest if known else None}


def real_directory(path):
    try:
        return stat.S_ISDIR(Path(path).lstat().st_mode)
    except FileNotFoundError:
        return False


def selected_paths(base, predicate, *, nofollow=False):
    try:
        if nofollow and not real_directory(base):
            return []
        with os.scandir(base) as entries:
            return [Path(entry.path) for entry in entries if predicate(entry.name)]
    except FileNotFoundError:
        return []
    except OSError as error:
        raise SourceError('unreadable', error) from error


def _room_program_cores(room=None):
    """Read uppercase AP cores of all programs from locked Room.programs(include_sealed=True, live=False).

    Returns ``(set_of_cores, None)`` on success or ``(None, error_detail)`` on any Room/store failure.
    Never falls back to Workflowy tag scraping.
    """
    opened = None
    try:
        active = room
        if active is None:
            opened = Room.open()
            active = opened
        cores = set()
        cursor = None
        seen_cursors = set()
        while True:
            ans = active.programs(include_sealed=True, live=False, cursor=cursor)
            if not isinstance(ans, dict) or not ans.get('ok'):
                code = ans.get('code') if isinstance(ans, dict) else 'invalid_response'
                msg = ans.get('message') if isinstance(ans, dict) else f'unexpected Room answer: {type(ans).__name__}'
                return None, f'Room programs ({code}): {short(msg)}'
            items = ans.get('items')
            if not isinstance(items, list):
                return None, f'Room programs: non-list items ({type(items).__name__})'
            for item in items:
                pid = item.get('id') if isinstance(item, dict) else None
                match = oc_archive_inventory.leading_ap(pid) if isinstance(pid, str) else None
                if match is None:
                    return None, f'Room programs: malformed program id {pid!r}'
                cores.add(match.group(1).upper())
            if not ans.get('has_more'):
                break
            next_cursor = ans.get('next_cursor')
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                return None, f'Room programs: invalid or repeating cursor {next_cursor!r}'
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return cores, None
    except (OSError, sqlite3.Error, StoreError, ValueError, RuntimeError) as error:
        return None, f'Room programs: {short(error)}'
    finally:
        if opened is not None:
            opened.store.close()


# @beacon[
#   id=oc-archive@measure_cache,
#   slice_labels=opc-workflowy-size,opc-archive,
#   kind=ast,
#   comment=Read the coherence manifest's base snapshot and classify compact record bytes using locked Room.programs(include_sealed=True, live=False) matched by oc_archive_inventory.leading_ap (zero Workflowy tag scraping). Room errors degrade visibly to partial with unknown program/session/static totals while include_nodes=True still returns epoch-checked node_records for oc_wfsize.,
# ]
def measure_cache(runtime, *, include_nodes=False, room=None):
    """Measure the manifest-named snapshot; include_nodes lends its parsed records to local text-size readers.

    Programs are identified strictly from locked ``Room.programs(include_sealed=True, live=False)``
    matched against each node's leading AP handle via ``oc_archive_inventory.leading_ap``. A Room
    failure is reported visibly as ``partial`` with unknown program/session/static breakdowns while
    still returning epoch-checked ``node_records`` when ``include_nodes=True``.
    """
    root = runtime / 'cartographer_jobs/.coherence' if runtime else None
    result = section('cache', {'coherence': str(root) if root else None},
        file_bytes=None, nodes=None, epoch_number=None, snapshot_timestamp=None,
        manifest_updated_at=None, journal={'files': None, 'bytes': None},
        kinds={kind: {'nodes': None, 'record_bytes': None, **({'roots': None} if kind == 'programs' else {})}
               for kind in ('programs', 'manager_sessions', 'maps', 'static')},
        record_bytes_total=None, unreachable_nodes=None, kinds_detail=None,
        largest={'programs': [], 'top_level': [], 'manager_sessions': []})
    try:
        if root is None:
            raise SourceError('missing', 'Daemon runtime not provided')
        try:
            manifest, snap = read_manifest_snapshot(runtime, require_single_account=True)
        except NexusAdapterError as error:
            raise SourceError(ERROR_STATUS.get(error.code, 'unexpected_format'), error) from error
        result['source']['manifest'] = str(manifest.manifest_path)
        snapshot_path = snap.source_path or manifest.snapshot_path
        result['source']['snapshot'] = str(snapshot_path)
        nodes = snap.nodes
        if any(not isinstance(n, dict) or not isinstance(n.get('id'), str)
               or not isinstance(n.get('name', ''), str) or not isinstance(n.get('parent_id'), (str, type(None)))
               for n in nodes):
            raise SourceError('unexpected_format', 'Expected nodes list of id/name/parent records')
        rows = {n['id']: n for n in nodes}
        if len(rows) != len(nodes):
            raise SourceError('unexpected_format', 'Duplicate node ids')
        try:
            info = snapshot_path.stat()
        except OSError as error:
            raise SourceError('unreadable', error) from error
        if snap.epoch_number != manifest.epoch_number:
            raise SourceError('changed_during_read', 'Snapshot and manifest epoch_number differ')
        try:
            sizes = {key: len(compact(row).encode('utf-8')) for key, row in rows.items()}
        except (ValueError, UnicodeError) as error:
            raise SourceError('unexpected_format', 'Node record cannot be represented as compact UTF-8 JSON: ' + str(error)) from error

        parents = {key: row.get('parent_id') for key, row in rows.items()}
        children = defaultdict(list)
        roots = []
        for key, parent in parents.items():
            (children[parent] if parent in rows else roots).append(key)

        node_ap = {}
        for key, row in rows.items():
            match = oc_archive_inventory.leading_ap(row.get('name', ''))
            if match is not None:
                node_ap[key] = match.group(1).upper()

        program_cores, room_error = _room_program_cores(room=room)

        kinds, unreachable, order = {}, set(), []
        # Every chain is visited once. Cycles and all descendants depending on
        # them are unreachable, even when their own title/AP matches a container.
        for key in rows:
            chain, active, current = [], set(), key
            while current in rows and current not in kinds and current not in active:
                chain.append(current)
                active.add(current)
                current = parents[current]
            broken = current in active or current in unreachable
            for item in reversed(chain):
                if broken:
                    kinds[item] = 'static' if program_cores is not None else 'unknown'
                    unreachable.add(item)
                elif program_cores is not None:
                    kinds[item] = ('programs' if node_ap.get(item) in program_cores else
                                   'maps' if item == SOURCE_MAPS_ROOT else
                                   'manager_sessions' if item == MANAGER_SESSIONS_DOCK else
                                   kinds.get(parents[item], 'static'))
                else:
                    kinds[item] = ('maps' if item == SOURCE_MAPS_ROOT else
                                   'maps' if kinds.get(parents[item]) == 'maps' else
                                   'unknown')
                order.append(item)

        totals = {key: [1, sizes[key]] for key in rows}
        for key in reversed(order):
            parent = parents[key]
            if key not in unreachable and parent in rows:
                totals[parent][0] += totals[key][0]
                totals[parent][1] += totals[key][1]

        def largest(keys, limit, values=totals):
            answer = []
            for key in sorted(keys, key=lambda k: (-values[k][1], k))[:limit]:
                name = rows[key].get('name', '')
                ap = oc_archive_inventory.leading_ap(name)
                answer.append({'uuid8': key[:8], 'ap_id': ap.group(1) if ap else None,
                               'name': short(name, 80), 'nodes': values[key][0], 'record_bytes': values[key][1]})
            return answer

        top_level_keys = children[roots[0]] if len(roots) == 1 else roots
        if program_cores is not None:
            no_program = {key: [int(kinds[key] != 'programs'), sizes[key] if kinds[key] != 'programs' else 0]
                          for key in rows}
            for key in reversed(order):
                parent = parents[key]
                if key not in unreachable and parent in rows:
                    no_program[parent][0] += no_program[key][0]
                    no_program[parent][1] += no_program[key][1]
            programs = [key for key in rows if key not in unreachable and node_ap.get(key) in program_cores]
            kind_totals = {kind: {'nodes': 0, 'record_bytes': 0} for kind in result['kinds']}
            for key, kind in kinds.items():
                kind_totals[kind]['nodes'] += 1
                kind_totals[kind]['record_bytes'] += sizes[key]
            kind_totals['programs']['roots'] = len(programs)
            manager_session_keys = [
                key for key in children[MANAGER_SESSIONS_DOCK]
                if manager_session_ids.extract_from_dock_name(oc_archive_inventory.title(rows[key])) is not None
            ]
            largest_map = {
                'programs': largest(programs, 10),
                'top_level': largest(top_level_keys, 10),
                'manager_sessions': largest(manager_session_keys, 5, no_program),
            }
        else:
            maps_nodes = sum(1 for kind in kinds.values() if kind == 'maps')
            maps_bytes = sum(sizes[key] for key, kind in kinds.items() if kind == 'maps')
            kind_totals = {
                'programs': {'nodes': None, 'record_bytes': None, 'roots': None},
                'manager_sessions': {'nodes': None, 'record_bytes': None},
                'maps': {'nodes': maps_nodes, 'record_bytes': maps_bytes},
                'static': {'nodes': None, 'record_bytes': None},
            }
            largest_map = {
                'programs': [],
                'top_level': largest(top_level_keys, 10),
                'manager_sessions': [],
            }

        journal = walk_files([manifest.manifest_path.parent / 'journal'])
        missing = [name for name, key in (('Manager Sessions', MANAGER_SESSIONS_DOCK), ('SOURCE MAPS', SOURCE_MAPS_ROOT)) if key not in rows]
        details = []
        if room_error:
            details.append(room_error)
        if missing:
            details.append('Absent container: ' + ', '.join(missing))
        if journal['status'] not in ('ok', 'missing'):
            details.append('Journal stat: ' + str(journal['detail']))
        result.update(file_bytes=snap.file_bytes if snap.file_bytes is not None else info.st_size, nodes=len(nodes),
                      epoch_number=snap.epoch_number,
                      snapshot_timestamp=snap.snapshot_timestamp, manifest_updated_at=manifest.updated_at,
                      journal={'files': 0 if journal['status'] == 'missing' else journal['files'],
                               'bytes': 0 if journal['status'] == 'missing' else journal['bytes']},
                      kinds=kind_totals, record_bytes_total=sum(sizes.values()), unreachable_nodes=len(unreachable),
                      kinds_detail=short('; '.join(details)) if details else None,
                      largest=largest_map)
        if details:
            result.update(status='partial', detail=short('; '.join(details)))
        result['source'].update(snapshot_mtime=info.st_mtime, observed_at=iso(datetime.now(UTC)))
        if include_nodes:
            result['node_records'] = nodes
    except SourceError as error:
        result.update(status=error.status, detail=error.detail)
    except OSError as error:
        result.update(status='unreadable', detail=short(error))
    return result


def reason_key(text):
    text = re.sub(r'carto-refresh-folder-[0-9a-fA-F]+', '‹job›', text)
    return re.sub(r'\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b', '‹id›', text)


def reason_counts(counter):
    ordered = sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    result = dict(ordered[:8])
    if len(ordered) > 8:
        result['other'] = result.get('other', 0) + sum(value for _, value in ordered[8:])
    return result


def measure_downloads(runtime, now):
    folder = runtime / 'logs' if runtime else None
    start_window = now - timedelta(hours=24)
    result = section('downloads', {'folder': str(folder) if folder else None},
        window={'from': iso(start_window), 'to': iso(now), 'hours': 24},
        count=None, timed=None, failed=None, unended=None, zone_transition=None,
        seconds={key: None for key in ('min', 'p50', 'max', 'last')},
        by_reason={}, timed_by_reason={}, per_utc_day=[],
        evidence={'files': None, 'lines': None, 'cache_sync_lines': None, 'oldest_line_at': None,
                  'newest_line_at': None, 'newest_file': None, 'daemon_pid': None})
    try:
        if folder is None:
            raise SourceError('missing', 'Daemon runtime not found')
        paths = selected_paths(folder, lambda name: LOG_RE.fullmatch(name))
        stamped, errors = [], []
        for path in paths:
            try:
                stamped.append((path.stat().st_mtime, path))
            except FileNotFoundError:
                continue
            except OSError as error:
                errors.append(short(error))
        stamped.sort(key=lambda item: (item[0], str(item[1])))
        if not stamped:
            raise SourceError('unreadable' if errors else 'missing', '; '.join(errors) or 'No matching daemon logs')
        evidence = {'files': len(stamped), 'lines': 0, 'cache_sync_lines': 0, 'oldest_line_at': None,
                    'newest_line_at': None, 'newest_file': str(stamped[-1][1]),
                    'daemon_pid': int(LOG_RE.fullmatch(stamped[-1][1].name)[1])}
        cycles, oldest, newest, scheduled, readable, changed_format = [], None, None, False, 0, False
        for _, path in stamped:
            pending = None
            file_lines, timestamped = 0, 0
            try:
                with path.open(encoding='utf-8', errors='replace') as stream:
                    for line in stream:
                        if not line.endswith('\n'):
                            continue
                        evidence['lines'] += 1
                        file_lines += 1
                        prefix = TIME_RE.match(line)
                        if not prefix:
                            continue
                        try:
                            local = datetime.strptime(prefix[1], '%Y-%m-%d %H:%M:%S').astimezone()
                        except ValueError:
                            continue
                        when = local.astimezone(UTC)
                        timestamped += 1
                        oldest = when if oldest is None else min(oldest, when)
                        newest = when if newest is None else max(newest, when)
                        match = SYNC_RE.match(line)
                        if not match:
                            continue
                        evidence['cache_sync_lines'] += 1
                        text = match[2]
                        begin = START_RE.fullmatch(text)
                        if begin:
                            if pending:
                                cycles.append(pending)
                            pending = {'at': when, 'offset': local.utcoffset(), 'reason': reason_key(begin[1]),
                                       'seconds': None, 'failed': False, 'unended': True, 'zone_transition': False}
                        elif text.startswith('Scheduled /nodes-export cache refresh') and start_window <= when <= now:
                            scheduled = True
                        elif pending and text.startswith(('Re-queueing /nodes-export cache refresh',
                                '/nodes-export cache refresh quiescent; continuing', '/nodes-export cache refresh failed')):
                            pending.update(failed=text.startswith('/nodes-export cache refresh failed'), unended=False,
                                           zone_transition=local.utcoffset() != pending['offset'])
                            if not pending['zone_transition']:
                                pending['seconds'] = (when - pending['at']).total_seconds()
                            cycles.append(pending)
                            pending = None
                readable += 1
                changed_format |= bool(file_lines and not timestamped)
            except OSError as error:
                errors.append(short(error))
            if pending:
                cycles.append(pending)
        if not readable:
            raise SourceError('unreadable', '; '.join(errors))
        window = [cycle for cycle in cycles if start_window <= cycle['at'] <= now]
        timed = [cycle for cycle in window if cycle['seconds'] is not None]
        durations = [cycle['seconds'] for cycle in sorted(timed, key=lambda c: c['at'])]
        days = []
        if oldest:
            day = max(oldest.date() + timedelta(days=1), now.date() - timedelta(days=14))
            while day < now.date():
                values = [c for c in cycles if c['at'].date() == day]
                times = [c['seconds'] for c in values if c['seconds'] is not None]
                days.append({'day': day.isoformat(), 'count': len(values), 'timed': len(times),
                             'p50_seconds': statistics.median(times) if times else None})
                day += timedelta(days=1)
        evidence.update(oldest_line_at=iso(oldest) if oldest else None, newest_line_at=iso(newest) if newest else None)
        result['evidence'] = evidence
        if changed_format or (scheduled and not window):
            raise SourceError('unexpected_format', 'Log lines lack timestamps or scheduled refresh has no Starting marker in window')
        result.update(count=len(window), timed=len(timed), failed=sum(c['failed'] for c in window),
                      unended=sum(c['unended'] for c in window), zone_transition=sum(c['zone_transition'] for c in window),
                      seconds={'min': min(durations) if durations else None,
                               'p50': statistics.median(durations) if durations else None,
                               'max': max(durations) if durations else None, 'last': durations[-1] if durations else None},
                      by_reason=reason_counts(Counter(c['reason'] for c in window)),
                      timed_by_reason=reason_counts(Counter(c['reason'] for c in timed)), per_utc_day=days)
        if errors:
            result.update(status='partial', detail=short('; '.join(errors)))
    except SourceError as error:
        result.update(status=error.status, detail=error.detail)
        if error.status not in ('ok', 'partial'):
            for key in ('files', 'lines', 'cache_sync_lines', 'daemon_pid'):
                result['evidence'][key] = None
    return result


def measure_archive(runtime):
    config = runtime / 'archive_folder.json' if runtime else None
    result = section('archive', {'config': str(config) if config else None}, folder=None,
                     files=None, bytes=None, newest_mtime=None, other_files=None, other_bytes=None,
                     memory={'status': 'not_observed', 'detail': 'The daemon is a Windows process; no Windows memory program is started.',
                             'estimate_bytes': None,
                             'estimate_method': "2.8 × archive bytes: R2's measured resident ratio [ap:4MWMXX], 2026-11-04; an estimate, not a measurement"})
    try:
        if config is None:
            raise SourceError('missing', 'Daemon runtime not found')
        value = read_json(config)
        if not isinstance(value, dict) or not isinstance(value.get('archive_folder'), str):
            raise SourceError('unexpected_format', 'archive_folder must be a string')
        folder = local_path(value['archive_folder'])
        result['folder'] = result['source']['folder'] = str(folder)
        # Match archive_store's entry.is_file()/stat admission, including regular
        # file symlinks; watch alone has the stricter lstat/no-follow method.
        primary, admitted = {'files': 0, 'bytes': 0, 'newest_mtime': None}, set()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.startswith('.') or not entry.name.lower().endswith('.json'):
                        continue
                    path = Path(entry.path)
                    try:
                        info = path.stat()
                    except FileNotFoundError:
                        continue
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    admitted.add(path)
                    primary['files'] += 1
                    primary['bytes'] += info.st_size
                    primary['newest_mtime'] = info.st_mtime if primary['newest_mtime'] is None else max(primary['newest_mtime'], info.st_mtime)
        except FileNotFoundError as error:
            raise SourceError('missing', error) from error
        except OSError as error:
            raise SourceError('unreadable', error) from error
        other = walk_files([folder], accept=lambda path: path not in admitted)
        if other['status'] != 'ok':
            raise SourceError('unreadable', other['detail'])
        result.update(files=primary['files'], bytes=primary['bytes'], newest_mtime=primary['newest_mtime'],
                      other_files=other['files'], other_bytes=other['bytes'])
        result['memory']['estimate_bytes'] = round(2.8 * primary['bytes'])
    except SourceError as error:
        result.update(status=error.status, detail=error.detail)
    return result


def opencode_native_paths(home=None) -> tuple[Path, Path]:
    """Return OpenCode's native store root and DB path under home (stat-only; never opened)."""
    root = (Path(home) if home is not None else Path.home()) / OPENCODE_NATIVE_DIR_REL
    return root, root / OPENCODE_DB_NAME


def owner_paths(home=None):
    # These modules define paths at import, but start no owner/service or writer.
    from claude_headless import host
    _, opencode_db = opencode_native_paths(home)
    return Path(host.STATE_ROOT), opencode_db


def measure_watch(settings, runtime, owners, *, home=None):
    host, db = owners
    home_dir = Path(home) if home is not None else Path.home()
    state = home_dir / '.local/state/opencode-companion'
    history, measure_dir = Path(settings.archive_path), Path(settings.measure_dir)
    entries, covered, timings = [], set(), {}

    def add(name, owner, paths, *, descriptions=None, accept=None, exclude=None, child_bytes=None, **extra):
        started = time.monotonic()
        row = {'name': name, 'owner': owner, 'paths': descriptions or [str(p) for p in paths],
               **walk_files(paths, accept=accept, exclude=exclude, child_bytes=child_bytes), **extra}
        entries.append(row)
        covered.update(Path(p) for p in paths)
        timings[name] = round(time.monotonic() - started, 6)
        return row

    def selected(name, owner, base, selector, predicate):
        started = time.monotonic()
        try:
            row = add(name, owner, selected_paths(base, predicate, nofollow=True), descriptions=[str(base) + '/' + selector])
            timings[name] = round(time.monotonic() - started, 6)
            return row
        except SourceError as error:
            row = {'name': name, 'owner': owner, 'paths': [str(base) + '/' + selector],
                   'status': error.status, 'detail': error.detail, 'bytes': None, 'files': None, 'newest_mtime': None}
            entries.append(row)
            return row

    selected('history_log', 'DiagnosticLog (diagnostics only)', history.parent,
             'history.log and history.log.[1-9][0-9]*', lambda n: n == 'history.log' or re.fullmatch(r'history\.log\.[1-9][0-9]*', n))
    selected('trim_plans', 'oc_history.write_trim_plan', history.parent,
             r'^prune-plan-\d{8}T\d{6}\.\d{6}Z\.json$', lambda n: re.fullmatch(r'prune-plan-\d{8}T\d{6}\.\d{6}Z\.json', n))
    add('history_db', 'oc_history.open_archive', [history, Path(str(history) + '-wal'), Path(str(history) + '-shm')])
    add('history_backups', 'oc_history exports/full originals', [Path(settings.export_dir)])
    selected('cut_scry', 'oc_archive_cut.ScryArtifacts', Path(SCRY_DIR), 'oc-archive-cut-*', lambda n: n.startswith('oc-archive-cut-'))

    # Runtime not found is data, not an invented fallback path to walk.
    def runtime_row(name, owner, relative, selector=None):
        if runtime is None:
            row = {'name': name, 'owner': owner, 'paths': ['<runtime>/' + relative + (('/' + selector) if selector else '')],
                   'status': 'missing', 'detail': 'Daemon runtime not found', 'bytes': None, 'files': None, 'newest_mtime': None}
            entries.append(row)
            return row
        if selector:
            return selected(name, owner, runtime / relative, selector, lambda n: n.endswith('_nodes_export_snapshot.json'))
        return add(name, owner, [runtime / relative])

    runtime_row('nexus_backups', 'NEXUS node.scry', 'nexus_backups')
    runtime_row('cache_snapshots', 'NEXUS snapshot store', 'nodes_export_cache', '*_nodes_export_snapshot.json')
    runtime_row('daemon_logs', 'NEXUS daemon logger', 'logs')
    row = add('host_store', 'claude_headless.host.STATE_ROOT', [host])
    row['parts'] = {name: walk_files([host / name]) for name in ('host.sqlite3', 'host.sqlite3-wal')}
    add('claude_projects', 'Claude Code native transcripts/tool-results', [home_dir / '.claude/projects'])
    row = add('opencode_db', 'OpenCode native store', [db, Path(str(db) + '-wal'), Path(str(db) + '-shm')])
    row['parts'] = {suffix or 'main': walk_files([Path(str(db) + suffix)]) for suffix in ('', '-wal', '-shm')}
    add('opencode_tool_output', 'OpenCode tool-output', [db.parent / 'tool-output'])
    # proxy/stream_observation.py: usage_dir default, not a second usage writer.
    from usage_db_sources import tap_files
    add('openai_usage_log', 'proxy.stream_observation usage_dir default', tap_files(state))
    add('archive_daily', 'oc_archive_daily', [state / 'archive/daily'])
    add('archive_carry', 'oc_carry_forward', [state / 'archive/carry'])
    add('archive_cuts_ledger', 'oc_archive_cut ledger', [state / 'archive/cuts.jsonl'])
    add('measure_results', 'oc_archive.write_result', [measure_dir])
    # Lexical containment is enough for a no-follow walk. Do not construct every
    # path's ancestors once per excluded root (or rescan for largest children).
    excluded = {os.path.abspath(p) for p in covered}
    prefixes = tuple(root.rstrip(os.sep) + os.sep for root in excluded)

    def is_covered(path):
        value = os.path.abspath(path)
        return value in excluded or value.startswith(prefixes)

    uncovered = {}
    row = add('companion_state_other', 'existing companion state owners', [state],
              descriptions=[str(state) + ' minus covered watch paths inside it'],
              exclude=is_covered, child_bytes=(state, uncovered))
    row['largest_uncovered'] = [{'name': name, 'bytes': size}
        for name, size in sorted(uncovered.items(), key=lambda v: (-v[1], v[0]))[:3]]
    runtime_row('daemon_invocations', 'NEXUS invocation records', 'cartographer_jobs/.invocations')
    runtime_row('daemon_generic_jobs', 'NEXUS generic jobs', 'cartographer_jobs/.generic-jobs')
    env_root = home_dir / '.claude/session-env'
    row = add('claude_session_env', 'Claude Code session environment', [env_root], directories=None, empty_directories=None)
    if row['status'] in ('ok', 'partial'):
        dirs, empty = 0, 0
        try:
            with os.scandir(env_root) as children:
                for child in children:
                    try:
                        if child.is_dir(follow_symlinks=False):
                            dirs += 1
                            with os.scandir(child.path) as items:
                                empty += next(items, None) is None
                    except FileNotFoundError:
                        continue
            row.update(directories=dirs, empty_directories=empty)
        except OSError as error:
            row.update(status='partial', detail=short(error))
    add('claude_task_outputs', 'Claude Code task output', [CLAUDE_TASK_OUTPUT_ROOT],
        descriptions=[str(CLAUDE_TASK_OUTPUT_ROOT), 'recursive regular basenames ending .output only'],
        accept=lambda p: p.name.endswith('.output'))
    projects = home_dir / '.claude/projects'
    # Match exactly projects/<cwd>/<id>/tool-results; do not follow symlink dirs.
    tool_paths, tool_error = [], None
    try:
        if not real_directory(projects):
            raise FileNotFoundError(str(projects))
        with os.scandir(projects) as cwds:
            for cwd in cwds:
                if not cwd.is_dir(follow_symlinks=False):
                    continue
                try:
                    with os.scandir(cwd.path) as sessions:
                        for session_dir in sessions:
                            if session_dir.is_dir(follow_symlinks=False):
                                candidate = Path(session_dir.path) / 'tool-results'
                                if real_directory(candidate):
                                    tool_paths.append(candidate)
                except FileNotFoundError:
                    continue
    except FileNotFoundError:
        pass
    except OSError as error:
        tool_error = short(error)
    row = add('claude_tool_results', 'Claude Code tool-result artifacts', tool_paths,
              descriptions=[str(projects) + '/<cwd>/<id>/tool-results/ (recursive regular files)'], included_in='claude_projects')
    if tool_error:
        row.update(status='partial' if row['bytes'] is not None else 'unreadable', detail=tool_error)
    top_level = [row for row in entries if not row.get('included_in')]
    known = [row for row in top_level if row['bytes'] is not None]
    biggest = max(known, key=lambda row: row['bytes']) if known else None
    complete = all(row['status'] == 'ok' for row in top_level)
    observed_bytes = sum(r['bytes'] for r in known) if known else None
    return section('watch', {'observed_at': iso(datetime.now(UTC)), 'row_seconds': timings},
                   status='partial' if any(r['status'] != 'ok' for r in entries) else 'ok',
                   detail='Some watch locations could not be measured' if any(r['status'] != 'ok' for r in entries) else None,
                   entries=entries, total_bytes=observed_bytes if complete else None,
                   observed_bytes=observed_bytes,
                   largest={'name': biggest['name'], 'bytes': biggest['bytes']} if complete and biggest else {'name': None, 'bytes': None})


def read_db_part(path, query, defaults):
    """Open one SQLite store read-only (WAL-aware, with explicit main-file-only fallback) and run query(con)."""
    result = section('trimming', {'path': str(path), 'observed_at': iso(datetime.now(UTC))},
                     path=str(path), main_file_only=False, wal_bytes=None, **defaults)
    con, opened, fallback_error = None, False, None
    try:
        try:
            path.stat()
        except FileNotFoundError as error:
            raise SourceError('missing', error) from error
        try:
            wal_bytes = Path(str(path) + '-wal').stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        try:
            con = sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, isolation_level=None)
            con.execute('BEGIN')
            con.execute('PRAGMA schema_version').fetchone()  # force the WAL-aware open before queries
        except (OSError, sqlite3.OperationalError) as error:
            if con:
                con.close()
                con = None
            if is_sqlite_notadb(error):
                raise SourceError('malformed', error) from error
            fallback_error = short(error)
            result['main_file_only'] = True
            con = sqlite3.connect(path.absolute().as_uri() + '?mode=ro&immutable=1', uri=True, isolation_level=None)
            con.execute('BEGIN')
            con.execute('PRAGMA schema_version').fetchone()
        opened = True
        values = query(con)
        result.update(values, wal_bytes=wal_bytes)
        if fallback_error:
            result.update(status='partial', detail=short('WAL-aware open failed; main-file-only fallback: ' + fallback_error))
    except SourceError as error:
        result.update(status=error.status, detail=error.detail)
    except OSError as error:
        result.update(status='unreadable', detail=short(error))
    except sqlite3.DatabaseError as error:
        status = 'unreadable' if opened or (isinstance(error, sqlite3.OperationalError) and not is_sqlite_notadb(error)) else 'malformed'
        result.update(status=status, detail=short(error))
    finally:
        if con:
            con.close()  # releases this part's read transaction before the next
        result['source']['finished_at'] = iso(datetime.now(UTC))
    return result


def _measure_sqlite_tables(con, path, declared_tables):
    """Measure SQLite page/freelist stats and per-table dbstat bytes + row counts over declared tables."""
    pragmas = {
        key: con.execute('PRAGMA ' + key).fetchone()[0]
        for key in ('page_size', 'page_count', 'freelist_count', 'auto_vacuum')
    }
    btrees = {
        name: int(size)
        for name, size in con.execute('SELECT name, SUM(pgsize) FROM dbstat GROUP BY name')
    }
    declared_set = set(declared_tables)
    tables = {}
    for table in declared_tables:
        if table in btrees:
            count = con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            tables[table] = {'rows': int(count), 'bytes': btrees[table]}
        else:
            tables[table] = {'rows': None, 'bytes': None, 'status': 'absent'}
    other_btree_bytes = sum(size for name, size in btrees.items() if name not in declared_set)
    return {
        **pragmas,
        'file_bytes': path.stat().st_size,
        'free_bytes': pragmas['freelist_count'] * pragmas['page_size'],
        'tables': tables,
        'other_btree_bytes': other_btree_bytes,
    }


def _measure_native_stores(opencode_root, home_dir):
    """Measure recursive lstat bytes of the three native engine store directories without symlink following."""
    locations = {
        'claude': home_dir / '.claude/projects',
        'opencode': opencode_root,
        'antigravity': home_dir / '.gemini/antigravity-cli',
    }
    stores = {
        engine: {'path': str(folder), **walk_files([folder])}
        for engine, folder in locations.items()
    }
    ok_all = all(s['status'] == 'ok' for s in stores.values())
    any_known = any(s['bytes'] is not None for s in stores.values())
    total_bytes = sum(s['bytes'] for s in stores.values() if s['bytes'] is not None) if ok_all else None
    observed_bytes = sum(s['bytes'] for s in stores.values() if s['bytes'] is not None) if any_known else None
    if ok_all:
        status, detail = 'ok', None
    elif any_known:
        bad = [f"{k}: {v['status']}" for k, v in stores.items() if v['status'] != 'ok']
        status, detail = 'partial', short('; '.join(bad))
    else:
        statuses = {s['status'] for s in stores.values()}
        status = 'missing' if statuses == {'missing'} else 'unreadable'
        detail = short('; '.join(f"{k}: {v['detail']}" for k, v in stores.items() if v.get('detail')))
    return section(
        'trimming',
        {'observed_at': iso(datetime.now(UTC))},
        status=status,
        detail=detail,
        stores=stores,
        total_bytes=total_bytes,
        observed_bytes=observed_bytes,
    )


_SQLITE_DEFAULTS = {
    'file_bytes': None,
    'page_size': None,
    'page_count': None,
    'freelist_count': None,
    'free_bytes': None,
    'auto_vacuum': None,
    'tables': None,
    'other_btree_bytes': None,
}


# @beacon[
#   id=opc-archive@oc_archive.measure_trimming,
#   slice_labels=opc-archive,opc-basic,
#   kind=ast,
#   comment=Read-only retained-store census using WAL-aware SQLite dbstat and declared-table row queries across engine.sqlite3, archive.sqlite3 (claude, opencode, antigravity + archival-legacy session_turns), and remaining host.sqlite3 tables, plus recursive lstat sizes of all three native engine store directories; never probes catalog tables or fabricates zeroes.,
# ]
def measure_trimming(settings, host_root, *, engine_path=None, opencode_db=None, home=None):
    """Measure every retained SQLite store via dbstat + declared tables and all three native store dirs."""
    home_dir = Path(home) if home is not None else Path.home()
    eng_path = Path(engine_path) if engine_path is not None else default_engine_path()
    archive_path = Path(settings.archive_path)
    host_path = Path(host_root) / 'host.sqlite3'
    if opencode_db is None:
        opencode_root, _ = opencode_native_paths(home_dir)
    else:
        opencode_root = Path(opencode_db).parent

    def engine_query(con):
        return _measure_sqlite_tables(con, eng_path, ENGINE_DECLARED_TABLES)

    def archive_query(con):
        stats = _measure_sqlite_tables(con, archive_path, ARCHIVE_DECLARED_TABLES)
        stats['archival_legacy_tables'] = ['session_turns']
        if stats['tables']['sessions'].get('status') == 'absent':
            stats['conversations'] = None
            stats['by_backend'] = None
            return stats
        try:
            rows = con.execute('SELECT backend, raw_bytes, pruned_at FROM sessions')
        except sqlite3.OperationalError as error:
            raise SourceError('unexpected_format', f'Archive sessions schema mismatch: {error}') from error
        by_backend = {backend: {'conversations': 0, 'trimmed': 0, 'raw_bytes': 0} for backend in ARCHIVE_BACKENDS}
        total_conversations = 0
        for backend, raw, pruned in rows:
            if backend not in by_backend or type(raw) is not int:
                raise SourceError(
                    'unexpected_format',
                    f'Archive sessions row has unsupported backend/raw_bytes: {backend!r}/{type(raw).__name__}',
                )
            entry = by_backend[backend]
            entry['conversations'] += 1
            if pruned is not None:
                entry['trimmed'] += 1
            entry['raw_bytes'] += raw
            total_conversations += 1
        stats['conversations'] = total_conversations
        stats['by_backend'] = by_backend
        return stats

    def host_query(con):
        return _measure_sqlite_tables(con, host_path, HOST_DECLARED_TABLES)

    parts = {
        'engine_db': read_db_part(eng_path, engine_query, dict(_SQLITE_DEFAULTS)),
        'archive_db': read_db_part(
            archive_path,
            archive_query,
            {**_SQLITE_DEFAULTS, 'archival_legacy_tables': ['session_turns'], 'conversations': None, 'by_backend': None},
        ),
        'host_db': read_db_part(host_path, host_query, dict(_SQLITE_DEFAULTS)),
        'native_stores': _measure_native_stores(opencode_root, home_dir),
    }
    return section('trimming', {'observed_at': iso(datetime.now(UTC))},
                   status='ok' if all(p['status'] == 'ok' for p in parts.values()) else 'partial',
                   detail=None if all(p['status'] == 'ok' for p in parts.values()) else 'See independent part statuses', **parts)


def number(value, divisor=None):
    if value is None:
        return '?'
    return f'{value / divisor:.1f}' if divisor else f'{value:,}'


def summary_line(result, path):
    """Stable line; an overlong absolute path uses its name relative to measure_dir.

    path=None supplies the JSON's pathless line. No measurement or publication
    is refused because a configured directory makes its displayed path long.
    """
    cache, downloads, archive, watch = (result[k] for k in ('cache', 'downloads', 'archive', 'watch'))
    mb = lambda v: number(v, 10**6)
    kinds = cache['kinds']
    line = (f"📏 cache {mb(cache['file_bytes'])} MB · {number(cache['nodes'])} nodes "
            f"(programs {mb(kinds['programs']['record_bytes'])} · sessions {mb(kinds['manager_sessions']['record_bytes'])} · "
            f"maps {mb(kinds['maps']['record_bytes'])} · static {mb(kinds['static']['record_bytes'])} MB) · "
            f"downloads {number(downloads['count'])}/24h, median {number(downloads['seconds']['p50'], 1)} s "
            f"({number(downloads['timed'])} timed) · archive {number(archive['files'])} files {mb(archive['bytes'])} MB · "
            f"watch {number(watch['total_bytes'], 10**9)} GB, largest {watch['largest']['name'] or '?'} "
            f"{number(watch['largest']['bytes'], 10**9)} GB · {number(len(result['problems']))} problems")
    if path is None:
        return line
    shown = str(path)
    if len((line + ' · ' + shown).encode('utf-8')) > 600:
        shown = Path(path).name  # relative to result.settings.measure_dir
    return line + ' · ' + shown


# @beacon[
#   id=opc-archive@oc_archive.measure,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Read-only storage and cache census with per-section costs: Room-backed manifest base cache, daemon refresh cycles, archive files, 23-row disk watch (including archive daily/carry/cuts.jsonl/measure), and dbstat retained-store/native-store trimming measurements; zero subprocess timeouts, zero source mutations.,
# ]
def measure(settings=None, *, runtime_dir=None, now=None, room=None, engine_path=None, home=None) -> dict:
    """Measure original local sources without writing (SQLite's read index excepted).

    runtime_dir, now, room, engine_path, and home are import/test seams, not CLI flags.
    Section timings expose the real cost without sampling or caching any source.
    """
    started = time.monotonic()
    now = (now or datetime.now(UTC)).astimezone(UTC)
    settings = settings or oc_history_settings.load()
    runtime = Path(runtime_dir) if runtime_dir is not None else runtime_path()
    local = datetime.now().astimezone()
    problems = []
    code = {'companion_commit': None, 'script': 'scripts/oc_archive.py', 'script_sha256': None}
    try:
        with Path(__file__).open('rb') as stream:
            code['script_sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
    except OSError as error:
        problems.append({'section': 'code', 'status': 'unreadable', 'detail': short(error)})
    try:
        code['companion_commit'] = subprocess.run(
            ['git', '-C', str(Path(__file__).resolve().parents[1]), 'rev-parse', 'HEAD'],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip() or None
        if code['companion_commit'] is None:
            raise ValueError('git HEAD was empty')
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        problems.append({'section': 'code', 'status': 'unreadable', 'detail': short(error)})
    owners = owner_paths(home=home)
    result = {'schema': RESULT_SCHEMA, 'version': RESULT_VERSION, 'measured_at': iso(now),
              'finished_at': None, 'line': None, 'code': code,
              'zone': {'name': local.tzname(), 'utc_offset_seconds': int(local.utcoffset().total_seconds())},
              'cost': {}, 'settings': {k: getattr(settings, k) for k in ('measure_dir', 'measure_keep', 'archive_path', 'export_dir')},
              'problems': problems}
    timings = {}
    for key, read in (('cache', lambda: measure_cache(runtime, room=room)),
                      ('downloads', lambda: measure_downloads(runtime, now)),
                      ('archive', lambda: measure_archive(runtime)),
                      ('watch', lambda: measure_watch(settings, runtime, owners, home=home)),
                      ('trimming', lambda: measure_trimming(settings, owners[0], engine_path=engine_path,
                                                            opencode_db=owners[1], home=home))):
        part_started = time.monotonic()
        result[key] = read()
        timings[key] = round(time.monotonic() - part_started, 6)
    for key in ('cache', 'downloads', 'archive', 'watch', 'trimming'):
        value = result[key]
        if value['status'] != 'ok':
            problems.append({'section': key, 'status': value['status'], 'detail': value['detail']})
    for row in result['watch']['entries']:
        if row['status'] != 'ok':
            problems.append({'section': 'watch.' + row['name'], 'status': row['status'], 'detail': row['detail']})
    for key in ('engine_db', 'archive_db', 'host_db', 'native_stores'):
        part = result['trimming'][key]
        if part['status'] != 'ok':
            problems.append({'section': 'trimming.' + key, 'status': part['status'], 'detail': part['detail']})
    problems.append({'section': 'archive.memory', 'status': 'not_observed', 'detail': result['archive']['memory']['detail']})
    # At most 2 code + 5 section + 23 row + 4 part + 1 memory problems = 35;
    # the fixed vocabulary fits the <=40 contract without dropping any problem.
    result['line'] = summary_line(result, None)
    result['finished_at'] = iso(datetime.now(UTC))
    result['cost'] = {'seconds': round(time.monotonic() - started, 6),
                      'max_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
                      'sections_seconds': timings}
    return result


def cleanup_results(folder, current, keep):
    """Count-only retention over published measurement JSON files; always retain this publication."""
    errors = []
    try:
        names = selected_paths(folder, lambda n: RESULT_RE.fullmatch(n) is not None)
        results = sorted((p for p in names if p != current), reverse=True)
        remove = results[max(1, int(keep)) - 1:]
        for path in remove:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                errors.append(short(error))
    except (SourceError, OSError) as error:
        errors.append(short(error))
    if errors:
        print('📏 measure: result retained; cleanup: ' + short('; '.join(errors)), file=sys.stderr)


def write_result(result, settings=None) -> Path:
    """Publish one compact private JSON with fsync/replace/equality, then apply count retention."""
    settings = settings or oc_history_settings.load()
    folder = Path(settings.measure_dir)
    stamp = datetime.fromisoformat(result['measured_at'].replace('Z', '+00:00')).astimezone(UTC).strftime('%Y%m%dT%H%M%S.%fZ')
    path = folder / f'measure-{stamp}.json'
    temp = folder / ('.' + path.name + '.' + secrets.token_hex(8) + '.tmp')
    data = (compact(result) + '\n').encode('utf-8')
    if len(data) > 65536:
        raise ValueError('Measurement JSON exceeds the contract 64 KiB bound')
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    created, replaced = False, False
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        replaced = True
        with path.open(encoding='utf-8') as stream:
            if json.load(stream) != result:
                raise ValueError('Measurement read-back differs from published JSON')
    except BaseException:
        if replaced:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        raise
    finally:
        if created and not replaced:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
    cleanup_results(folder, path, settings.measure_keep)
    return path


# @beacon[
#   id=opc-archive@oc_archive.main,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The optionless archive measure command (allow_abbrev=False) reads sources and publishes one bounded private JSON result with count-only result retention. Exit 0 means verified publication, not complete source measurement; a publication failure reports no verified result without promising zero local effects.,
# ]
def main(argv=None) -> int:
    """Exit 0 for verified publication, 1 for no verified result, 2 for usage; source reads stay separate."""
    parser = argparse.ArgumentParser(prog='oc.sh archive', allow_abbrev=False)
    parser.add_subparsers(dest='command', required=True).add_parser('measure', help='read sources and publish a local JSON result')
    parser.parse_args(argv)
    try:
        settings = oc_history_settings.load()
        result = measure(settings)
        path = write_result(result, settings)
    except (OSError, ValueError, SourceError) as error:
        print(f'📏 measure: no verified result ({short(error)})')
        return 1
    print(summary_line(result, path))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
