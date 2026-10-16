#!/usr/bin/env python3
"""Private, offline row proofs. Inputs are read-only; dumps contain private previews.

Replay and stored-rows sources share the pane's wire renderers, not a second projector.
Keep dumps and backup-API copies under /tmp/opencode/.
Each JSONL record is one (sid, scope): rows, main-only context, diagnostics,
witnesses, and the main scope's per-page subagent activity/registry.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import sqlite3
import sys


REF_FIELDS = frozenset(('recordRef', 'callRef', 'leafRef', 'sessionRef', 'scopeRef',
                        'targetRef', 'fileEpoch', 'contextIdentity'))


class Normalizer:
    """One session's opaque references, numbered in first-encounter order."""

    def __init__(self, main_positions=None):
        self.refs = {}
        self.main_positions = main_positions or {}

    def value(self, value, key=None):
        if key == 'key' and isinstance(value, str):
            # Activity keys are a recordRef with an optional :text or :block:id suffix.
            record, separator, suffix = value.partition(':')
            return str(self.value(record, 'recordRef')) + separator + suffix
        if key == 'after':
            if value is None:
                return None
            return self.main_positions[value]  # an unproved anchor must fail the proof
        if key in REF_FIELDS and value is not None:
            return self.refs.setdefault(value, len(self.refs))
        if isinstance(value, dict):
            return {k: self.value(v, k) for k, v in value.items() if k != 'effort'}
        if isinstance(value, (list, tuple)):
            return [self.value(v) for v in value]
        return value


def checked_store_dir(directory):
    """Never let a copy-only command open the live database (including aliases)."""
    directory = Path(directory).expanduser().resolve()
    roots = {Path.home() / '.local/state/opencode-companion/claude-headless',
             Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) /
             'opencode-companion/claude-headless'}
    if any(directory.is_relative_to(root.resolve()) for root in roots):
        raise ValueError('--store must be a backup-API copy, never the live state root')
    return directory


def load_tree(tree):
    tree = Path(tree).resolve()
    sys.path[:0] = [str(tree / 'transcription-pane'), str(tree / 'scripts')]
    modules = [importlib.import_module(name) for name in
               ('claude_reader', 'claude_live', 'claude_headless.store')]
    if any(not Path(module.__file__).resolve().is_relative_to(tree) for module in modules):
        raise ValueError('reference-tree import was shadowed by an already imported module')
    return modules


def open_copy(store_type, directory, raw_root):
    class CopyStore(store_type):
        """Store read methods, never its writing constructor or startup migration."""

        def __init__(self):
            self.root = directory
            self.db = sqlite3.connect((directory / 'host.sqlite3').as_uri() + '?mode=ro', uri=True)
            self.db.row_factory = sqlite3.Row
            self.db.execute('BEGIN')
            self.identity = self.db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]
            self.dirty = {}

        def path(self, sid, generation, stream):
            if stream not in ('stdout', 'stderr', 'stdin'):
                raise ValueError('invalid raw stream')
            return raw_root / sid / f'g{generation:06d}' / (stream + '.bin')

    return CopyStore()


class StoreClient:
    """Read-only, in-process equivalent of the pane's host client; no Host startup."""

    def __init__(self, store):
        self.store = store

    def call(self, method, **params):
        sid = params.get('execution_id', '').removeprefix('cc-')
        if method == 'list':
            return self.store.sessions()
        if method == 'state':
            return self.store.get('sessions', sid)
        if method == 'replay':
            return self.store.replay(sid=sid, cursor=params.get('cursor'), limit=params.get('limit', 100))
        if method == 'raw':
            return self.store.raw(**params)
        if method == 'receipt':
            return self.store.get('receipts', sid, params['message_uuid'].removeprefix('cc-'))
        if method == 'incident':
            return self.store.get('incidents', sid, params['incident_id'])
        if method == 'incidents':
            return self.store.incidents(sid=sid or None,
                                        **{k: v for k, v in params.items() if k != 'execution_id'})
        raise ValueError('offline read client refuses method: ' + method)


def session_dump(facade, execution, generation):
    """Walk public pages for every scope, then normalise without hiding wire fields."""
    session = facade._ref('session', (execution, generation))
    pages_by_scope = {}
    todo = ['main']
    while todo:
        scope = todo.pop(0)
        address = {'sessionRef': session,
                   'scopeRef': facade._ref('scope', (execution, generation, scope))}
        pages, cursor = [], None
        while True:
            page = facade.events(**address, **({'cursor': cursor} if cursor else {}))
            pages.append(page)
            if page['status'] == 'index-limit':
                raise ValueError('copy proof reached an index bound')
            if not page['hasMore']:
                break
            next_cursor = page['nextCursor']
            if not next_cursor or next_cursor == cursor:
                raise ValueError('copy proof page made no progress')
            cursor = next_cursor
        pages_by_scope[scope] = pages
        if scope == 'main':
            todo.extend(sorted(page['traces']))
    main_positions = {row['recordRef']: row['seq'] for page in pages_by_scope['main']
                      for row in page['events'] + page['eventUpdates']}
    normal = Normalizer(main_positions)
    context = facade.context(pages_by_scope['main'][-1]['targetRef'], 1, 400 * 1024)['text']
    idx = facade.indexes[execution]
    result = []
    for scope, pages in pages_by_scope.items():
        rows = {}
        diagnostics = []
        for page in pages:
            for row in page['events'] + page['eventUpdates']:
                rows[row['seq']] = row
            diagnostics.extend(page['diagnostics'])
        if list(sorted(rows)) != list(range(len(rows))):
            raise ValueError('copy proof rows are not dense')
        result.append(normal.value({
            'sid': execution.removeprefix('cc-'), 'scope': scope,
            'rows': [rows[n] for n in sorted(rows)],
            'context': context if scope == 'main' else '',
            'diagnostics': diagnostics,
            'witnesses': sorted((w for w in idx.content_witnesses if w[1] == scope),
                                key=lambda w: json.dumps(w)),
            'activityPages': [{'subagentActivity': page['subagentActivity'],
                               'subagents': page['subagents']} for page in pages] if scope == 'main' else [],
        }))
    return result


def stored_facade(live, history, store, **kwargs):
    """Offline-only view of stored structure through the unchanged pane wire/body code.

    No replay, RowProjector or projection driver is invoked. Activity groups are
    rendered by the same _subagent_activity from persisted rows and agent_info.
    This is a proof adapter, not the pane's rows-first implementation (U3).
    """
    from claude_headless.rows import SqliteRows

    class StoredFacade(live.ClaudeFacade):
        def _refresh(self, idx, until=None):
            if getattr(idx, '_stored_loaded', False):
                return
            sid = idx.execution.removeprefix('cc-')
            backend = SqliteRows(store, sid)
            state = backend.state()
            newest = store.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE sid=?', (sid,)).fetchone()[0]
            if state is None or state['status'] != 'complete' or state['built_through'] != newest:
                raise ValueError('stored row set is absent, building or behind its log')
            idx.epoch = state['epoch']
            idx.cursor = backend.built_through
            idx.revision = newest
            idx.rows = [SqliteRows.decode(r[0], store, sid) for r in store.db.execute(
                'SELECT body FROM rows WHERE sid=? ORDER BY ordinal', (sid,))]
            idx.by_origin = {row['origin']: row for row in idx.rows}
            idx.diagnostics = [json.loads(r[0]) for r in store.db.execute(
                "SELECT body FROM row_diagnostics WHERE sid=? ORDER BY json_extract(body,'$.revision'),scope,n", (sid,))]
            idx.incidents = [json.loads(r[0]) for r in store.db.execute(
                'SELECT body FROM row_incidents WHERE sid=? ORDER BY n', (sid,))]
            idx.content_witnesses = {tuple(json.loads(r[0])) for r in store.db.execute(
                "SELECT k FROM row_keys WHERE sid=? AND kind='witness'", (sid,))}
            idx.agent_tasks, idx.child_tasks, idx.agent_info = backend.agent_tasks, backend.child_tasks, backend.agent_info
            idx.status = 'complete'
            idx._stored_loaded = True

    return StoredFacade(history, StoreClient(store), **kwargs)


def dump(args):
    directory = checked_store_dir(args.store)  # before importing or opening any Store
    tree = args.reference_tree or Path(__file__).resolve().parents[1]
    reader, live, storage = load_tree(tree)
    store = open_copy(storage.Store, directory, Path(args.raw_root).expanduser().resolve())
    failures = 0
    try:
        all_sids = {row[0] for row in store.db.execute('SELECT sid FROM sessions UNION SELECT sid FROM events')}
        sids = all_sids if args.sessions == 'all' else set(args.sessions.split(','))
        if not sids <= all_sids:
            raise ValueError('requested session absent from copy')
        # Offline proof only: no session may be cut by the live viewer's budgets/bounds.
        live.DRAIN_BUDGET_SECONDS = 24 * 60 * 60
        total_rows, scopes = 0, 0
        out = Path(args.out)
        with out.open('w', encoding='utf-8') as output:
            out.chmod(0o600)
            for sid in sorted(sids):
                try:
                    state = store.get('sessions', sid)
                    if not state:
                        raise ValueError('events have no session record')
                    history = reader.ClaudeReader([])
                    history.host_turn_ledger = lambda *a, **kw: None
                    options = {'index_records': 10**9, 'summary_limit': 2**60, 'index_events': 10**9}
                    facade = (stored_facade(live, history, store, **options) if args.source == 'rows' else
                              live.ClaudeFacade(history, StoreClient(store), **options))
                    facade._deadline = float('inf')  # offline, not a live observer request
                    records = session_dump(facade, 'cc-' + sid, state['generation'])
                    count = sum(len(record['rows']) for record in records)
                    for record in records:
                        output.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + '\n')
                    total_rows += count
                    scopes += len(records)
                    print(f'{sid}: scopes={len(records)} rows={count}', flush=True)
                except Exception as error:
                    failures += 1
                    # Name the failed session, not its private raw bytes or preview values.
                    output.write(json.dumps({'sid': sid, 'scope': 'main', 'error': type(error).__name__}) + '\n')
                    print(f'{sid}: FAILED {type(error).__name__}: {error}', file=sys.stderr, flush=True)
        print(f'sessions={len(sids)} scopes={scopes} rows={total_rows} failures={failures}')
        return int(bool(failures))
    finally:
        store.db.rollback()
        store.db.close()


def differences(a, b, path=''):
    if type(a) is not type(b):
        yield path
    elif isinstance(a, dict):
        for key in sorted(a.keys() | b.keys()):
            child = f'{path}/{key}'
            if key not in a or key not in b:
                yield child
            else:
                yield from differences(a[key], b[key], child)
    elif isinstance(a, list):
        if len(a) != len(b):
            yield f'{path}/length'
        for n, (left, right) in enumerate(zip(a, b)):
            yield from differences(left, right, f'{path}/{n}')
    elif a != b:
        yield path


def compare(left, right):
    def records(path):
        result = {}
        with Path(path).open(encoding='utf-8') as source:
            for line in source:
                record = json.loads(line)
                key = (record['sid'], record['scope'])
                if key in result or 'error' in record:
                    raise ValueError('duplicate or failed session/scope in dump')
                result[key] = record
        return result
    a, b = records(left), records(right)
    mismatches = rows = 0
    for sid, scope in sorted(a.keys() | b.keys()):
        key = (sid, scope)
        row_count = len(a.get(key, {}).get('rows', []))
        print(f'{sid}/{scope}: rows={row_count}/{len(b.get(key, {}).get("rows", []))}')
        rows += row_count
        for path in differences(a.get(key), b.get(key), f'{sid}/{scope}'):
            if mismatches < 20:
                print('MISMATCH ' + path)  # paths only; never publish private values
            mismatches += 1
    print(f'sessions={len({sid for sid, scope in a.keys() | b.keys()})} '
          f'scopes={len(a.keys() | b.keys())} rows={rows} mismatches={mismatches}')
    return int(bool(mismatches))


# @beacon[
#   id=opc@claude_rows_compare.main,
#   slice_labels=opc-rows,
#   kind=ast,
#   comment=Offline replay proofs over a backup-API copy and read-only raw files; private JSONL dumps compare every scope and main-page agent placement without publishing bodies.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    proof = commands.add_parser('dump')
    proof.add_argument('--store', required=True)
    proof.add_argument('--raw-root', required=True)
    proof.add_argument('--source', choices=['replay', 'rows'], required=True)
    proof.add_argument('--out', required=True)
    proof.add_argument('--sessions', default='all')
    proof.add_argument('--reference-tree', type=Path)
    equal = commands.add_parser('compare')
    equal.add_argument('a')
    equal.add_argument('b')
    args = parser.parse_args(argv)
    try:
        return dump(args) if args.command == 'dump' else compare(args.a, args.b)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f'row proof failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
