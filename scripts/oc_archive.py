#!/usr/bin/env python3
"""Read-only archive measurement, contract [ap:MZD2GT] rev 4 gate a.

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
import oc_history_settings
from claude_headless.store import FORGET_TABLES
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
UTC = timezone.utc
RESULT_RE = re.compile(r'^measure-\d{8}T\d{6}\.\d{6}Z\.json$')
TEMP_RE = re.compile(r'^\.measure-\d{8}T\d{6}\.\d{6}Z\.json\.[0-9a-f]+\.tmp$')
PROGRAM_RE = re.compile(r'(?:^|\s)#prog-root(?:\s|$)')
LOG_RE = re.compile(r'^workflowy-mcp-server-(\d+)\.log$')
TIME_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]')
SYNC_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] .*?\[CACHE_SYNC\] (.*)$')
START_RE = re.compile(r'^Starting /nodes-export cache refresh \(reasons=(.*)\)$')
METHODS = {
    'cache': 'Manifest-named base snapshot parsed once and classified by iterative parent ancestry; journals are stat-only, not replayed.',
    'downloads': 'Daemon local log start-to-first-end refresh cycles include joins, waits, publication and result sending, not standalone HTTP downloads.',
    'archive': 'Stat-only admission of immediate non-hidden regular JSON files, with all other regular files counted recursively.',
    'watch': 'Recursive regular-file lstat totals without symlink following for 21 fixed locations; totals include rows 1–20, not the tool-results subset.',
    'trimming': 'Four separate read-only WAL-aware transactions measure host/History facts; no VACUUM exists in claude_headless at verified pin 23ca850, and freed pages are reused, not shrunk.',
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
    # The existing lookup lists names only; never call _token or read its contents.
    from oc_view import _token_candidates
    for candidate in _token_candidates():
        try:
            if Path(candidate).exists():
                return Path(candidate).parent
        except OSError:
            continue
    return None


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


# @beacon[
#   id=oc-archive@measure_cache,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Read the coherence manifest's base snapshot and classify compact record bytes for archive measurement. include_nodes lends the same parsed records to the nightly text-size reader without another cache parse; it is never part of the default published result.,
# ]
def measure_cache(runtime, *, include_nodes=False):
    """Measure the manifest-named snapshot; include_nodes lends its parsed records to local text-size readers.

    The default result and record-byte metric are unchanged. Consumers must not publish node_records as a report.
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
            raise SourceError('missing', 'Daemon runtime not found from token candidate existence')
        try:
            with os.scandir(root) as entries:
                accounts = [Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)]
        except FileNotFoundError as error:
            raise SourceError('missing', error) from error
        if len(accounts) != 1 or not re.fullmatch('[0-9a-f]{32}', accounts[0].name):
            raise SourceError('unexpected_format', 'Expected exactly one account folder named 32 lowercase hex')
        manifest_path = accounts[0] / 'manifest.json'
        result['source']['manifest'] = str(manifest_path)
        manifest = read_json(manifest_path)
        if not isinstance(manifest, dict) or not isinstance(manifest.get('base_snapshot_path'), str):
            raise SourceError('unexpected_format', 'Manifest base_snapshot_path must be a string')
        path = local_path(manifest['base_snapshot_path'])
        result['source']['snapshot'] = str(path)
        try:
            info = path.stat()
            snapshot = read_json(path)
        except (FileNotFoundError, SourceError) as error:
            if isinstance(error, SourceError) and error.status != 'missing':
                raise
            again = read_json(manifest_path)
            if not isinstance(again, dict) or not isinstance(again.get('base_snapshot_path'), str):
                raise SourceError('unexpected_format', 'Re-read manifest base_snapshot_path must be a string')
            changed = again['base_snapshot_path'] != manifest['base_snapshot_path']
            raise SourceError('changed_during_read' if changed else 'missing',
                              'Manifest now names another snapshot' if changed else 'Named snapshot is absent') from error
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get('nodes_export'), dict):
            raise SourceError('unexpected_format', 'Expected snapshot nodes_export object')
        nodes = snapshot['nodes_export'].get('nodes')
        if not isinstance(nodes, list) or any(not isinstance(n, dict) or not isinstance(n.get('id'), str)
                or not isinstance(n.get('name', ''), str) or not isinstance(n.get('parent_id'), (str, type(None))) for n in nodes):
            raise SourceError('unexpected_format', 'Expected nodes_export.nodes list of id/name/parent records')
        if snapshot.get('epoch_number') != manifest.get('epoch_number'):
            raise SourceError('changed_during_read', 'Snapshot and manifest epoch_number differ')
        rows = {n['id']: n for n in nodes}
        if len(rows) != len(nodes):
            raise SourceError('unexpected_format', 'Duplicate node ids')
        try:
            sizes = {key: len(compact(row).encode('utf-8')) for key, row in rows.items()}
        except (ValueError, UnicodeError) as error:
            raise SourceError('unexpected_format', 'Node record cannot be represented as compact UTF-8 JSON: ' + str(error)) from error
        parents = {key: row.get('parent_id') for key, row in rows.items()}
        children = defaultdict(list)
        roots = []
        for key, parent in parents.items():
            (children[parent] if parent in rows else roots).append(key)
        kinds, unreachable, order = {}, set(), []
        # Every chain is visited once. Cycles and all descendants depending on
        # them are static/unreachable, even when their own title is classifying.
        for key in rows:
            chain, active, current = [], set(), key
            while current in rows and current not in kinds and current not in active:
                chain.append(current)
                active.add(current)
                current = parents[current]
            broken = current in active or current in unreachable
            for item in reversed(chain):
                if broken:
                    kinds[item] = 'static'
                    unreachable.add(item)
                else:
                    row = rows[item]
                    kinds[item] = ('programs' if PROGRAM_RE.search(row.get('name', '')) else
                                   'maps' if item == SOURCE_MAPS_ROOT else
                                   'manager_sessions' if item == MANAGER_SESSIONS_DOCK else
                                   kinds.get(parents[item], 'static'))
                order.append(item)
        totals = {key: [1, sizes[key]] for key in rows}
        no_program = {key: [int(kinds[key] != 'programs'), sizes[key] if kinds[key] != 'programs' else 0] for key in rows}
        for key in reversed(order):
            parent = parents[key]
            if key not in unreachable and parent in rows:
                for index in (0, 1):
                    totals[parent][index] += totals[key][index]
                    no_program[parent][index] += no_program[key][index]

        def largest(keys, limit, values=totals):
            answer = []
            for key in sorted(keys, key=lambda k: (-values[k][1], k))[:limit]:
                name = rows[key].get('name', '')
                ap = re.match(r'^\[ap:([A-Za-z0-9]{3,})\]', name)
                answer.append({'uuid8': key[:8], 'ap_id': ap[1] if ap else None,
                               'name': short(name, 80), 'nodes': values[key][0], 'record_bytes': values[key][1]})
            return answer

        programs = [key for key, row in rows.items() if PROGRAM_RE.search(row.get('name', ''))]
        kind_totals = {kind: {'nodes': 0, 'record_bytes': 0} for kind in result['kinds']}
        for key, kind in kinds.items():
            kind_totals[kind]['nodes'] += 1
            kind_totals[kind]['record_bytes'] += sizes[key]
        kind_totals['programs']['roots'] = len(programs)
        journal = walk_files([accounts[0] / 'journal'])
        missing = [name for name, key in (('Manager Sessions', MANAGER_SESSIONS_DOCK), ('SOURCE MAPS', SOURCE_MAPS_ROOT)) if key not in rows]
        details = (['Absent container: ' + ', '.join(missing)] if missing else [])
        if journal['status'] not in ('ok', 'missing'):
            details.append('Journal stat: ' + str(journal['detail']))
        result.update(file_bytes=info.st_size, nodes=len(nodes), epoch_number=snapshot.get('epoch_number'),
                      snapshot_timestamp=snapshot.get('snapshot_timestamp'), manifest_updated_at=manifest.get('updated_at'),
                      journal={'files': 0 if journal['status'] == 'missing' else journal['files'],
                               'bytes': 0 if journal['status'] == 'missing' else journal['bytes']},
                      kinds=kind_totals, record_bytes_total=sum(sizes.values()), unreachable_nodes=len(unreachable),
                      kinds_detail=short('; '.join(details)) if details else None,
                      largest={'programs': largest(programs, 10),
                               'top_level': largest(children[roots[0]] if len(roots) == 1 else roots, 10),
                               'manager_sessions': largest([key for key in children[MANAGER_SESSIONS_DOCK]
                                   if re.match(r'^(?:\[ap:[A-Za-z0-9]+\]\s*)?Manager-Session-\d+', rows[key].get('name', ''))], 5, no_program)})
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


def owner_paths():
    # These modules define paths at import, but start no owner/service or writer.
    from claude_headless import host
    import oc_search
    import oc_telemetry
    return Path(host.STATE_ROOT), Path(oc_search.DB), Path(oc_telemetry.CACHE_DIR)


def measure_watch(settings, runtime, owners):
    host, db, telemetry = owners
    home, state = Path.home(), Path.home() / '.local/state/opencode-companion'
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
    scry = Path(os.environ.get('OC_ARCHIVE_CUT_SCRY_DIR') or SCRY_DIR)
    selected('cut_scry', 'oc_archive_cut.ScryArtifacts', scry, 'oc-archive-cut-*', lambda n: n.startswith('oc-archive-cut-'))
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
    add('claude_projects', 'Claude Code native transcripts/tool-results', [home / '.claude/projects'])
    row = add('opencode_db', 'oc_search.DB', [db, Path(str(db) + '-wal'), Path(str(db) + '-shm')])
    row['parts'] = {suffix or 'main': walk_files([Path(str(db) + suffix)]) for suffix in ('', '-wal', '-shm')}
    add('opencode_tool_output', 'OpenCode tool-output', [db.parent / 'tool-output'])
    add('telemetry', 'oc_telemetry.CACHE_DIR', [telemetry])
    # proxy/stream_observation.py: usage_dir default, not a second usage writer.
    from usage_db_sources import tap_files
    add('openai_usage_log', 'proxy.stream_observation usage_dir default', tap_files(state))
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
              descriptions=[str(state) + ' minus watch rows 1–15 paths inside it'],
              exclude=is_covered, child_bytes=(state, uncovered))
    row['largest_uncovered'] = [{'name': name, 'bytes': size}
        for name, size in sorted(uncovered.items(), key=lambda v: (-v[1], v[0]))[:3]]
    runtime_row('daemon_invocations', 'NEXUS invocation records', 'cartographer_jobs/.invocations')
    runtime_row('daemon_generic_jobs', 'NEXUS generic jobs', 'cartographer_jobs/.generic-jobs')
    env_root = home / '.claude/session-env'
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
    projects = home / '.claude/projects'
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
    known = [row for row in entries[:20] if row['bytes'] is not None]
    biggest = max(known, key=lambda row: row['bytes']) if known else None
    complete = all(row['status'] == 'ok' for row in entries[:20])
    observed_bytes = sum(r['bytes'] for r in known) if known else None
    return section('watch', {'observed_at': iso(datetime.now(UTC)), 'row_seconds': timings},
                   status='partial' if any(r['status'] != 'ok' for r in entries) else 'ok',
                   detail='Some watch locations could not be measured' if any(r['status'] != 'ok' for r in entries) else None,
                   entries=entries, total_bytes=observed_bytes if complete else None,
                   observed_bytes=observed_bytes,
                   largest={'name': biggest['name'], 'bytes': biggest['bytes']} if complete and biggest else {'name': None, 'bytes': None})


def columns(con, table):
    return {row[1] for row in con.execute(f'PRAGMA table_info("{table}")')}


def require_columns(con, table, needed):
    actual = columns(con, table)
    if not set(needed) <= actual:
        raise SourceError('unexpected_format', f'{table}: missing table or needed columns {sorted(set(needed) - actual)}')
    return actual


def host_records(con):
    require_columns(con, 'sessions', ('sid', 'record'))
    for sid, text in con.execute('SELECT sid, record FROM sessions'):
        try:
            record = json.loads(text)
        except (TypeError, ValueError) as error:
            raise SourceError('malformed', 'Undecodable host session record: ' + str(error)) from error
        if not isinstance(record, dict):
            raise SourceError('unexpected_format', 'Host session record is not an object')
        yield sid, record


PAYLOAD_COLUMNS = {'background_task_inputs': ('input_raw',),
                   'workflowy_invocations': ('input_raw', 'outcomes_json'),
                   'escalations': ('detail_json',),
                   'stream_ends': ()}


def table_totals(con, sids, *, payload):
    """Each surviving Claude host table's row count (and the bytes of its own payload columns when ``payload``): the
    forget set, never the Neon agy tables Phase 4 keeps. Tables not named in ``PAYLOAD_COLUMNS`` carry ``body``;
    ``stream_ends`` is counted by rows only."""
    totals, missing = {}, []
    for table in FORGET_TABLES:
        cols = columns(con, table)
        if not cols:
            totals[table] = None
            missing.append(table)
            continue
        payload_cols = PAYLOAD_COLUMNS.get(table, ('body',)) if payload else ()
        require_columns(con, table, ('sid', *payload_cols))
        count, size = 0, 0
        schema = con.execute('SELECT sql FROM sqlite_master WHERE type=\'table\' AND name=?', (table,)).fetchone()
        physical_order = bool(payload_cols) and schema and not re.search(r'\bWITHOUT\s+ROWID\b', schema[0] or '', re.I)
        row_ids = []
        for offset in range(0, len(sids), 500):
            batch = sids[offset:offset + 500]
            if physical_order:
                row_ids.extend(row[0] for row in con.execute(
                    f'SELECT _rowid_ FROM "{table}" WHERE sid IN ({",".join("?" for _ in batch)})', batch))
                continue
            expression = ''.join(f',coalesce(sum(length(CAST("{col}" AS BLOB))),0)' for col in payload_cols)
            row = con.execute(f'SELECT count(*){expression} FROM "{table}" WHERE sid IN ({",".join("?" for _ in batch)})', batch).fetchone()
            count += row[0]
            size += sum(row[1:])
        if physical_order:
            # The sid index locates exactly the same rows; visit their payloads
            # in physical order rather than rereading interleaved pages per sid.
            # Sort in Python, not an unbounded SQLite temp btree that may spill
            # to disk. Each SQL IN list stays small; no temp-store PRAGMA/write.
            row_ids.sort()
            expression = ''.join(f',coalesce(sum(length(CAST("{col}" AS BLOB))),0)' for col in payload_cols)
            for offset in range(0, len(row_ids), 500):
                batch = row_ids[offset:offset + 500]
                row = con.execute(f'SELECT count(*){expression} '
                    f'FROM "{table}" WHERE _rowid_ IN ({",".join("?" for _ in batch)})', batch).fetchone()
                count += row[0]
                size += sum(row[1:])
        totals[table] = {'rows': count, 'bytes': size if payload_cols else None} if payload else count
    return totals, missing


def record_paths(record, root):
    # Exactly Host.remove_forget_files, not run_dir (which names one generation).
    native = record.get('native_uuid')
    if not isinstance(native, str) or not native:
        raise SourceError('unexpected_format', 'Measured host record has no string native_uuid for its residue paths')
    run = root / native
    transcript = record.get('native_transcript_path_expected')
    if transcript is not None and not isinstance(transcript, str):
        raise SourceError('unexpected_format', 'Host native_transcript_path_expected must be a string or null')
    transcript = local_path(transcript) if isinstance(transcript, str) and transcript else None
    return run, transcript, transcript.parent / native if transcript and run else None


def file_facts(records, root, *, count):
    values = [0, 0, 0]
    for _, record in records:
        for index, path in enumerate(record_paths(record, root)):
            if path is None:
                continue
            if count:
                try:
                    path.lstat()
                    values[index] += 1
                except FileNotFoundError:
                    pass
            else:
                stats = walk_files([path])
                if stats['status'] not in ('ok', 'missing'):
                    raise SourceError('unreadable', stats['detail'])
                values[index] += stats['bytes'] or 0
    return values


def read_db_part(path, query, defaults, *, history=False):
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
            if history:
                from oc_history import open_archive
                con = open_archive(path, readonly=True)
                if con is None:
                    raise SourceError('missing', 'History disappeared before read-only open')
            else:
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


def measure_trimming(settings, root):
    path = root / 'host.sqlite3'

    def db_query(con):
        values = {key: con.execute('PRAGMA ' + key).fetchone()[0]
                  for key in ('page_size', 'page_count', 'freelist_count', 'auto_vacuum')}
        return {**values, 'file_bytes': path.stat().st_size, 'free_bytes': values['freelist_count'] * values['page_size']}

    def forget_query(con):
        records = [(sid, r) for sid, r in host_records(con) if r.get('archived')]
        tables, missing = table_totals(con, [sid for sid, _ in records], payload=False)
        files = file_facts(records, root, count=True)
        return {'tombstoned': len(records), 'forget_pending': sum(bool(r.get('forget_pending')) for _, r in records),
                'tables': tables, 'residual_rows': sum(v for v in tables.values() if v is not None) if not missing else None,
                **dict(zip(('residual_run_dirs', 'residual_transcripts', 'residual_subagent_dirs'), files)),
                **({'status': 'partial', 'detail': short('Missing FORGET tables: ' + ', '.join(missing))} if missing else {})}

    rule = "str(record.get('role') or '').lower() == 'manager'"

    def managers_query(con):
        records = [(sid, r) for sid, r in host_records(con) if str(r.get('role') or '').lower() == 'manager']
        tables, missing = table_totals(con, [sid for sid, _ in records], payload=True)
        db_bytes = sum(v['bytes'] or 0 for v in tables.values() if v is not None) if not missing else None
        files = file_facts(records, root, count=False)
        return {'conversations': len(records), 'db_bytes': tables, 'db_bytes_total': db_bytes,
                **dict(zip(('run_dir_bytes', 'transcript_bytes', 'subagent_bytes'), files)),
                'total_bytes': db_bytes + sum(files) if db_bytes is not None else None,
                **({'status': 'partial', 'detail': short('Missing FORGET tables: ' + ', '.join(missing))} if missing else {})}

    def history_query(con):
        require_columns(con, 'sessions', ('backend', 'role', 'raw_bytes', 'pruned_at'))
        conversations, trimmed = 0, {'claude': 0, 'opencode': 0}
        managers = {'by_backend': {}, 'raw_bytes_by_backend': {}, 'trimmed': {}}
        for backend, role, raw, pruned in con.execute('SELECT backend,role,raw_bytes,pruned_at FROM sessions'):
            if backend not in ('claude', 'opencode') or type(raw) is not int:
                raise SourceError('unexpected_format', 'History backend/raw_bytes do not match the archive schema')
            conversations += 1
            if pruned is not None:
                trimmed[backend] = trimmed.get(backend, 0) + 1
            if str(role or '').lower() == 'manager':
                for kind, value in (('by_backend', 1), ('raw_bytes_by_backend', raw or 0), ('trimmed', int(pruned is not None))):
                    managers[kind][backend] = managers[kind].get(backend, 0) + value
        return {'conversations': conversations, 'trimmed': trimmed, 'managers': managers}

    parts = {
        'host_db': read_db_part(path, db_query, {key: None for key in ('file_bytes', 'page_size', 'page_count', 'freelist_count', 'free_bytes', 'auto_vacuum')}),
        'forget_check': read_db_part(path, forget_query, {'tombstoned': None, 'forget_pending': None,
            'tables': {t: None for t in FORGET_TABLES}, 'residual_rows': None,
            'residual_run_dirs': None, 'residual_transcripts': None, 'residual_subagent_dirs': None}),
        'managers': read_db_part(path, managers_query, {'rule': rule, 'conversations': None,
            'db_bytes': {t: None for t in FORGET_TABLES}, 'db_bytes_total': None,
            'run_dir_bytes': None, 'transcript_bytes': None, 'subagent_bytes': None, 'total_bytes': None}),
        'history': read_db_part(Path(settings.archive_path), history_query, {'conversations': None,
            'trimmed': {'claude': None, 'opencode': None},
            'managers': {'by_backend': None, 'raw_bytes_by_backend': None, 'trimmed': None}}, history=True),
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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only gate-a census with per-section costs: manifest base cache, whole refresh cycles, archive files, a single-pass fixed 21-row disk watch and four WAL-aware trimming facts; source failures remain independent data and no source is refreshed or cleaned.,
# ]
def measure(settings=None, *, runtime_dir=None, now=None) -> dict:
    """Measure original local sources without writing (SQLite's read index excepted).

    runtime_dir and now are import/test seams, not CLI flags. Reuse the settings,
    host path, table list, History reader and log markers owned by existing code.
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
        code['companion_commit'] = subprocess.run(['git', '-C', str(Path(__file__).resolve().parents[1]), 'rev-parse', 'HEAD'],
            check=True, capture_output=True, text=True, timeout=10).stdout.strip() or None
        if code['companion_commit'] is None:
            raise ValueError('git HEAD was empty')
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        problems.append({'section': 'code', 'status': 'unreadable', 'detail': short(error)})
    owners = owner_paths()
    result = {'schema': RESULT_SCHEMA, 'version': RESULT_VERSION, 'measured_at': iso(now),
              'finished_at': None, 'line': None, 'code': code,
              'zone': {'name': local.tzname(), 'utc_offset_seconds': int(local.utcoffset().total_seconds())},
              'cost': {}, 'settings': {k: getattr(settings, k) for k in ('measure_dir', 'measure_keep', 'archive_path', 'export_dir')},
              'problems': problems}
    timings = {}
    for key, read in (('cache', lambda: measure_cache(runtime)),
                      ('downloads', lambda: measure_downloads(runtime, now)),
                      ('archive', lambda: measure_archive(runtime)),
                      ('watch', lambda: measure_watch(settings, runtime, owners)),
                      ('trimming', lambda: measure_trimming(settings, owners[0]))):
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
    for key in ('host_db', 'forget_check', 'managers', 'history'):
        part = result['trimming'][key]
        if part['status'] != 'ok':
            problems.append({'section': 'trimming.' + key, 'status': part['status'], 'detail': part['detail']})
    problems.append({'section': 'archive.memory', 'status': 'not_observed', 'detail': result['archive']['memory']['detail']})
    # At most 2 code + 5 section + 21 row + 4 part + 1 memory problems = 33;
    # the fixed vocabulary fits the <=40 contract without dropping any problem.
    result['line'] = summary_line(result, None)
    result['finished_at'] = iso(datetime.now(UTC))
    result['cost'] = {'seconds': round(time.monotonic() - started, 6),
                      'max_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
                      'sections_seconds': timings}
    return result


def cleanup_results(folder, current, keep):
    """Only the two owned filename grammars; always retain this publication."""
    errors = []
    try:
        names = selected_paths(folder, lambda n: RESULT_RE.fullmatch(n) or TEMP_RE.fullmatch(n))
        results = sorted((p for p in names if RESULT_RE.fullmatch(p.name) and p != current), reverse=True)
        remove = results[max(1, int(keep)) - 1:]
        for path in names:
            if TEMP_RE.fullmatch(path.name):
                try:
                    if path.lstat().st_mtime < time.time() - 3600:
                        remove.append(path)
                except FileNotFoundError:
                    pass
                except OSError as error:
                    errors.append(short(error))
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
    """Publish one compact private JSON with fsync/replace/equality, then its rule."""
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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The optionless archive measure command publishes/read-backs one bounded private result, prints its single stable line and retains only measurement outputs; source failures are data rather than CLI failures.,
# ]
def main(argv=None) -> int:
    """Exit 0 for verified publication, 1 for no successful result, 2 for usage."""
    parser = argparse.ArgumentParser(prog='oc.sh archive')
    parser.add_subparsers(dest='command', required=True).add_parser('measure', help='read-only local census')
    parser.parse_args(argv)
    try:
        settings = oc_history_settings.load()
        result = measure(settings)
        path = write_result(result, settings)
    except (OSError, ValueError, SourceError) as error:
        print(f'📏 measure: no result written ({short(error)}); nothing else was changed')
        return 1
    print(summary_line(result, path))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
