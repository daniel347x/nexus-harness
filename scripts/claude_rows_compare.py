#!/usr/bin/env python3
"""Private row proofs on copies, or one read-only activation snapshot.

Replay and stored-rows sources share the pane's wire renderers, not a second projector.
Keep dumps and backup-API copies under /tmp/opencode/.
Each JSONL record is one (sid, scope): rows, main-only context, diagnostics,
witnesses, and the main scope's per-page subagent activity/registry.

``--file`` is line R1's read-only proof on a store it must never write ([ap:8QQOSQ] R1.9 item 2): the Projector
projects a sample of the store's conversations from empty sets into a private scratch rows file, then every page and
scope of the four row verbs must answer byte for byte as the inline rows do (each set's epoch aside), and the rows file
must render through the pane exactly as replay.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time


REF_FIELDS = frozenset(('recordRef', 'callRef', 'leafRef', 'sessionRef', 'scopeRef',
                        'targetRef', 'fileEpoch', 'contextIdentity'))


class Normalizer:
    """One session's opaque references, numbered in first-encounter order."""

    def __init__(self, main_positions=None):
        self.refs = {}
        self.main_positions = main_positions or {}

    def value(self, value, key=None):
        if key == 'star' and isinstance(value, dict):
            # A ☆ star: its key is canonical (kept as is); its ref wraps this page's handles, numbered like any other.
            star = {'key': value.get('key')}
            if isinstance(value.get('ref'), str) and value['ref'].startswith('r1.'):
                token = value['ref'][3:]
                backend, address, seq = json.loads(base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)))
                star['ref'] = [backend, [self.refs.setdefault(a, len(self.refs)) for a in address], seq]
            return star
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
        def _refresh(self, idx, until=None, *, _raise_revision=False):
            # One read snapshot holds the stored rows still, so _raise_revision never fires here.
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


def session_ids(store, selection):
    all_sids = {row[0] for row in store.db.execute('SELECT sid FROM sessions UNION SELECT sid FROM events')}
    sids = all_sids if selection == 'all' else set(selection.split(','))
    if not sids <= all_sids:
        raise ValueError('requested session absent from snapshot')
    return sorted(sids)


# @beacon[
#   id=opc@claude_rows_compare.write_dump,
#   slice_labels=opc-rows,
#   kind=ast,
#   comment=Walks all public scope pages and context through one replay or stored-source facade per session using the caller's existing read snapshot; records failures without publishing previews.,
# ]
def write_dump(reader, live, store, sids, source, out, unreadable=None):
    """Render one source using an already-open snapshot; never open another connection."""
    failures = 0
    previous_budget = live.DRAIN_BUDGET_SECONDS
    try:
        # Proof only: no session may be cut by a live viewer request's observer budget.
        live.DRAIN_BUDGET_SECONDS = 24 * 60 * 60
        total_rows, scopes = 0, 0
        out = Path(out)
        with out.open('w', encoding='utf-8') as output:
            out.chmod(0o600)
            for sid in sids:
                try:
                    state = store.get('sessions', sid)
                    if not state:
                        raise ValueError('events have no session record')
                    history = reader.ClaudeReader([])
                    history.host_turn_ledger = lambda *a, **kw: None
                    options = {'summary_limit': 2**60}
                    facade = (stored_facade(live, history, store, **options) if source == 'rows' else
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
                    if unreadable is not None:
                        unreadable[sid] = source + '-unreadable:' + type(error).__name__
                        print(f'{sid}: UNREADABLE {type(error).__name__}', file=sys.stderr, flush=True)
                    else:
                        print(f'{sid}: FAILED {type(error).__name__}: {error}', file=sys.stderr, flush=True)
        print(f'source={source} sessions={len(sids)} scopes={scopes} rows={total_rows} failures={failures}')
        return int(bool(failures))
    finally:
        live.DRAIN_BUDGET_SECONDS = previous_budget


def dump(args):
    directory = checked_store_dir(args.store)  # before importing or opening any Store
    tree = args.reference_tree or Path(__file__).resolve().parents[1]
    reader, live, storage = load_tree(tree)
    store = open_copy(storage.Store, directory, Path(args.raw_root).expanduser().resolve())
    try:
        return write_dump(reader, live, store, session_ids(store, args.sessions), args.source, args.out)
    finally:
        store.db.rollback()
        store.db.close()


UNNAMED_EXCLUSION_KINDS = frozenset({
    'replay-unreadable', 'rows-unreadable', 'rows-state-unreadable', 'rows-behind', 'rows-absent'})


def rows_eligibility_detail(store, sid):
    """Return (kind, reason) for sessions the pane cannot serve from rows in THIS snapshot."""
    if not store.get('sessions', sid):
        return 'session-record-unavailable', 'session-record-unavailable'
    # Check indexed stdout extents read-only, including unfinished sets. A pruned file is
    # reported as unreadable rather than disguising it as a still-running backfill.
    for generation, extent in store.db.execute(
            "SELECT generation,MAX(offset+length) FROM events WHERE sid=? "
            "AND kind='native_frame' AND stream='stdout' GROUP BY generation", (sid,)):
        try:
            with store.path(sid, generation, 'stdout').open('rb') as raw:
                if extent is not None and os.fstat(raw.fileno()).st_size < extent:
                    return 'raw-unreadable', 'raw-unreadable:short-stdout'
        except OSError as error:
            return 'raw-unreadable', 'raw-unreadable:' + type(error).__name__
    row = store.db.execute('SELECT body FROM row_sets WHERE sid=?', (sid,)).fetchone()
    if row is None:
        return 'rows-absent', 'rows-absent'
    try:
        state = json.loads(row[0])
        status, built = state['status'], state['built_through']
    except (ValueError, KeyError, TypeError):
        return 'rows-state-unreadable', 'rows-state-unreadable'
    if status != 'complete':
        return 'rows-status', 'rows-' + str(status)
    newest = store.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE sid=?', (sid,)).fetchone()[0]
    if built != newest:
        return 'rows-behind', 'rows-behind'
    return None


def rows_eligibility(store, sid):
    """Name sessions the pane cannot serve from rows in THIS snapshot, including pruned raw."""
    detail = rows_eligibility_detail(store, sid)
    return detail[1] if detail is not None else None


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def omit_unreadable(path, unreadable):
    """Remove the same explicitly named sessions from BOTH private dumps, never mismatched values."""
    filtered = path.with_suffix('.filtered')
    with path.open(encoding='utf-8') as source, filtered.open('w', encoding='utf-8') as output:
        filtered.chmod(0o600)
        for line in source:
            if json.loads(line)['sid'] not in unreadable:
                output.write(line)
    filtered.replace(path)


# @beacon[
#   id=opc@claude_rows_compare.live_read_only,
#   slice_labels=opc-rows,
#   kind=ast,
#   comment=Activation proof in one mode=ro snapshot without Store startup: names exclusions and returns exit 3 for render/state/absent/behind failures health cannot name unless comparison already failed, then rolls back.,
# ]
def live_read_only(args):
    """Read-only activation snapshot; unnamed render/row-state exclusions fail with exit 3."""
    raw_root = Path(args.raw_root).expanduser().resolve()
    directory = Path(args.store).expanduser().resolve() if args.store else raw_root
    scratch = Path('/tmp/opencode').resolve()
    if args.out_dir:
        out_dir = Path(args.out_dir).expanduser().resolve()
        if not out_dir.is_relative_to(scratch):
            raise ValueError('--out-dir must be private scratch under /tmp/opencode/')
        out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    else:
        out_dir = Path(tempfile.mkdtemp(prefix='claude-rows-activation-', dir=scratch))
    reader, live, storage = load_tree(Path(__file__).resolve().parents[1])
    # open_copy bypasses Store.__init__, opens mode=ro and begins BEFORE its first SELECT.
    # Both sources get this same Store-shaped read adapter and connection.
    store = open_copy(storage.Store, directory, raw_root)
    try:
        sids = session_ids(store, args.sessions)
        included, excluded_items = [], []
        for sid in sids:
            detail = rows_eligibility_detail(store, sid)
            if detail is None:
                included.append(sid)
            else:
                kind, reason = detail
                excluded_items.append((kind, {'sid': sid, 'reason': reason}))
                print(f'EXCLUDED {sid}: {reason}', flush=True)
        replay, rows = out_dir / 'replay.jsonl', out_dir / 'rows.jsonl'
        replay_unreadable, rows_unreadable = {}, {}
        write_dump(reader, live, store, included, 'replay', replay, replay_unreadable)
        write_dump(reader, live, store, included, 'rows', rows, rows_unreadable)
        unreadable = {**replay_unreadable, **rows_unreadable}
        unreadable_kinds = {**{sid: 'replay-unreadable' for sid in replay_unreadable},
                            **{sid: 'rows-unreadable' for sid in rows_unreadable}}
        if unreadable:
            for sid, reason in sorted(unreadable.items()):
                excluded_items.append((unreadable_kinds[sid], {'sid': sid, 'reason': reason}))
                print(f'EXCLUDED {sid}: {reason}', flush=True)
            included = [sid for sid in included if sid not in unreadable]
            for path in (replay, rows):
                omit_unreadable(path, unreadable)
        result = compare(replay, rows) if included else 1
        excluded = [item for _, item in excluded_items]
        unnamed = [item for kind, item in excluded_items if kind in UNNAMED_EXCLUSION_KINDS]
        if unnamed:
            print('FAILED: exclusions health does not name: ' + json.dumps(unnamed, sort_keys=True), flush=True)
            if result == 0:
                result = 3
        report = {'requested_sessions': len(sids), 'compared_sessions': len(included),
                  'excluded': excluded, 'replay_sha256': file_sha256(replay),
                  'rows_sha256': file_sha256(rows), 'exit': result}
        report_path = out_dir / 'snapshot-report.json'
        with report_path.open('w', encoding='utf-8') as output:
            report_path.chmod(0o600)
            json.dump(report, output, indent=2)
            output.write('\n')
        print('SNAPSHOT ' + json.dumps(report, sort_keys=True), flush=True)
        print(f'private outputs: {out_dir}', flush=True)
        return result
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


# ------------------------------------------------------------------- line R1: the rows file against inline rows

def verb_walk(call, by_origin_rows=None):
    """Every page and scope of the four row verbs followed to their ends, plus their error replies, as
    ``(name, params, reply)``; ``call(name, **params)`` answers one verb, an error becomes ``{error, message}``.
    ``by_origin_rows`` bounds the exact-origin lookups per scope (evenly spaced; None: every row). A continuation that
    makes no progress ends its walk, so a wrong reply can never loop."""
    def ask(name, **params):
        return _ask(call, name, params)

    head = ask('rows', limit=1)
    yield 'rows', {'limit': 1}, head
    for scope in sorted(head.get('counts') or {}):
        yield 'rows', {'scope': scope}, ask('rows', scope=scope)
        start, origins = 0, []
        while start is not None:
            page = ask('rows', scope=scope, from_seq=start, limit=7)
            yield 'rows', {'scope': scope, 'from_seq': start, 'limit': 7}, page
            origins.extend(row['origin'] for row in page.get('rows') or ())
            start = page.get('next_from_seq') if (page.get('next_from_seq') or 0) > start else None
        if by_origin_rows is not None and len(origins) > by_origin_rows:
            step = len(origins) / by_origin_rows
            origins = [origins[int(n * step)] for n in range(by_origin_rows)]
        for origin in origins:
            yield 'rows', {'by_origin': origin, 'scope': scope}, ask('rows', by_origin=origin, scope=scope)
        point = [0, -1]
        while point is not None:
            page = ask('rows_changed', scope=scope, since_changed=point[0], after_seq=point[1], limit=5)
            yield 'rows_changed', {'scope': scope, 'since_changed': point[0], 'after_seq': point[1], 'limit': 5}, page
            following = page.get('next') if page.get('has_more') else None
            point = following if following is not None and list(following) > list(point) else None
        yield 'row_diagnostics', {'scope': scope, 'limit': 500}, ask('row_diagnostics', scope=scope, limit=500)
    window = [-1, None]
    while window is not None:
        page = ask('rows', agent_window=window, limit=4)
        yield 'rows', {'agent_window': window, 'limit': 4}, page
        after = page.get('next_after_ordinal')
        window = [after, None] if after is not None and after > window[0] else None
    yield 'row_witnesses', {}, ask('row_witnesses')
    offset = 0
    while offset is not None:
        page = ask('row_diagnostics', offset=offset, limit=3)
        yield 'row_diagnostics', {'offset': offset, 'limit': 3}, page
        offset = page.get('next_offset') if (page.get('next_offset') or 0) > offset else None
    for params in ({'from_seq': 1, 'by_origin': 'x'}, {'from_seq': -1}, {'agent_window': [5, 1]},
                   {'scope': 'main', 'agent_window': [-1, None]}):
        yield 'rows', params, ask('rows', **params)
    yield 'rows_changed', {'limit': 'many'}, ask('rows_changed', limit='many')


def _ask(call, name, params):
    try:
        value = call(name, **params)
    except Exception as error:
        value = {'error': type(error).__name__, 'message': str(error)}
    return json.loads(json.dumps(value))


def _without_epoch(value):
    if isinstance(value, dict) and 'epoch' in value:
        value = {k: v for k, v in value.items() if k != 'epoch'}
    return value


def verb_compare(expected, actual, by_origin_rows=None, keep=10):
    """One conversation, byte for byte: every call of ``expected``'s walk is asked of ``actual`` and both replies are
    compared as JSON text (key order included) with the set's epoch removed, the one value R1.5 lets differ for a set
    the Projector started empty. Answers ``(calls, mismatches, paths)``; paths name keys, never values."""
    calls = mismatches = 0
    paths = []
    for name, params, value in verb_walk(expected, by_origin_rows):
        other = _ask(actual, name, params)
        calls += 1
        left, right = _without_epoch(value), _without_epoch(other)
        if json.dumps(left, ensure_ascii=False) != json.dumps(right, ensure_ascii=False):
            mismatches += 1
            if len(paths) < keep:
                shown = {k: ('<origin>' if k == 'by_origin' else v) for k, v in params.items()}
                found = list(differences(left, right))[:4] or ['(key order)']
                paths.append(f'{name} {json.dumps(shown, sort_keys=True)}: {" ".join(found)}')
    return calls, mismatches, paths


def _read_only(store_type, path, **attributes):
    """A Store-shaped read-only stand-in on ``host.sqlite3`` (mode=ro, query_only, autocommit), never Store's writing
    constructor; ``rows_projection`` and ``rows_path`` choose how projector.answer reads it."""
    class ReadOnlyStore(store_type):
        def __init__(self):
            self.root = path
            self.db = sqlite3.connect((path / 'host.sqlite3').as_uri() + '?mode=ro', uri=True, isolation_level=None,
                                      check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.execute('PRAGMA query_only=1')
            self.identity = self.db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]
            self.dirty, self.depth = {}, 0
            self.__dict__.update(attributes)

    return ReadOnlyStore()


def _closed(store):
    reader = getattr(store, '_rows_file_reader', None)
    if reader is not None and reader[1] is not None:
        reader[1].db.close()
    store.db.close()


def proof_heads(db, sid):
    """One snapshot of both files for one conversation, on a connection with the rows file as main and the store
    attached: ``(newest event, legacy (status, built_through, epoch), rows file (status, built_through, epoch))``."""
    def head(row):
        if row is None:
            return None
        try:
            body = json.loads(row[0])
            return body.get('status'), body.get('built_through'), body.get('epoch')
        except ValueError:
            return 'unparsable', None, None
    db.execute('BEGIN')
    try:
        newest = db.execute('SELECT COALESCE(MAX(seq),0) FROM store.events WHERE sid=?', (sid,)).fetchone()[0]
        legacy = head(db.execute('SELECT body FROM store.row_sets WHERE sid=?', (sid,)).fetchone())
        filed = head(db.execute('SELECT body FROM main.row_sets WHERE sid=?', (sid,)).fetchone())
    finally:
        db.execute('ROLLBACK')
    return newest, legacy, filed


def proof_sample(store, args):
    """The conversations to prove: ``--sessions`` (a list, or all), and ``--sample N`` more chosen by sha256(sid) among
    sets that are eligible, idle and at most ``--max-events`` long, so a rerun proves the same ones."""
    explicit = [] if args.sample is not None and args.sessions == 'all' else session_ids(store, args.sessions)
    chosen = list(explicit)
    if args.sample:
        candidates = sorted((row[0] for row in store.db.execute("SELECT sid FROM row_sets WHERE sid!=''")),
                            key=lambda sid: hashlib.sha256(sid.encode()).hexdigest())
        picked = 0
        for sid in candidates:
            if picked >= args.sample:
                break
            if sid in chosen or rows_eligibility(store, sid) is not None or file_reason(store, sid, args):
                continue
            if store.db.execute('SELECT COUNT(*) FROM events WHERE sid=?', (sid,)).fetchone()[0] > args.max_events:
                continue
            chosen.append(sid)
            picked += 1
    return chosen


def file_reason(store, sid, args):
    """Why the file proof leaves an eligible conversation out: 'tombstone' (a forgotten record, which the Projector
    never projects or seeds, so file and inline both answer its legacy set), or 'live' while its newest event is
    younger than ``--idle-seconds`` (0: no bound), since it may move under the proof."""
    archived = store.db.execute("SELECT json_extract(record,'$.archived') FROM sessions WHERE sid=?", (sid,)).fetchone()
    if archived is not None and archived[0] not in (None, 0):
        return 'tombstone'
    if not args.idle_seconds:
        return None
    newest = store.db.execute('SELECT time FROM events WHERE sid=? ORDER BY seq DESC LIMIT 1', (sid,)).fetchone()
    return 'live' if newest is None or newest[0] is None or time.time() - newest[0] < args.idle_seconds else None


def dump_each(reader, live, open_store, sids, source, out, unreadable):
    """write_dump one conversation at a time, each in its own short read snapshot (the store's log is never held for a
    whole sample), into one private dump."""
    failures = 0
    out = Path(out)
    part = out.with_suffix('.part')
    with out.open('w', encoding='utf-8') as output:
        out.chmod(0o600)
        for sid in sids:
            store = open_store()
            try:
                failures += write_dump(reader, live, store, [sid], source, part, unreadable)
            finally:
                store.db.rollback()
                store.db.close()
            output.write(part.read_text(encoding='utf-8'))
            part.unlink()
    return int(bool(failures))


# @beacon[
#   id=opc@claude_rows_compare.file_read_only,
#   slice_labels=opc-rows,
#   kind=ast,
#   comment=Line R1's live proof, read-only (R1.9 item 2): the Projector projects a sample of the store's conversations from empty sets into a private scratch rows_path, never the store's folder; every page and scope of the four verbs then answers byte for byte as inline, epoch aside, checked in lockstep with a before/after snapshot of both files; and the rows file renders through the pane as replay. Moved or ineligible sessions are named, never compared.,
# ]
def file_read_only(args):
    """Line R1's read-only live proof: exit 0 equal, 1 a mismatch or a set the Projector could not finish."""
    root = Path(args.raw_root).expanduser().resolve()
    if args.store and Path(args.store).expanduser().resolve() != root:
        raise ValueError('--file reads the store and its raw frames from one root: --store must equal --raw-root')
    scratch = Path('/tmp/opencode').resolve()
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else Path(
        tempfile.mkdtemp(prefix='claude-rows-file-', dir=scratch))
    if not out_dir.is_relative_to(scratch):
        raise ValueError('--out-dir must be private scratch under /tmp/opencode/')
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    rows_path = out_dir / 'rows.sqlite3'
    if any(out_dir.glob('rows.sqlite3*')):
        raise ValueError('--out-dir already holds a rows file: each proof projects into a fresh one')
    tree = Path(__file__).resolve().parents[1]
    reader, live, storage = load_tree(tree)
    projector = importlib.import_module('claude_headless.projector')
    if not Path(projector.__file__).resolve().is_relative_to(tree):
        raise ValueError('reference-tree import was shadowed by an already imported module')
    store = open_copy(storage.Store, root, root)  # mode=ro, one snapshot for choosing
    try:
        sids = proof_sample(store, args)
        included, excluded = [], []
        for sid in sids:
            reason = rows_eligibility(store, sid) or file_reason(store, sid, args)
            if reason is None:
                included.append(sid)
            else:
                excluded.append({'sid': sid, 'reason': reason})
                print(f'EXCLUDED {sid}: {reason}', flush=True)
    finally:
        store.db.rollback()
        store.db.close()
    events, started = 0, time.time()
    numbers = projector.main(None, {'root': str(root), 'rows_path': str(rows_path), 'sessions': included,
                                    'until_idle': True}) if included else None
    projected_s = round(time.time() - started, 3)
    inline = _read_only(storage.Store, root, rows_projection='inline')
    filed = _read_only(storage.Store, root, rows_projection='file', rows_path=rows_path)
    heads = projector.open_read(root, rows_path) if included else None
    failed, compared, verb_calls, verb_mismatches = [], [], 0, 0
    try:
        for sid in included:
            eid = 'cc-' + sid
            before = proof_heads(heads, sid)
            newest, legacy, file_set = before
            events += heads.execute('SELECT COUNT(*) FROM store.events WHERE sid=?', (sid,)).fetchone()[0]
            if file_set is None or file_set[0] != 'complete':
                why = 'file-' + (file_set[0] if file_set else 'absent')
                failed.append({'sid': sid, 'reason': why})
                print(f'FAILED {sid}: {why}', flush=True)
                continue
            moved = ('moved:legacy' if legacy is None or legacy[0] != 'complete' or legacy[1] != newest else
                     'moved:events' if file_set[1] != newest else None)
            if moved:
                excluded.append({'sid': sid, 'reason': moved})
                print(f'EXCLUDED {sid}: {moved} newest={newest} legacy={legacy[:2] if legacy else None} '
                      f'file={file_set[:2]}', flush=True)
                continue

            def inline_call(name, **params):
                inline.db.execute('BEGIN')
                try:
                    return projector.answer(inline, name, {'execution_id': eid, **params})
                finally:
                    inline.db.execute('ROLLBACK')

            def file_call(name, **params):
                return projector.answer(filed, name, {'execution_id': eid, **params})

            calls, mismatches, paths = verb_compare(inline_call, file_call, args.by_origin_rows)
            if proof_heads(heads, sid) != before:
                excluded.append({'sid': sid, 'reason': 'moved:during-walk'})
                print(f'EXCLUDED {sid}: moved:during-walk', flush=True)
                continue
            verb_calls += calls
            verb_mismatches += mismatches
            compared.append(sid)
            print(f'{sid}: verbs calls={calls} mismatches={mismatches} epoch_same={legacy[2] == file_set[2]}', flush=True)
            for path in paths:
                print(f'MISMATCH {sid} {path}', flush=True)
    finally:
        if heads is not None:
            heads.close()
        _closed(inline)
        _closed(filed)
    wire = None
    if compared:
        replay, rows = out_dir / 'replay.jsonl', out_dir / 'file.jsonl'
        unreadable = {}
        dump_each(reader, live, lambda: open_copy(storage.Store, root, root), compared, 'replay', replay, unreadable)

        def file_store():
            class FileCopyStore(storage.Store):
                """The rows file as main and the store attached read-only (projector.open_read): the row tables
                resolve in the rows file, events, sessions and receipts in the store."""
                def __init__(self):
                    self.root = root
                    self.db = projector.open_read(root, rows_path)
                    self.db.execute('BEGIN')
                    self.identity = self.db.execute("SELECT value FROM store.meta WHERE key='identity'").fetchone()[0]
                    self.dirty = {}
            return FileCopyStore()

        dump_each(reader, live, file_store, compared, 'rows', rows, unreadable)
        if unreadable:
            for sid, reason in sorted(unreadable.items()):
                failed.append({'sid': sid, 'reason': reason})
                print(f'FAILED {sid}: {reason}', flush=True)
            for path in (replay, rows):
                omit_unreadable(path, unreadable)
        wire = {'sessions': len(set(compared) - set(unreadable)), 'exit': compare(replay, rows),
                'replay_sha256': file_sha256(replay), 'file_sha256': file_sha256(rows)}
    result = int(bool(failed or verb_mismatches or not compared or (wire and wire['exit'])))
    # What the Projector made lives beside the scratch rows_path; the store's folder must hold no rows file of ours.
    beside_store = sorted(p.name for p in root.glob('rows.sqlite3*'))
    report = {'requested_sessions': len(sids), 'projected_sessions': len(included), 'compared_sessions': len(compared),
              'events': events, 'excluded': excluded, 'failed': failed, 'projector': numbers,
              'projected_seconds': projected_s, 'verbs': {'calls': verb_calls, 'mismatches': verb_mismatches},
              'wire': wire, 'rows_files_beside_store': beside_store, 'rows_path': str(rows_path), 'exit': result}
    report_path = out_dir / 'file-report.json'
    with report_path.open('w', encoding='utf-8') as output:
        report_path.chmod(0o600)
        json.dump(report, output, indent=2)
        output.write('\n')
    print('FILE ' + json.dumps({k: v for k, v in report.items() if k != 'excluded'}, sort_keys=True), flush=True)
    print(f'private outputs: {out_dir}', flush=True)
    return result


# @beacon[
#   id=opc@claude_rows_compare.main,
#   slice_labels=opc-rows,
#   kind=ast,
#   comment=Copy proofs, the single-snapshot read-only activation check, and line R1's read-only file proof (--file); private JSONL dumps compare every scope and main-page agent placement without publishing bodies.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live-read-only', action='store_true')
    parser.add_argument('--file', action='store_true',
                        help="line R1's proof: the Projector's rows file against the inline rows, read-only")
    parser.add_argument('--store', help='activation snapshot DB directory; defaults to --raw-root')
    parser.add_argument('--raw-root', help='activation snapshot raw state directory')
    parser.add_argument('--sessions', default='all')
    parser.add_argument('--sample', type=int, help='--file: this many more sessions, chosen by sha256(sid)')
    parser.add_argument('--max-events', type=int, default=60000, help='--file --sample: longest session sampled')
    parser.add_argument('--idle-seconds', type=float, default=600.0,
                        help='--file: exclude a session whose newest event is younger (0: none)')
    parser.add_argument('--by-origin-rows', type=int, default=50,
                        help='--file: exact-origin lookups per scope (0: every row)')
    parser.add_argument('--out-dir', help='activation dumps/report under /tmp/opencode/ (private)')
    commands = parser.add_subparsers(dest='command')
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
    if args.file:
        if args.live_read_only or args.command or not args.raw_root:
            parser.error('--file needs --raw-root, no subcommand and not --live-read-only')
        args.by_origin_rows = args.by_origin_rows or None
    elif args.live_read_only:
        if args.command or not args.raw_root:
            parser.error('--live-read-only needs --raw-root and no subcommand')
    elif args.command is None or args.out_dir:
        parser.error('choose dump, compare, --live-read-only or --file')
    try:
        if args.file:
            return file_read_only(args)
        if args.live_read_only:
            return live_read_only(args)
        return dump(args) if args.command == 'dump' else compare(args.a, args.b)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f'row proof failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
