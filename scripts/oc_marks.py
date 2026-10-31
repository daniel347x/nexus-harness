"""One-time, re-runnable three-way cut-over of marks into the Manager Library.

The Conductor runs --no-lineage, restarts the pane, then runs plain cutover.
Old WSL files are read only. A new computer copies the Library instead; only a
machine that never had a star list uses --fresh-start. No rollback or retries.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time

import mark_files
import oc_history_settings


LEGACY_STATE = '~/.local/state/opencode-companion'
STORE_ORDER = ('stars', 'showcase', 'names', 'first_messages', 'view_roots', 'cards', 'seals')
PAYLOADS = {'stars': 'pins', 'showcase': 'showcase', 'names': 'names', 'first_messages': 'messages'}
CARD_NAME = re.compile(r'[A-Z0-9]{6}\.json\Z')
MISSING = object()
STEP_ZERO = "pgrep -af 'oc_history.py|oc_starred.py|oc_seal.py' | grep -v -e pgrep -e 'grep -v'"


def _relative(name):
    filename = oc_history_settings.MARK_FILES[name]
    return Path(filename) if name == 'seals' else Path('transcription-pane') / filename


def _document_snapshot(path):
    """Adapt the shared JSON reader to also retain exact bytes from one inode.

    The old pane's names/first-message/View writers do not take the new flock.
    Pinning their read-only inode keeps the parsed snapshot and recorded base
    together even if the old pane atomically replaces its pathname between reads.
    JSON classification belongs only to mark_files.read_document, not this adapter.
    oc.sh runs in WSL, where /proc/self/fd exposes that same open inode.
    """
    path = Path(path)
    try:
        stream = path.open('rb')
    except FileNotFoundError:
        return None, {}
    with stream:
        inode = Path(f'/proc/self/fd/{stream.fileno()}')
        state, data, error = mark_files.read_document(inode)
        if state != 'ok':
            if state == 'unreadable':
                raise OSError(f'{path}: {error}') from error
            raise ValueError(f'{path}: {state}: {error}')
        raw = stream.read()
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected a JSON object')
    return raw, data


def _mapping(document, key):
    values = document.get(key, {})
    if not isinstance(values, dict):
        raise ValueError(f'{key}: expected a JSON object')
    return values


def _values(name, document):
    if name == 'stars':
        values = {key: ('retained', entry) for key, entry in _mapping(document, 'retained').items()}
        values.update({key: ('pins', entry) for key, entry in _mapping(document, 'pins').items()})
        return values  # active wins if an input has the key in both sections
    if name == 'view_roots':
        roots = document.get('roots', [])
        if not isinstance(roots, list) or any(not isinstance(r, dict) or not isinstance(r.get('key'), str) for r in roots):
            raise ValueError('roots: expected objects with keys')
        values = {root['key']: root for root in roots}
        if 'limit' in document:
            values['limit'] = document['limit']
        return values
    return dict(_mapping(document, PAYLOADS[name]))


def _lineaged(document):
    value = document.get('lineage')
    return (isinstance(value, dict) and isinstance(value.get('from'), str)
            and bool(value['from']) and type(value.get('at')) in (int, float))


def _merge(base, source, library, *, cards=False):
    """Merge keyed snapshots; missing differs from null, and presence wins conflicts."""
    result = dict(library)
    taken, applied, conflicts = set(), 0, []
    keys = dict.fromkeys([*library, *source, *base])
    for key in keys:
        old, incoming, current = base.get(key, MISSING), source.get(key, MISSING), library.get(key, MISSING)
        if incoming == current or incoming == old:
            continue
        if current == old:
            chosen = current if cards and incoming is MISSING else incoming
        else:
            conflicts.append(key)
            chosen = incoming if current is MISSING else current
            if cards and current is not MISSING and incoming is not MISSING:
                stamps = [value for value in (current.get('resumed_at'), incoming.get('resumed_at')) if value is not None]
                if stamps:
                    chosen = {**current, 'resumed_at': max(stamps)}
        if chosen != current:
            applied += 1
            if chosen is MISSING:
                result.pop(key, None)
            else:
                result[key] = chosen
                if chosen == incoming:
                    taken.add(key)
    return result, {'taken_from_wsl': len(taken), 'wsl_changes_applied': applied, 'conflicts': conflicts}, taken


def _shape(name, values, current, *, no_lineage, clock):
    if name == 'stars':
        document = {'schemaVersion': 1, 'pins': {key: value[1] for key, value in values.items() if value[0] == 'pins'}}
        retained = {key: value[1] for key, value in values.items() if value[0] == 'retained'}
        if retained:
            document['retained'] = retained
        if 'lineage' in current:
            document['lineage'] = current['lineage']
        if not no_lineage and not _lineaged(current):
            document['lineage'] = {'from': 'cutover', 'at': clock()}
        return document
    if name == 'view_roots':
        return {'schemaVersion': 1, 'limit': values.get('limit', 30),
                'roots': [value for key, value in values.items() if key != 'limit']}
    return {'schemaVersion': 1, PAYLOADS[name]: values}


def _count(name, values):
    return len(values) - (name == 'view_roots' and 'limit' in values)


def _bytes(document, *, card=False):
    return (json.dumps(document, ensure_ascii=False, indent=1) + ('\n' if card else '')).encode('utf-8')


def _json_step(name, settings, state_root, row, *, no_lineage, clock):
    source = state_root / _relative(name)
    path = Path(settings.mark_path(name))
    base_path = Path(settings.cutover_dir) / 'base' / _relative(name)
    with mark_files.locked(settings.mark_lock(name)):
        row['step'] = 'read source'
        source_bytes, source_document = _document_snapshot(source)
        if source_bytes is None:
            row['status'], row['wsl_entries'] = 'no source', 0
            return
        row['step'] = 'read Library'
        library_bytes, library_document = _document_snapshot(path)
        row['step'] = 'read base'
        base_bytes, base_document = _document_snapshot(base_path)
        row['step'] = 'merge'
        incoming, current, base = _values(name, source_document), _values(name, library_document), _values(name, base_document)
        merged, stats, _ = _merge(base, incoming, current)
        document = _shape(name, merged, library_document, no_lineage=no_lineage, clock=clock)
        row.update(stats, wsl_entries=_count(name, incoming), library_before=_count(name, current),
                   library_after=_count(name, merged))
        if library_bytes is None or document != library_document:
            row['step'] = 'Library publish attempted; base not advanced'
            mark_files.publish(path, _bytes(document))
            row['changed'] = True
            row['step'] = 'Library published; base not advanced'
        else:
            row['step'] = 'Library unchanged; base not advanced'
        if source_bytes != base_bytes:
            mark_files.publish(base_path, source_bytes)
            row['base_changed'] = True
        row['step'], row['status'] = 'complete', 'merged'


def _card_files(folder):
    try:
        return {path.stem: path for path in folder.iterdir() if CARD_NAME.fullmatch(path.name)}
    except FileNotFoundError:
        return None


def _cards_step(settings, state_root, row):
    source_folder = state_root / _relative('cards')
    library_folder = Path(settings.mark_path('cards'))
    base_folder = Path(settings.cutover_dir) / 'base' / _relative('cards')
    source_files = _card_files(source_folder)
    if source_files is None:
        row['status'], row['wsl_entries'] = 'no source', 0
        return
    current_files, base_files = _card_files(library_folder) or {}, _card_files(base_folder) or {}
    row.update(wsl_entries=len(source_files), library_before=len(current_files), files=[])
    for core in sorted(source_files.keys() | current_files.keys() | base_files.keys()):
        file_row = {'core': core, 'step': 'read source', 'status': 'merged'}
        row['files'].append(file_row)
        try:
            with mark_files.locked(Path(settings.mark_lock('cards')) / f'{core}.lock'):
                source_path, library_path, base_path = (folder / f'{core}.json' for folder in
                                                       (source_folder, library_folder, base_folder))
                source_bytes, incoming = _document_snapshot(source_path)
                file_row['step'] = 'read Library'
                library_bytes, current = _document_snapshot(library_path)
                file_row['step'] = 'read base'
                base_bytes, old = _document_snapshot(base_path)
                file_row['step'] = 'merge'
                merged, stats, taken = _merge({core: old} if base_bytes is not None else {},
                    {core: incoming} if source_bytes is not None else {},
                    {core: current} if library_bytes is not None else {}, cards=True)
                row['taken_from_wsl'] += stats['taken_from_wsl']
                row['wsl_changes_applied'] += stats['wsl_changes_applied']
                row['conflicts'].extend(stats['conflicts'])
                if core in merged and (library_bytes is None or merged[core] != current):
                    file_row['step'] = 'Library publish attempted; base not advanced'
                    mark_files.publish(library_path, source_bytes if core in taken else _bytes(merged[core], card=True))
                    row['changed'] = True
                    file_row['step'] = 'Library published; base not advanced'
                else:
                    file_row['step'] = 'Library unchanged; base not advanced'
                if source_bytes != base_bytes:
                    if source_bytes is None:
                        base_path.unlink()  # the base is the current source set; Library cards are never deleted
                    else:
                        mark_files.publish(base_path, source_bytes)
                    row['base_changed'] = True
                file_row['step'] = 'complete'
        except Exception as error:
            file_row.update(status='error', error=str(error))
            row['status'] = 'error'
    row['library_after'] = len(_card_files(library_folder) or {})
    if row['status'] != 'error':
        row['status'], row['step'] = 'merged', 'complete'


def _ledger_lines(raw):
    """Decode JSONL for the stable merge, retaining exact line text and inherited clocks."""
    result, previous = [], 0
    for line in raw.decode('utf-8').splitlines(keepends=True):
        value = json.loads(line)
        stamp = value.get('at') if isinstance(value, dict) else None
        previous = stamp if type(stamp) in (int, float) else previous
        result.append((line, previous))
    return result


def _ledger_merge(source, library):
    incoming, current = _ledger_lines(source), _ledger_lines(library or b'')
    present = {line.rstrip('\r\n') for line, _ in current}
    added = [(line, at) for line, at in incoming if line.rstrip('\r\n') not in present]
    if library is None:
        return source, len(incoming), 0, len(incoming)
    if not added:
        return library, len(incoming), len(current), 0
    merged, a, b = [], 0, 0
    while a < len(added) or b < len(current):
        if a < len(added) and (b == len(current) or added[a][1] <= current[b][1]):
            merged.append(added[a][0])
            a += 1
        else:
            merged.append(current[b][0])
            b += 1
    # A missing final newline stays exact when the Library is absent; between
    # sequences it needs a separator so two distinct lines cannot concatenate.
    text = ''.join(line if line.endswith(('\n', '\r')) or i == len(merged) - 1 else line + '\n'
                   for i, line in enumerate(merged))
    return text.encode('utf-8'), len(incoming), len(current), len(added)


def _ledger_step(settings, state_root, row):
    source = state_root / _relative('seals')
    path = Path(settings.mark_path('seals'))
    with mark_files.locked(settings.mark_lock('seals')):
        row['step'] = 'read source'
        try:
            source_bytes = source.read_bytes()
        except FileNotFoundError:
            row['status'], row['wsl_entries'] = 'no source', 0
            return
        row['step'] = 'read Library'
        try:
            library_bytes = path.read_bytes()
        except FileNotFoundError:
            library_bytes = None
        row['step'] = 'merge'
        merged, incoming, current, added = _ledger_merge(source_bytes, library_bytes)
        row.update(wsl_entries=incoming, library_before=current, library_after=current + added,
                   taken_from_wsl=added, wsl_changes_applied=added)
        if merged != library_bytes:
            row['step'] = 'Library publish attempted; ledger has no base'
            mark_files.publish(path, merged)
            row['changed'] = True
        row['status'], row['step'] = 'merged', 'complete'


def _fresh_start(settings, row, clock):
    path = Path(settings.mark_path('stars'))
    with mark_files.locked(settings.mark_lock('stars')):
        row['step'] = 'read Library'
        raw, document = _document_snapshot(path)
        values = _values('stars', document)
        row.update(library_before=len(values), library_after=len(values))
        if not _lineaged(document):
            result = _shape('stars', values, document, no_lineage=True, clock=clock)
            result['lineage'] = {'from': 'fresh-start', 'at': clock()}
            row['step'] = 'Library publish attempted'
            mark_files.publish(path, _bytes(result))
            row['changed'] = True
        row['status'], row['step'] = 'merged', 'complete'


def _print_row(row):
    wsl = '?' if row['wsl_entries'] is None else row['wsl_entries']
    library = ('Library not read' if row['library_before'] is None else
               f"Library {row['library_before']} -> {row['library_after']}")
    counts = (f"{row['store']}: WSL {wsl}; {library}; "
              f"taken from WSL {row['taken_from_wsl']}; WSL changes applied {row['wsl_changes_applied']}; "
              f"conflicts {len(row['conflicts'])}")
    if row['conflicts']:
        counts += ' [' + ', '.join(row['conflicts']) + ']'
    if row['status'] == 'error':
        counts += f"; ERROR at {row['step']}: {row.get('error', '')}"
    elif row['status'] == 'no source':
        counts += '; no source'
    elif not row['changed']:
        counts += '; no change'
    if row['base_changed']:
        counts += '; base updated'
    print(counts)
    for file_row in row.get('files', []):
        if file_row['status'] == 'error':
            print(f"  {file_row['core']}: ERROR at {file_row['step']}: {file_row['error']}")


# @beacon[
#   id=oc_marks@cutover,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Re-runnable three-way mark cut-over under the WSL run/store locks: strict source/Library/base snapshots, Library-first verified publication, exact raw bases and stable ledger merge. Reports partial publication errors for convergent re-run, never writes old WSL files; --no-lineage then plain finalizes, --fresh-start reads no legacy source.,
# ]
def cutover(settings=None, *, from_state=None, no_lineage=False, fresh_start=False, clock=time.time):
    """Merge marks once per snapshot, preserving Library edits and old WSL bytes.

    Pre-publication failures write nothing for that store/file. Publication
    failures report their partial step, continue the other stores and exit 1;
    a re-run converges by the same rule as a kill. No rollback, retry or prompt.
    """
    if fresh_start and (no_lineage or from_state is not None):
        print('--fresh-start cannot be combined with --no-lineage or --from-state', file=sys.stderr)
        return 2
    settings = settings or oc_history_settings.load()
    # A command that cannot start must create nothing, including the run lock.
    if not Path(settings.library_dir).is_dir():
        print(f'Library does not exist: {settings.library_dir}', file=sys.stderr)
        return 2
    state_root = Path(os.path.expanduser(str(from_state) if from_state is not None else LEGACY_STATE))
    rows, exit_code = [], 0
    with mark_files.locked(Path(settings.cutover_dir) / 'cutover.lock'):
        for name in (('stars',) if fresh_start else STORE_ORDER):
            row = {'store': name, 'status': 'pending', 'step': 'read source', 'wsl_entries': None,
                   'library_before': None, 'library_after': None, 'taken_from_wsl': 0, 'wsl_changes_applied': 0,
                   'conflicts': [], 'changed': False, 'base_changed': False}
            rows.append(row)
            try:
                if fresh_start:
                    _fresh_start(settings, row, clock)
                elif name == 'cards':
                    _cards_step(settings, state_root, row)
                elif name == 'seals':
                    _ledger_step(settings, state_root, row)
                else:
                    _json_step(name, settings, state_root, row, no_lineage=no_lineage, clock=clock)
            except Exception as error:
                row.update(status='error', error=str(error))
            if row['status'] == 'error':
                exit_code = 1
            _print_row(row)
        record = {'at': clock(), 'from_state': None if fresh_start else str(state_root),
                  'no_lineage': no_lineage, 'fresh_start': fresh_start, 'stores': rows, 'exit_code': exit_code}
        body = (json.dumps(record, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
        try:
            fd = os.open(Path(settings.cutover_dir) / 'runs.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                if os.write(fd, body) != len(body):
                    raise OSError('short cut-over run-ledger append')
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as error:
            print(f'run ledger: ERROR: {error}', file=sys.stderr)
            exit_code = 1
    print('old WSL files: read only, not modified')
    return exit_code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog='Conductor step 0: ' + STEP_ZERO)
    commands = parser.add_subparsers(dest='command', required=True)
    command = commands.add_parser('cutover', help='merge old WSL marks into the Library; never a new-machine restore')
    command.add_argument('--no-lineage', action='store_true', help='first pass, before the pane restart')
    command.add_argument('--fresh-start', action='store_true', help='machine that never had a star list; no legacy read')
    command.add_argument('--from-state', metavar='DIR', help='read legacy-layout source files under DIR')
    args = parser.parse_args(argv)
    return cutover(from_state=args.from_state, no_lineage=args.no_lineage, fresh_start=args.fresh_start)


if __name__ == '__main__':
    raise SystemExit(main())
