"""Line A's live-store comparison (contract rev 1 [ap:HHYXMF] §4, §8, §11): the Catalog's answers against today's, on
a scratch copy of the live store's small tables, the live store itself opened read-only and never written.

    python3 -I scripts/claude_catalog_compare.py --scratch /home/me/oc-scratch-line-a/compare
    (not an oc_* script: oc.sh does not launch it)

It opens ``host.sqlite3`` with ``mode=ro`` and ``query_only``, copies only ``sessions`` and the few rows today's answers
read (``meta``; each record's pending recovery, last receipt and newest background result) into a scratch store on
ext4, builds the cards there with the Catalog's own first build (timed: total and longest step), and compares on that
copy: v1 ``list`` over a matrix of selections (every page), ``state`` on a sample, ``program_activity``,
``window_for`` against ``oc_claude.known_window``'s rule (with the stated exception counted and every model key whose
records disagree on the window), quota candidates against every record and against today's default window, kept
tombstones (excluded from ``live``), and ``inventory by fault`` against ``oc_claude._seat_phase_typed``'s durability-failure
rule.
Prints one JSON report; exit 0 when every comparison holds, 3 otherwise.
"""
import argparse
import json
import os
import sqlite3
import sys
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
LIVE = Path.home() / '.local/state/opencode-companion/claude-headless/host.sqlite3'


def copy_store(live, scratch):
    """The live store's small tables into a scratch Store (one read-only snapshot; the live file is never written)."""
    from claude_headless.store import Store
    source = sqlite3.connect(f'file:{live}?mode=ro', uri=True)
    source.execute('PRAGMA query_only=1')
    source.execute('BEGIN')
    store = Store(scratch)
    sessions = source.execute('SELECT sid, record FROM sessions ORDER BY rowid').fetchall()
    store.db.executemany('INSERT OR REPLACE INTO sessions VALUES (?,?)', sessions)
    store.db.executemany('INSERT OR REPLACE INTO meta VALUES (?,?)',
                         source.execute("SELECT key, value FROM meta WHERE key NOT IN ('identity')").fetchall())
    for sid, text in sessions:
        try:
            record = json.loads(text)
        except ValueError:
            continue
        rows = source.execute('SELECT * FROM results WHERE sid=? AND background=1 AND body IS NOT NULL '
                              'ORDER BY seq DESC LIMIT 1', (sid,)).fetchall()
        store.db.executemany('INSERT OR REPLACE INTO results VALUES (?,?,?,?,?)', rows)
        if record.get('last_input_uuid'):
            store.db.executemany('INSERT OR REPLACE INTO receipts VALUES (?,?,?)', source.execute(
                'SELECT * FROM receipts WHERE sid=? AND mid=?', (sid, record['last_input_uuid'])).fetchall())
        if record.get('pending_recovery'):
            store.db.executemany('INSERT OR REPLACE INTO recoveries VALUES (?,?,?)', source.execute(
                'SELECT * FROM recoveries WHERE sid=?', (sid,)).fetchall())
    store.db.commit()
    source.rollback()
    source.close()
    return store


def stand_in(store, now):
    return types.SimpleNamespace(store=store, sessions={}, monotonic=time.monotonic, collection_threshold=10800,
                                 health_parts=[], serve_parts=[], list_cursor_scope='compare',
                                 supervisor=types.SimpleNamespace(clock=lambda: now, attention_for=lambda sid: []))


def compare(args):
    from claude_headless import catalog
    from claude_headless.catalog import cards as card_writer, questions, rules
    from claude_headless.host import list_view
    from claude_headless.settlement import RECONNECT_POLICY
    from claude_headless.store import Store
    now = time.time()
    store = copy_store(Path(args.store), Path(args.scratch))
    host = stand_in(store, now)
    attached = catalog.attach(host)
    steps, started = [], time.monotonic()
    while attached.has_work():
        began = time.monotonic()
        attached.step()
        steps.append(time.monotonic() - began)
    report = {'records': store.db.execute('SELECT count(*) FROM sessions').fetchone()[0],
              'first_build': {'seconds': round(time.monotonic() - started, 3), 'steps': len(steps),
                              'longest_step_ms': round(max(steps or [0]) * 1000, 2)}, 'failures': []}
    records = [(sid, record, text) for sid, record, text in store.session_records()]
    by_id = {record['native_uuid']: record for _, record, _ in records}

    def answer(record):
        return {**Store.fresh(record), 'reconnect_policy': RECONNECT_POLICY, 'supervision_attention': None}

    def old_list(params):
        return list_view([record for _, record, _ in records], params, now=now, answer=answer, cursor_scope='compare')

    def new_list(params):
        return catalog.list_v1(store.db, params, now=now, cursor_scope='compare')

    def walk(view, params):
        pages, cursor = [], None
        while True:
            page = view({**params, 'paged': True, 'cursor': cursor})
            pages.append(page)
            if not page['has_more']:
                return pages
            cursor = page['cursor']
    cores = sorted({rules.program_of(r) for r in by_id.values()} - {None})[:5]
    sockets = sorted({rules.socket_core(r.get('socket')) for r in by_id.values()} - {None})[:3]
    matrix = [{}, {'all': True}, {'summary': True}, {'live': True}, {'role': 'Manager'},
              {'role': 'Manager', 'summary': True}, {'programs': cores}, {'window_days': 1}, {'window_days': 30},
              {'execution_ids': [r['execution_id'] for r in list(by_id.values())[:50]]}] + \
             [{'socket': f'[ap:{core}]', 'all': True} for core in sockets]
    listed = 0
    for params in matrix:
        same = json.dumps(new_list(params)) == json.dumps(old_list(params))
        pages = walk(new_list, params) == walk(old_list, params)
        listed += 1
        if not (same and pages):
            report['failures'].append({'list': params, 'unpaged_equal': same, 'pages_equal': pages})
    report['list_selections_compared'] = listed
    sample = list(by_id)[::max(1, len(by_id) // 200)]
    states = 0
    for sid in sample:
        old = {**answer(by_id[sid]), 'last_synthetic_result': store.last_background_result(sid)}
        if json.dumps(catalog.state_v1(store.db, {'execution_id': sid}, now=now)) != json.dumps(old):
            report['failures'].append({'state': sid})
        states += 1
    report['state_compared'] = states
    from claude_headless.host import program_activity
    for since in (0, int((now - 86400) * 1000), int((now - 7 * 86400) * 1000)):
        if catalog.program_activity_v1(store.db, {'since': since}, now=now) != program_activity(
                store.cached_sessions(), {'since': since}, now=now):
            report['failures'].append({'program_activity': since})
    report['kept_tombstones'] = sum(1 for r in by_id.values() if r.get('archived') and rules.is_kept(r))
    # The Catalog's fault column against the one rule that sets it, the Claude adapter's record classifier (private to
    # it): a compare of one raw fact on stored records, not a turn end. seat_turn.turn_end is not the rule here: it
    # answers an archived record `gone` before any fault, and the compare needs the classifier's own reading.
    from oc_claude import _seat_phase_typed as seat_phase
    faulted = sorted(sid for sid, r in by_id.items() if rules.has_fault(r) and seat_phase(r)[0] == 'unknown')
    by_fault = sorted(row['native_uuid'] for row in catalog.inventory(store.db, by='fault', fields='record',
                                                                      limit=100)['rows'])
    report['fault'] = {'inventory_by_fault': len(by_fault), 'seat_phase_unknown_by_failure': len(faulted),
                       'equal': by_fault == faulted}
    if by_fault != faulted:
        report['failures'].append({'fault': 'inventory by fault differs from seat_phase'})
    report['window_for'] = windows(store, by_id, now)
    report['quota'] = quotas(store, by_id, now)
    for key in ('window_for', 'quota'):
        report['failures'].extend(report[key].pop('failures', []))
    return report


def windows(store, by_id, now):
    """window_for (index path, no own record) against known_window's rule over every record, per model name."""
    from claude_headless.catalog import questions, v1
    from claude_headless.controls import compare_model
    names = sorted({name for r in by_id.values() for name in (r.get('context_windows') or {})})
    asked = names + ['opus', 'haiku', 'sonnet', 'fable'] + sorted({r.get('requested_model') for r in by_id.values()
                                                                    if isinstance(r.get('requested_model'), str)})
    rows = sorted(by_id.values(), key=lambda r: r['native_uuid'])  # known_window walks list_all(all=True): id order
    context = v1.Context(store.db, now=now)
    result, failures, exception = {'asked': len(set(asked)), 'disagreeing_keys': {}}, [], []
    for name in names:
        seen = sorted({w for r in rows for k, w in (r.get('context_windows') or {}).items()
                       if k == name and type(w) is int and w > 0})
        if len(seen) > 1:
            result['disagreeing_keys'][name] = {str(w): sum(1 for r in rows if (r.get('context_windows') or {})
                                                            .get(name) == w) for w in seen}
    for model in sorted(set(asked)):
        today = next((w for r in rows for k, w in (r.get('context_windows') or {}).items()
                      if type(w) is int and w > 0 and compare_model(model, k) == 'match'), None)
        mine = questions._window_for(context, model, None)
        if today != mine:
            (exception if mine is None else failures).append({'model': model, 'today': today, 'catalog': mine})
    result['stated_exception'] = exception
    result['differs'] = failures
    return {**result, 'failures': [{'window_for': f} for f in failures]}


def quotas(store, by_id, now):
    """quota_snapshot on the Catalog's candidates against every record and against today's default window."""
    import oc_backend
    from claude_headless import catalog
    from claude_headless.catalog import rules
    from claude_headless.host import list_view
    every = sorted(by_id.values(), key=lambda r: r['native_uuid'])
    window = list_view(every, {}, now=now)
    accounts = {json.dumps({k: (r.get('account') or {}).get(k) for k in ('label', 'epoch', 'identity', 'config_dir')},
                           sort_keys=True) for r in every if isinstance(r.get('account'), dict)}
    out, failures = {'accounts': len(accounts), 'stored_differs': [], 'stored_window_differs': []}, []
    answer = catalog.quota(store.db)
    for text in sorted(accounts):
        account = json.loads(text)
        snap = lambda rows: oc_backend.quota_snapshot(rows, now=now, login_at=0, account=account)  # noqa: E731
        mine, all_records, today = snap(answer['stored']), snap(every), snap(window)
        if mine != all_records:
            out['stored_differs'].append(account['label'] + ':' + str(account['epoch']))
        if all_records != today:
            out['stored_window_differs'].append(account['label'] + ':' + str(account['epoch']))
    bindings = {json.dumps(r['credential_binding'], sort_keys=True): r for r in every
                if isinstance(r.get('credential_binding'), dict) and r['credential_binding'].get('mode') == 'annual_oauth'}
    out['annual'] = []
    for text, sample in sorted(bindings.items()):
        binding = json.loads(text)
        found = catalog.quota(store.db, annual={'label': binding['label'], 'revision': binding['revision']})['annual']
        rows = found['frames'] + [{'execution_id': 'binding', 'generation': 1, 'account': {'label': binding['label']},
                                   'credential_binding': b} for b in found['bindings']]
        account = sample.get('account') or {}
        mine = oc_backend._annual_quota_snapshot(rows, now, account, binding)
        theirs = oc_backend._annual_quota_snapshot(every, now, account, binding)
        today = oc_backend._annual_quota_snapshot(window, now, account, binding)
        out['annual'].append({'revision': binding['revision'][:8], 'equal_all': mine == theirs,
                              'equal_window': theirs == today, 'any_ready': found['any_ready']})
    failures += [{'quota': 'stored', 'account': a} for a in out['stored_differs']]
    failures += [{'quota': 'annual', 'revision': a['revision']} for a in out['annual'] if not a['equal_all']]
    return {**out, 'failures': failures}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--store', default=str(LIVE), help='the live host.sqlite3 (opened read-only)')
    parser.add_argument('--scratch', required=True, help='an empty ext4 folder for the copy (removed by you)')
    args = parser.parse_args(argv)
    if Path(args.scratch).exists() and any(Path(args.scratch).iterdir()):
        parser.error('--scratch must be a new or empty folder')
    report = compare(args)
    print(json.dumps(report, indent=1, sort_keys=True, default=str))
    return 0 if not report['failures'] else 3


if __name__ == '__main__':
    sys.exit(main())
