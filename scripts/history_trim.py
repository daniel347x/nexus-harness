"""One trim policy and executor, with runtime mechanisms behind three private adapters.

Call run, plan, trim_one or restore. Capture, archive queries and read-only
original decoding remain owned by oc_history. Native deletion belongs to the host.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tarfile
import tempfile
import time
from types import SimpleNamespace

import oc_history as history
import oc_client
import oc_history_settings
import oc_seal_ledger
from claude_headless.catalog.rules import program_of as list_program, recency as list_recency
from claude_headless.settlement import owner_proved_gone
from opencode_programs import _core

__all__ = ['run', 'plan', 'trim_one', 'restore']

def _trim_descendants(rows, key):
    """Live removal geometry only, children first; no eligibility rule lives here."""
    children = {}
    for row in rows.values():
        children.setdefault(row.get('parent_key'), []).append(row['key'])
    order, seen = [], set()

    def visit(current):
        if current in seen:
            return
        seen.add(current)
        for child in sorted(children.get(current, [])):
            visit(child)
        order.append(current)

    visit(key)
    return order


def _trim_program_notes(cores, ledger, workflowy_factory):
    """R2/R6 evidence: one root read and one seal-note read per old-enough core."""
    from oc_common import Workflowy, extract_yaml_block, program_short_name
    from oc_sessions import PERSIST_RE
    facts = {}

    async def read():
        async with (workflowy_factory or Workflowy)() as wf:
            for core in cores:
                fact = facts[core] = {'name': core, 'seal': ledger[core].get('seal'), 'sealed': False,
                                      'persisted': False, 'root_error': None, 'seal_error': None}
                try:
                    name, note = await wf.read_note(f'[ap:{core}]')
                    fact['name'] = program_short_name(name, core)
                    fact['persisted'] = bool(PERSIST_RE.search(name or ''))
                    # seal_created_ms takes this same root-registry handle, but its
                    # creation clock is NOT a trim input (L-16). No third peek.
                    iface = (extract_yaml_block(html.unescape(note), "program_interface") or {}).get("program_interface")   # some notes store &quot;
                    fact['seal'] = fact['seal'] or (iface or {}).get('seal')
                except Exception as error:
                    fact['root_error'] = str(error)
                if fact['seal']:
                    try:
                        _name, note = await wf.read_note(fact['seal'])
                        block = extract_yaml_block(html.unescape(note), 'program_seal') or {}
                        fact['sealed'] = (block.get('program_seal') or {}).get('state') == 'sealed'
                    except Exception as error:
                        fact['seal_error'] = str(error)
    try:
        asyncio.run(read())
    except Exception as error:
        for core in cores:
            facts.setdefault(core, {'name': core, 'sealed': False, 'seal_error': str(error)})
    return facts


def _trim_file_bytes(path):
    if not path:
        return 0
    path = Path(path)
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob('*') if p.is_file()) if path.is_dir() else 0




class OriginalChanged(Exception):
    """The live source no longer matches the verified capture: keep it for the next run."""


def _original_json(value):
    # ASCII escapes keep lone UTF-16 code units from cropped tool output lossless.
    return json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode('ascii')


def _read_unchanged(path, witness=None):
    """Whole file bytes, refusing a file that moved while read or differs from its stored witness."""
    try:
        source = open(path, 'rb')
    except FileNotFoundError:
        raise OriginalChanged(f'{path} is gone since it was verified') from None
    with source:
        before = os.fstat(source.fileno())
        data = source.read()
        after = os.fstat(source.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(data) != after.st_size:
        raise OriginalChanged(f'{path} changed while it was read')
    if witness is not None and (after.st_ino, after.st_size, after.st_mtime_ns) != (
            witness.get('ino'), witness.get('size'), witness.get('mtime_ns')):
        raise OriginalChanged(f'{path} changed since it was verified')
    return data, int(after.st_mtime)


def _publish_original(path, members, *, no_replace=False):
    """Publish a complete original and read it back; aside originals never replace a name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    expected = {name: hashlib.sha256(data).hexdigest() for name, data, _ in members}
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as raw:
            with tarfile.open(fileobj=raw, mode='w:gz', compresslevel=6) as tar:
                for name, data, mtime in members:
                    info = tarfile.TarInfo(name)
                    info.size, info.mtime, info.mode = len(data), mtime, 0o600
                    tar.addfile(info, io.BytesIO(data))
            raw.flush()
            os.fsync(raw.fileno())
        if no_replace:
            os.link(temp, path)
            os.unlink(temp)
        else:
            os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
    try:
        found = {}
        with tarfile.open(path, 'r:gz') as tar:
            for member in tar:
                if not member.isfile() or member.name in found:
                    raise ValueError(f'{path}: unexpected member {member.name}')
                found[member.name] = hashlib.sha256(tar.extractfile(member).read()).hexdigest()
        if found != expected:
            raise ValueError(f'{path}: read-back does not match what was written')
    except BaseException:
        path.unlink(missing_ok=True)  # never leave a file that looks like a good original
        raise
    return path.stat().st_size


NEON_REINSTATE_PAGE_ROWS = 200


NEON_REINSTATE_PAGE_BYTES = (1 << 20) - 4096


NEON_RESTORE_RESUMABLE = None




















# @beacon[
#   id=opc-history@_TrimAdapter,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=Private runtime mechanism interface for one shared policy: normalized inventory, liveness, closure and first-launch evidence, metadata and size estimates, capability checks, full original members, forget, completion observation and restore. Runtime-specific inventory and removal stay behind the adapter; no members or unused witness method remains.,
# ]
class _TrimAdapter:
    """Private runtime mechanism; the shared policy sees normalized rows only."""
    backend = ''
    initial_inventory = False
    owns_children = False
    byte_stores = ()
    forget_capability = None
    can_trim_needs_health = False

    def __init__(self, *, sources=None, host=None, records=None, by_id=None, status=None,
                 agy_cards=None, health=None, archived=None, settings=None):
        self.sources = sources
        self.host = host
        self.records = records if records is not None else {}
        self.by_id = by_id if by_id is not None else {}
        self.status = status if status is not None else {}
        self.agy_cards = agy_cards if agy_cards is not None else {}
        self.health = health if health is not None else {}
        self.archived = archived if archived is not None else {}
        self.settings = settings

    def can_trim(self, row):
        return True, None, None, None

    def launched(self, row):
        """The session's first launch in archive milliseconds, when the runtime records one."""
        return None

    def restore_rows(self, con, key):
        row = con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()
        if row is None:
            raise ValueError('History has no row for ' + key)
        return [dict(row)]

    def original_groups(self, row, removed):
        return [[key] for key in removed]

    def _decider(self, ref):
        from session_card import decider
        return decider('history', ref)


# @beacon[
#   id=history-trim@ClaudeTrim,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=Claude mechanism for the shared trim: selected host inventory and subagent geometry, owner-proved closure and first-launch evidence, transcript and run originals, typed History forget, completion observation and no-replace restore. The adapter holds runtime details; it defines no separate retention rule.,
# ]
class ClaudeTrim(_TrimAdapter):
    backend = 'claude'
    owns_children = True
    byte_stores = ('claude_transcripts', 'claude_subagents', 'claude_runs')
    forget_capability = 'forget'

    def inventory(self, scope):
        selector = ({'execution_ids': [scope['key'].removeprefix(self.backend + ':')]}
                    if scope.get('key') else {'all': True} if scope.get('loose')
                    else {'programs': [scope['core']]})
        rows = []
        for record in self.sources.host_list(**selector):
            if not isinstance(record, dict) or not record.get('execution_id'):
                continue
            core, eid = list_program(record), record['execution_id']
            if (scope.get('loose') and core is not None) or (scope.get('core') and core != scope['core']):
                continue
            self.records[eid] = record
            key = self.backend + ':' + eid
            unit = 'program:' + core if core else self.archived.get(key, {}).get('unit_key') or 'session:' + key
            path = record.get('native_transcript_path_expected')
            if not path:
                transcript = self.sources.transcripts().get(key)
                path = str(transcript.path) if transcript else None
            rows.append({**self.archived.get(key, {}), 'key': key, 'id': eid, 'backend': self.backend,
                         'unit_key': unit, 'program_core': core, 'parent_key': None,
                         'kind': 'session', 'role': record.get('role'),
                         'title': (record.get('labels') or {}).get('title') or eid, 'evidence': 'live',
                         'transcript_path': path, 'already_archived': bool(record.get('archived'))})
            for child in sorted((Path(path).with_suffix('') / 'subagents').glob('agent-*.jsonl')) if path else ():
                child_key = key + '/' + child.stem
                rows.append({**self.archived.get(child_key, {}), 'key': child_key,
                             'id': child_key.removeprefix(self.backend + ':'), 'backend': self.backend,
                             'unit_key': unit, 'program_core': core, 'parent_key': key,
                             'kind': 'subagent', 'role': 'subagent', 'title': child.stem, 'evidence': 'live',
                             'delete_with': key, 'transcript_path': str(child)})
        return rows

    def original_groups(self, row, removed):
        return [[row['key']] + [key for key in removed if key != row['key']]]

    def forget(self, row, original):
        kwargs = {'decider': self._decider(row['_ref'])} if 'hold' in self.health.get('implemented', ()) else {}
        return self.host.call('forget', execution_ids=[row['id']], wait=True, **kwargs)




    def live(self, row):
        from oc_backend import seat_busy
        record = self.records.get(row['id'])
        return record is not None and bool(seat_busy(record))

    def ended(self, row):
        record = self.records.get(row['id'])
        return record is not None and bool(owner_proved_gone(record))

    def activity(self, row):
        recency = list_recency(self.records[row['id']]) if row['id'] in self.records else None
        return recency * 1000 if recency is not None else None

    def launched(self, row):
        record = self.records.get(row['id']) or {}
        return history.stamp_ms(record.get('first_launched_at') or record.get('created'))

    def socket(self, row):
        return (self.records.get(row['id']) or {}).get('socket') or None

    def labels(self, row):
        raw = (self.records.get(row['id']) or {}).get('labels')
        return raw if isinstance(raw, dict) else {}

    def bytes(self, row):
        if row.get('kind') == 'subagent':
            return {}
        return {
            'claude_transcripts': _trim_file_bytes(row.get('transcript_path')),
            'claude_subagents': _trim_file_bytes(Path(row['transcript_path']).with_suffix('')) if row.get('transcript_path') else 0,
            'claude_runs': _trim_file_bytes(ClaudeTrim._claude_run_folder(self.records[row['id']], self.health.get('state_root'), row['id'])),
        }

    def can_forget(self, plan_host):
        return bool(plan_host.get('forget'))

    def original_members(self, main, row, keys, witnesses, *, state_root=None):
        now = int(time.time())
        record = self.host.call('state', execution_id=main['id'], wait=False)
        transcript = Path(row['transcript_path']) if row.get('transcript_path') else None
        files, folders, seen = [], [], set()
        if transcript:
            prefix = 'projects/' + transcript.parent.name + '/'
            if transcript.exists() or witnesses[main['key']].get('kind') == 'claude-transcript':
                if witnesses[main['key']].get('kind') != 'claude-transcript':
                    raise OriginalChanged(f'{transcript} appeared since {main["key"]} was verified')
                data, mtime = _read_unchanged(transcript, witnesses[main['key']])
                files.append((prefix + transcript.name, str(transcript), data, mtime))
            seen.add(main['key'])
            folders.append((transcript.with_suffix(''), prefix + transcript.stem + '/'))
        elif witnesses[main['key']].get('kind') != 'claude-transcript':
            seen.add(main['key'])
        run = ClaudeTrim._claude_run_folder(record, state_root, main['id'])
        folders += [(run, 'run/' + run.name + '/')] if run else []
        for folder, name in folders:
            for path in sorted(folder.rglob('*')) if folder.is_dir() else []:
                if path.is_symlink() or not path.is_file():
                    continue
                key = None
                if path.parent == folder / 'subagents' and path.suffix == '.jsonl' and name.startswith('projects/'):
                    key = main['key'] + '/' + path.stem
                    if key not in witnesses:  # forget would delete a conversation History lacks
                        raise OriginalChanged(f'{path} appeared since {main["key"]} was verified')
                    seen.add(key)
                data, mtime = _read_unchanged(path, witnesses.get(key))
                files.append((name + path.relative_to(folder).as_posix(), str(path), data, mtime))
        if set(keys) - seen:
            raise OriginalChanged('no transcript for ' + ', '.join(sorted(set(keys) - seen)))
        files.append(('host-record.json', 'host state ' + main['id'], _original_json(record), now))
        return files

    def observe(self, row):
        record = self.host.call('state', execution_id=row['id'], wait=False)
        return bool(record.get('archived') and not record.get('forget_pending'))

    def restore(self, original, sources, host, item):
        return ClaudeTrim._restore_claude(original, sources, host, item)


    @staticmethod
    def _claude_run_folder(record, state_root, eid):
        """The host run folder forget removes; the trim estimate and the full original share it."""
        if record.get('run_dir'):
            return Path(record['run_dir']).parent
        return Path(state_root) / eid.removeprefix('cc-') if state_root else None


    @staticmethod
    def _restore_claude(original, sources, host, item):
        """Plan all targets before writing; host reactivation precedes History's trim-guard release. A restore is an
        explicit control (§10.3): its host reads and `reinstate` wait out a restart, and an uncertain reinstate reply is
        reported, never retried or replaced.

        An original without its run folder (gone before the trim) restores the transcript and its subagent folder and
        reinstates the record without a run folder, as the host already holds such records; the outcome says that the
        host cannot resume or fork it, because its launch prompt went with the folder."""
        if host is None:
            from oc_backend import HostConnection, host_socket
            host = HostConnection(host_socket())
        health = host.call('health', wait=True)          # the restore's own capability/state-root read: required
        manifest, record = original['manifest'], original['record']
        try:
            state = host.call('state', execution_id=manifest['id'], wait=True)
        except Exception as error:
            from claude_headless.errors import EXECUTION_NOT_FOUND, error_code
            if error_code(error) != EXECUTION_NOT_FOUND or getattr(error, 'lost', False):
                raise
            state = None
        if state and state.get('archived') and state.get('forget_pending'):
            item.update(outcome='forget-pending', detail="forget is still removing this conversation's files; restore again when it is done")
            return []
        plans, transcript_path = [], None
        for name, data in original['members'].items():
            if name in ('manifest.json', 'host-record.json'):
                continue
            parts = name.split('/')
            target = (sources.projects.joinpath(*parts[1:]) if parts[0] == 'projects' else
                      Path(health['state_root']).joinpath(*parts[1:]))
            witness = original['transcripts'].get(name)
            transcript = name.startswith('projects/') and name.endswith('.jsonl')
            mtime = witness['mtime_ns'] if witness is not None else int(original['mtimes'][name] * 1000000000)
            plans.append((target, data, mtime, transcript))
            if parts[0] == 'projects' and len(parts) == 3 and parts[2] == record['native_uuid'] + '.jsonl':
                transcript_path = str(target)
        for target, data, _, transcript in plans:
            if _restore_file_matches(target, data, transcript) == 'conflict':
                item.update(outcome='conflict', detail='existing target differs; nothing written: ' + str(target))
                return []
        written = []
        for target, data, mtime, transcript in plans:
            if _restore_file_matches(target, data, transcript) == 'equal':
                continue
            status = _restore_link_file(target, data, mtime, transcript)
            if status == 'conflict':
                item.update(outcome='conflict', detail='a target appeared with differing bytes: ' + str(target), files_written=written)
                return []
            if status == 'written':
                written.append(str(target))
        for target, data, _, transcript in plans:
            if _restore_file_matches(target, data, transcript) != 'equal':
                item.update(outcome='conflict', detail='target changed after writing: ' + str(target), files_written=written)
                return []
        item['files_written'] = written
        item['cwd'] = record['cwd']
        if 'reinstate' not in health.get('implemented', []):
            item.update(outcome='waiting-for-host-restart', detail=(
                f"files are back; claude --resume {record['native_uuid']} from {record['cwd']} works natively now; "
                "the Claude host needs the Manager's guarded restart; then run the same command again"))
            return []
        answer = None
        if state is None or state.get('archived'):
            answer = host.call('reinstate', execution_id=manifest['id'], record=record, transcript_path=transcript_path,
                               wait=True)
            item['host'] = answer
        state = host.call('state', execution_id=manifest['id'], wait=True)
        expected_run = str(Path(health['state_root']) / record['native_uuid'] / Path(record['run_dir']).name) if record.get('run_dir') else None
        if state.get('archived') or state.get('forget_pending') or state.get('run_dir') != expected_run or (
                transcript_path is not None and state.get('native_transcript_path_expected') != transcript_path):
            item['detail'] = 'files are back; host state did not verify the lifted record and restored paths; run the same command again'
            return []
        item['outcome'] = 'restored' if written or answer and answer.get('reinstated') else 'already-restored'
        if not original.get('run_folder', True):
            item.update(run_folder=False, detail=(
                f"restored without its run folder (gone before it was trimmed): the transcript is back, readable as live, and "
                f"there for a native claude --resume {record['native_uuid']} from {record['cwd']}; the Claude host cannot "
                "resume or fork it, since its launch prompt went with the run folder: start a fresh seat for new work"))
        return list(manifest['witnesses'])



# @beacon[
#   id=history-trim@OpenCodeTrim,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=OpenCode mechanism for the shared trim: native inventory and activity, recursive removal geometry, full session and message originals, final update-time re-read before native DELETE, and parent-first native import with comparison. It owns no separate retention policy.,
# ]
class OpenCodeTrim(_TrimAdapter):
    backend = 'opencode'
    initial_inventory = True
    byte_stores = ('opencode',)

    def inventory(self, scope):
        infos = self.sources.opencode_sessions()
        self.by_id = {s['id']: s for s in infos}
        parents = {self.backend + ':' + sid: self.backend + ':' + s['parentID'] if s.get('parentID') else None
                   for sid, s in self.by_id.items()}
        attributed = history.programs_for_opencode(self.by_id)
        cores = {self.backend + ':' + sid: value[0] for sid, value in attributed.items()}
        rows = []
        for sid, info in self.by_id.items():
            key, (core, fields, unclear) = self.backend + ':' + sid, attributed[sid]
            unit = history.unit_key(key, core, parents, cores)
            core = unit.removeprefix('program:') if unit.startswith('program:') else None
            rows.append({**self.archived.get(key, {}), 'key': key, 'id': sid, 'backend': self.backend,
                         'unit_key': unit, 'program_core': core, 'parent_key': parents[key],
                         'kind': 'subagent' if info.get('parentID') else 'session',
                         'role': (fields or {}).get('kind'), 'title': info.get('title'),
                         'manager': bool((fields or {}).get('manager')), 'evidence': 'live',
                         **({'unclear': unclear} if unclear and not core else {})})
        return rows

    def refresh_status(self):
        ok, self.status = self.sources.opencode_status()
        if not ok:
            raise ValueError('live status is unavailable')

    def forget(self, row, original):
        from oc_sessions import _delete
        if moved := OpenCodeTrim._moved_since_verified(row['_con'], self.sources, row['_rows'], row['_removed']):
            return {'skipped': [{'id': row['id'], 'reason': 'updated since its final verification '
                                '(time.updated re-read just before the DELETE): kept', 'blocked_by': moved}]}
        done, failed = _delete([row['id']])
        if failed or not done:
            raise RuntimeError('OpenCode DELETE failed')
        return {'accepted': [row['id']]}

    def restore_rows(self, con, key):
        return OpenCodeTrim._restore_rows(con, key, self.sources)

    def live(self, row):
        return self.status.get(row['id'], 'idle') != 'idle'

    def ended(self, row):
        return not self.live(row)

    def activity(self, row):
        updated = ((self.by_id.get(row['id']) or {}).get('time') or {}).get('updated')
        return updated if type(updated) in (int, float) else None

    def socket(self, row):
        meta = (self.by_id.get(row['id']) or {}).get('metadata')
        return (meta.get('socket') or None) if isinstance(meta, dict) else None

    def labels(self, row):
        meta = (self.by_id.get(row['id']) or {}).get('metadata')
        return meta if isinstance(meta, dict) else {}

    def bytes(self, row):
        return {'opencode': self.archived[row['key']]['raw_bytes']}

    def can_forget(self, plan_host):
        return True

    def original_members(self, main, row, keys, witnesses, *, state_root=None):
        now = int(time.time())
        try:
            info = self.sources.opencode_session(main['id'])  # clocks BEFORE messages, as archived
            messages = self.sources.opencode_messages(main['id'])
        except oc_client.OpenCodeError as error:
            if error.status == 404:
                raise OriginalChanged(main['key'] + ' is gone since it was verified') from None
            raise
        if history.opencode_witness(info, messages) != main['witness']:
            raise OriginalChanged(main['key'] + ' changed since it was verified')
        return [('session.json', 'GET /api/session/' + main['id'], _original_json(info), now),
                ('messages.json', 'GET /api/session/' + main['id'] + '/message', _original_json(messages), now)]

    def observe(self, row):
        return True

    def restore(self, original, sources, host, item):
        return OpenCodeTrim._restore_opencode(original, sources, item)


    @staticmethod
    def _restore_rows(con, key, sources):
        """Missing OpenCode ancestors first, then the selected row and its History descendants."""
        rows = {r['key']: dict(r) for r in con.execute('SELECT * FROM sessions')}
        if key not in rows:
            raise ValueError('History has no row for ' + key)
        ancestors, current = [], rows[key].get('parent_key')
        while current:
            row = rows.get(current)
            if row is None:
                raise ValueError('History has no row for ' + current)
            try:
                sources.opencode_session(row['id'])
            except oc_client.OpenCodeError as error:
                if error.status != 404:
                    raise
                ancestors.append(row)
            current = row.get('parent_key')
        ordered = list(reversed(ancestors))

        def visit(parent):
            ordered.append(rows[parent])
            for child in sorted(r['key'] for r in rows.values() if r.get('parent_key') == parent):
                visit(child)
        visit(key)
        return ordered


    @staticmethod
    def _original_message_settled(message):
        """OpenCode 2.0.24 transfer.ts isSettled, for reporting omissions, not dropping stored bytes."""
        if message['type'] == 'assistant':
            return 'completed' in (message.get('time') or {})
        return message['type'] not in ('shell', 'compaction') or message.get('status') != 'running'


    @staticmethod
    def _restore_json_differences(original, live, path='$'):
        """All JSON paths, separating live-only fields from changed/missing original material."""
        if isinstance(original, dict) and isinstance(live, dict):
            differences = []
            for key in original.keys() | live.keys():
                child = path + '.' + key
                if key not in original:
                    differences.append({'path': child, 'kind': 'live-only', 'live': live[key]})
                elif key not in live:
                    differences.append({'path': child, 'kind': 'missing', 'original': original[key]})
                else:
                    differences.extend(OpenCodeTrim._restore_json_differences(original[key], live[key], child))
            return sorted(differences, key=lambda d: d['path'])
        if isinstance(original, list) and isinstance(live, list):
            differences = []
            if len(original) != len(live):
                differences.append({'path': path + '.length', 'kind': 'changed', 'original': len(original), 'live': len(live)})
            for index, (before, after) in enumerate(zip(original, live)):
                differences.extend(OpenCodeTrim._restore_json_differences(before, after, f'{path}[{index}]'))
            return differences
        if type(original) is not type(live) or original != live:
            return [{'path': path, 'kind': 'changed', 'original': original, 'live': live}]
        return []


    @staticmethod
    def _restore_opencode(original, sources, item):
        """One import route, then the same field-by-field verification for imports and existing ids."""
        info, messages = original['info'], original['messages']
        imported = False
        try:
            live = sources.opencode_session(info['id'])
        except oc_client.OpenCodeError as error:
            if error.status != 404:
                raise
            status, answer = oc_client.oc_import_session(info, messages, info['location']['directory'])
            if status >= 400 and status != 409:
                item['detail'] = f'OpenCode import HTTP {status}: ' + json.dumps(answer, ensure_ascii=True, separators=(',', ':'))
                item['import_error'] = {'status': status, 'body': answer}
                return []
            imported = status != 409
            live = sources.opencode_session(info['id'])
        live_messages = sources.opencode_messages(info['id'])
        expected = [m for m in messages if OpenCodeTrim._original_message_settled(m)]
        item['not_imported'] = [m['id'] for m in messages if not OpenCodeTrim._original_message_settled(m)]
        differences = OpenCodeTrim._restore_json_differences(info, live, '$.info')
        item['differences'].extend(differences)
        conflicts = [{'path': '$.info.' + field, 'kind': 'changed', 'original': info.get(field), 'live': live.get(field)}
                     for field in ('id', 'parentID') if info.get(field) != live.get(field)]
        original_ids, live_ids = [m['id'] for m in expected], [m['id'] for m in live_messages]
        if live_ids[:len(original_ids)] != original_ids:
            conflicts.append({'path': '$.messages.ids', 'kind': 'changed', 'original': original_ids,
                              'live': live_ids[:len(original_ids)]})
        by_id = {m['id']: m for m in live_messages}
        for index, message in enumerate(expected):
            if message['id'] in by_id:
                delta = OpenCodeTrim._restore_json_differences(message, by_id[message['id']], f'$.messages[{index}]')
                item['differences'].extend(delta)
                conflicts.extend(d for d in delta if d['kind'] != 'live-only')
        if conflicts:
            item['outcome'] = 'conflict'
            item['detail'] = 'live conversation differs from the original; existing data was not changed'
            item['conflicts'] = conflicts
            return []
        item['outcome'] = 'restored' if imported else 'already-restored'
        return [item['key']]


    @staticmethod
    def _moved_since_verified(con, sources, rows, removed):
        """The first OpenCode member of ``removed`` whose time.updated, read again now, is no longer the one its stored
        witness holds (the witness the final verification just matched), else None. Children first and the root last, as
        ``removed`` runs, so the root's read is the one nearest its DELETE. A read that fails proves no move: the DELETE
        then reports for itself, as before. Ledger CF-01 as CF-04 corrects it: this narrows the window to the moment
        between this read and the DELETE; OpenCode's Session.remove deletes unconditionally, so it cannot close it."""
        for member in removed:
            row = rows.get(member) or {}
            stored = con.execute('SELECT witness FROM sessions WHERE key=?', (member,)).fetchone()
            if row.get('backend') != 'opencode' or not stored or not stored[0]:
                continue
            try:
                judged = json.loads(stored[0]).get('time_updated')
                info = sources.opencode_session(row['id'])
            except Exception:  # noqa: BLE001 — unread proves nothing; the DELETE's own answer stands, as before
                continue
            if ((info or {}).get('time') or {}).get('updated') != judged:
                return member
        return None



# @beacon[
#   id=history-trim@NeonTrim,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=Neon mechanism for the shared trim: stored indexed inventory, closed-with-proof cards and first-launch evidence, advertised export/forget capabilities, full originals with annotations and a committed native-index snapshot, effect-time cut and native witnesses once forget_native is advertised, fork-parent holds, host completion observation and restore-id ordering. The unnamed and aside sweep asks the host to remove bytes; History never deletes native files or writes index rows.,
# ]
class NeonTrim(_TrimAdapter):
    backend = 'antigravity'
    byte_stores = ('antigravity_runs', 'antigravity_native')
    forget_capability = 'forget_neon'
    can_trim_needs_health = True
    native_prefix = 'antigravity-native:'
    UNNAMED_QUIET_DAYS = 30

    @staticmethod
    def _native_answer(answer):
        """Parse the host half's one vocabulary; an unknown wire value is an error."""
        from claude_headless.agy_native_vocab import NativeState, NativeAnswer, NativeReason
        if not isinstance(answer, dict):
            raise ValueError('malformed native trim answer')
        if not any(key in answer for key in ('state', 'answer', 'status', 'named', 'forgotten_by', 'unnamed')):
            raise ValueError('native trim answer has no recognized state')
        if answer.get('state') is not None:
            NativeState(answer['state'])
        if answer.get('reason') is not None:
            NativeReason(answer['reason'])
        for word in ('named', 'forgotten_by', 'unnamed'):
            if word in answer:
                NativeAnswer(word)
        for field in ('answer', 'status'):
            if answer.get(field) is not None:
                try:
                    NativeState(answer[field])
                except ValueError:
                    NativeAnswer(answer[field])
        return answer

    def _native_call(self, cid, *, check=False, **kwargs):
        return self._native_answer(self.host.call('antigravity', operation='forget_native',
            conversation_id=cid, check=check, wait=not check, **kwargs))

    def _native_files(self, cid):
        return self._neon_native_files(self.sources.antigravity_root, cid)

    def _native_original(self, cid, settings, *, aside=None):
        """Publish and read back own files plus derived index data, never deleting a native file."""
        files, at = [], int(time.time())
        if aside is None:
            for name, path in self._native_files(cid):
                data, mtime = _read_unchanged(path)
                files.append((name, str(path), data, mtime))
            files.append(('native-index.json', 'Antigravity index for ' + cid,
                          _original_json(self._native_index(self.sources.antigravity_root, cid)), at))
            key = self.native_prefix + cid
            prefix = 'antigravity-native-' + cid
        else:
            for path in aside:
                relative = path.relative_to(self._parked_root()).as_posix()
                data, mtime = _read_unchanged(path)
                files.append(('aside/' + relative, str(path), data, mtime))
            key = 'antigravity-aside:' + cid
            folder = aside[0].relative_to(self._parked_root()).parts[:3]
            prefix = 'antigravity-aside-' + cid + '-' + folder[0] + '-' + folder[2]
        manifest = {'format': 'session-history-original', 'format_version': 1,
                    'key': key, 'backend': key.split(':')[0], 'id': cid, 'native_id': cid,
                    'written_at': history.now_ms(), 'created_at': history.now_ms(),
                    'files': [{'name': name, 'source': source, 'bytes': len(data),
                               'sha256': hashlib.sha256(data).hexdigest()} for name, source, data, _ in files]}
        folder = Path(settings.originals_dir) / history.period_for(history.now_ms())
        path = folder / (prefix + '.tar.gz')
        free_name = aside is not None
        if free_name:
            k = 1
            while (folder / (prefix + '-' + str(k) + '.tar.gz')).exists():
                k += 1
            path = folder / (prefix + '-' + str(k) + '.tar.gz')
        members = [('manifest.json', _original_json(manifest), at)]
        members += [(name, data, mtime) for name, _, data, mtime in files]
        _publish_original(path, members, no_replace=free_name)
        # Publication has already read every member back, and decoding validates
        # the path set too before any request carries its hashes to the host.
        parsed = history.read_original(path)
        witness = self._native_witness(parsed, path)
        if aside is not None:
            witness['files'] = [{'path': f['name'], 'size': f['bytes'], 'sha256': f['sha256']}
                                for f in manifest['files']]
        return {'key': key, 'path': str(path), 'bytes': path.stat().st_size, 'witness': witness}

    def _parked_root(self):
        return Path(self.health['state_root']) / 'antigravity-parked'

    def _aside_groups(self, cid):
        """The host publishes ids; compare only their earlier-boot parked folders."""
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        root = self._parked_root()
        groups = []
        for boot_dir in sorted(root.iterdir()) if root.exists() else ():
            if boot_dir.name == boot or not boot_dir.is_dir() or boot_dir.is_symlink():
                continue
            id_dir = boot_dir / cid
            for folder in sorted(id_dir.iterdir()) if id_dir.is_dir() else ():
                if not folder.is_dir() or folder.is_symlink():
                    continue
                try:
                    listed = json.loads((folder / 'list.json').read_text())
                    expected = {f['path']: f for f in listed['files']}
                except (OSError, ValueError, KeyError, TypeError):
                    expected = {}
                changed = []
                for path in sorted(folder.rglob('*')):
                    if not path.is_file() or path.is_symlink() or path.name == 'list.json':
                        continue
                    relative = path.relative_to(folder).as_posix()
                    entry = expected.get(relative)
                    data, _ = _read_unchanged(path)
                    if not entry or len(data) != entry['size'] or hashlib.sha256(data).hexdigest() != entry['sha256']:
                        changed.append(path)
                if changed:
                    groups.append(changed)
        return groups

    def _directory_page(self, con):
        """Bound selected directory names and memory; resume lexically and wrap."""
        import heapq
        root = Path(self.sources.antigravity_root)
        after = history.meta_get(con, 'neon_unnamed_cursor') or ''

        def names():
            for directory in ('annotations', 'brain', 'conversations'):
                try:
                    with os.scandir(root / directory) as entries:
                        for entry in entries:
                            token = directory + '/' + entry.name
                            if token > after and not entry.is_symlink():
                                yield token
                except FileNotFoundError:
                    continue

        selected = heapq.nsmallest(500, names())
        history.meta_set(con, 'neon_unnamed_cursor', selected[-1] if selected else '')
        ids = []
        for token in selected:
            directory, name = token.split('/', 1)
            cid = name if directory == 'brain' else re.sub(r'\.(db(?:-wal|-shm)?|pbtxt)$', '', name)
            if re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', cid) and cid not in ids:
                ids.append(cid)
        return selected, ids

    def _native_candidate(self, cid, check, *, now=False):
        from claude_headless.agy_native_vocab import NativeAnswer, NativeState
        files = self._native_files(cid)
        activity_files = [(name, path) for name, path in files if name.startswith('native/brain/')
                          or name.endswith('.db') or name.endswith('.db-wal')]
        latest = max((path.stat().st_mtime for _, path in activity_files or files), default=0)
        if check.get(NativeAnswer.NAMED.value):
            return False, 'named by ' + str(check[NativeAnswer.NAMED.value])
        if check.get('state') in (NativeState.REMOVING, NativeState.RESTORING) or check.get('answer') == NativeAnswer.BUSY:
            return False, check.get('state') or check['answer']
        if check.get(NativeAnswer.FORGOTTEN_BY.value):
            forgotten_at = history.stamp_ms(check.get('forgotten_at') or check.get('at'))
            if forgotten_at is None:
                card = self._neon_read_card(self.host, check['forgotten_by'], self.health, wait=False)
                body = card.get('card', card) if isinstance(card, dict) else {}
                forgotten = body.get('forgotten') or (body.get('card1') or {}).get('forgotten')
                if isinstance(forgotten, dict):
                    forgotten_at = history.stamp_ms(forgotten.get('at'))
            if forgotten_at is not None and latest <= forgotten_at / 1000:
                return True, None
        if not now and latest >= history.now_ms() / 1000 - self.UNNAMED_QUIET_DAYS * 86400:
            return False, 'native conversation has not been quiet for 30 days'
        return True, None

    def _trim_native_one(self, cid, con, settings, *, now=False, dry_run=False, wait=False):
        result = {'key': self.native_prefix + cid, 'state': 'ineligible', 'reason': None, 'originals': [],
                  'removed': False, 'pending': False, 'eligible': False}
        if 'forget_native' not in self.health.get('antigravity_operations', ()):
            result['reason'] = 'host does not advertise forget_native'
            return result
        from claude_headless.agy_native_vocab import NativeState, NativeAnswer
        check = self._native_call(cid, check=True)
        admitted, reason = self._native_candidate(cid, check, now=now)
        if not admitted:
            result['reason'] = reason
            return result
        result['eligible'] = True
        if dry_run:
            result.update(state='eligible', reason='dry run; nothing removed')
            return result
        original = self._native_original(cid, settings)
        result['originals'].append(original)
        witness = original['witness']
        answer = self._native_call(cid, files=witness['files'], original=witness['original'],
                                   decider=self._decider('trim:' + Path(original['path']).stem))
        admission = answer.get('state') or answer.get('answer') or answer.get('status')
        if admission in (NativeAnswer.KEPT, NativeAnswer.BUSY, NativeAnswer.INDEX_PENDING):
            result.update(state=admission, reason=answer.get('reason'), host=answer)
            return result
        pending = json.loads(history.meta_get(con, 'neon_native_pending') or '[]')
        if cid not in pending:
            pending.append(cid)
        history.meta_set(con, 'neon_native_pending', history.compact(pending))
        deadline = time.monotonic() + (90 if wait else 0)
        while True:
            answer = self._native_call(cid, check=True)
            state = answer.get('state') or answer.get('answer') or answer.get('status')
            result.update(state=state, reason=answer.get('reason'), host=answer,
                          removed=state == NativeState.REMOVED, pending=state == NativeState.REMOVING)
            if state != NativeState.REMOVING or time.monotonic() >= deadline:
                break
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
        return result

    # @beacon[
    #   id=history-trim@NeonTrim.unnamed,
    #   slice_labels=opc-history,opc-stores,opc-trim,
    #   kind=ast,
    #   comment=Archive and request native removal through the host only after forget_native is advertised: up to 500 selected directory names, 20 quiet unnamed conversations, 50 forgotten leftovers and 50 aside ids. Save the directory cursor and pending observations in History meta; every original is read back and every aside publication takes a free name.,
    # ]
    def unnamed(self, con, settings):
        result = {'examined': 0, 'unnamed': [], 'leftovers': [], 'aside': [], 'observed': [], 'failures': []}
        if 'forget_native' not in self.health.get('antigravity_operations', ()):
            return result
        from claude_headless.agy_native_vocab import NativeState, NativeAnswer
        pending = json.loads(history.meta_get(con, 'neon_native_pending') or '[]')
        retained = []
        for cid in pending:
            check = self._native_call(cid, check=True)
            result['observed'].append({'id': cid, **check})
            if check.get('state') == NativeState.REMOVING or check.get('answer') == NativeAnswer.BUSY:
                retained.append(cid)
        history.meta_set(con, 'neon_native_pending', history.compact(retained))
        selected, candidates = self._directory_page(con)
        result['examined'] = len(selected)
        native = (self.health.get('antigravity') or {}).get('native') or {}
        orphans = native.get('orphan_ids', native.get('orphans', []))
        if isinstance(orphans, list):
            candidates += [cid for cid in orphans[:50] if cid not in candidates]
        for cid in candidates:
            try:
                check = self._native_call(cid, check=True)
                kind, cap = ('leftovers', 50) if check.get(NativeAnswer.FORGOTTEN_BY.value) else ('unnamed', 20)
                if len(result[kind]) >= cap:
                    continue
                eligible, _ = self._native_candidate(cid, check)
                if eligible:
                    result[kind].append(self._trim_native_one(cid, con, settings))
            except Exception as error:
                result['failures'].append({'key': self.native_prefix + cid, 'reason': str(error)})
        aside_ids = native.get('aside_ids', native.get('aside', []))
        for cid in aside_ids[:50] if isinstance(aside_ids, list) else ():
            try:
                for files in self._aside_groups(cid):
                    original = self._native_original(cid, settings, aside=files)
                    witness = original['witness']
                    answer = self._native_call(cid, files=witness['files'], original=witness['original'],
                                               decider=self._decider('trim:' + Path(original['path']).stem))
                    result['aside'].append({'key': original['key'], 'original': original['path'], 'host': answer})
            except Exception as error:
                result['failures'].append({'key': 'antigravity-aside:' + cid, 'reason': str(error)})
        retained = []
        for cid in json.loads(history.meta_get(con, 'neon_native_pending') or '[]'):
            try:
                check = self._native_call(cid, check=True)
                result['observed'].append({'id': cid, **check})
                if check.get('state') == NativeState.REMOVING or check.get('answer') == NativeAnswer.BUSY:
                    retained.append(cid)
            except Exception as error:
                retained.append(cid)
                result['failures'].append({'key': self.native_prefix + cid, 'reason': str(error)})
        history.meta_set(con, 'neon_native_pending', history.compact(retained))
        return result

    def inventory(self, scope):
        found = (self.sources.antigravity_select('execution_id', scope['key'].removeprefix(self.backend + ':'))
                 if scope.get('key') else self.sources.antigravity_list() if scope.get('loose')
                 else self.sources.antigravity_select('program', f'[ap:{scope["core"]}]'))
        rows = []
        for card in found:
            if not isinstance(card, dict) or not card.get('execution_id'):
                continue
            eid, core = card['execution_id'], _core(card.get('program'))
            if (scope.get('loose') and core is not None) or (scope.get('core') and core != scope['core']):
                continue
            self.agy_cards[eid] = card
            key = self.backend + ':' + eid
            unit = 'program:' + core if core else self.archived.get(key, {}).get('unit_key') or 'session:' + key
            forgotten = history._neon_forgotten(card)
            rows.append({**self.archived.get(key, {}), 'key': key, 'id': eid, 'backend': self.backend,
                         'unit_key': unit, 'program_core': core, 'parent_key': None,
                         'kind': 'session', 'role': card.get('role'),
                         'title': (card.get('labels') or {}).get('title') or self.archived.get(key, {}).get('title') or eid,
                         'evidence': 'live', 'already_archived': forgotten is not None,
                         'forget_pending': forgotten == 'pending'})
        return rows

    def forget(self, row, original):
        kwargs = {'decider': self._decider(row['_ref'])} if 'hold' in self.health.get('implemented', ()) else {}
        if 'forget_native' in self.health.get('antigravity_operations', ()):
            kwargs['decider'] = self._decider(row['_ref'])
            kwargs['witness'] = self._witness(original)
        return self.host.call('forget', execution_ids=[row['id']], wait=True, **kwargs)

    def live(self, row):
        card = self.agy_cards.get(row['id'])
        return history._neon_live(card)

    def ended(self, row):
        card = self.agy_cards.get(row['id'])
        return history._neon_ended(card)

    def activity(self, row):
        card = self.agy_cards.get(row['id']) or {}
        raw = (card.get('recency') or card.get('last_input_at') or card.get('updated_at')
               or card.get('created') or card.get('first_launched_at'))
        return history.stamp_ms(raw)

    def launched(self, row):
        card = self.agy_cards.get(row['id']) or {}
        return history.stamp_ms(card.get('first_launched_at') or card.get('created'))

    def socket(self, row):
        card = self.agy_cards.get(row['id']) or {}
        if card.get('socket'):
            return card['socket']
        c1 = card.get('card1') if isinstance(card.get('card1'), dict) else {}
        return ((c1.get('identity') or {}).get('socket') or None) if isinstance(c1.get('identity'), dict) else None

    def labels(self, row):
        raw = (self.agy_cards.get(row['id']) or {}).get('labels')
        return raw if isinstance(raw, dict) else {}

    def bytes(self, row):
        card = self.agy_cards.get(row['id']) or {}
        run = NeonTrim._neon_run_folder(card, self.health.get('state_root'), row['id'])
        return {
            'antigravity_runs': _trim_file_bytes(run),
            'antigravity_native': NeonTrim._neon_native_bytes(self.sources.antigravity_root, card.get('native_session_id')),
        }

    def can_trim(self, row):
        ops = self.health.get('antigravity_operations') or ()
        if 'export_original' not in ops:
            return False, 'R3', 'host does not advertise export_original', row['key']
        if 'forget_neon' not in (self.health.get('implemented') or ()):
            return False, 'R3', 'host does not advertise forget_neon', row['key']
        if 'forget_native' in ops:
            for child in self.sources.antigravity_select('parent', row['id']):
                if history._neon_forgotten(child) != 'complete':
                    return False, 'R7', 'a forked execution is not forgotten', self.backend + ':' + child['execution_id']
        return True, None, None, None

    def can_forget(self, plan_host):
        return bool(plan_host.get('forget_neon'))

    def original_members(self, main, row, keys, witnesses, *, state_root=None):
        return NeonTrim._neon_original_members(main, sources=self.sources, host=self.host, state_root=state_root)

    def observe(self, row):
        ans = NeonTrim._neon_read_card(self.host, row['id'], self.health, wait=False)
        return history._neon_forgotten(ans) == 'complete'

    def restore(self, original, sources, host, item):
        if original['manifest']['backend'] == 'antigravity-native':
            return self._restore_managed(original, sources, host, item, native_only=True)
        return NeonTrim._restore_antigravity(original, sources, host, item)

    def restore_rows(self, con, key):
        if not key.startswith(self.native_prefix):
            return super().restore_rows(con, key)
        cid = key.removeprefix(self.native_prefix)
        paths = sorted(Path(self.settings.originals_dir).glob('*/antigravity-native-' + cid + '.tar.gz'))
        if not paths:
            raise ValueError('History has no original for ' + key)
        return [{'key': key, 'backend': self.backend, '_original_path': str(paths[-1])}]

    @staticmethod
    def _restore_managed(original, sources, host, item, *, native_only=False):
        """Begin on the host, then publish new files, then send id-bound pages and commit."""
        from claude_headless.agy_native_vocab import NativePrior
        from oc_backend import HostConnection, host_socket
        host = host or HostConnection(host_socket())
        health = host.call('health', wait=True)
        path = original['_path']
        native = NeonTrim._native_witness(original, path)
        cid = native['conversation'] if native else None
        record = original.get('record') or {}
        eid = record.get('execution_id')
        if not native_only:
            card = NeonTrim._neon_read_card(host, eid, health, wait=True)
            forgotten = history._neon_forgotten(card)
            if forgotten == 'pending':
                item.update(outcome='forget-pending', detail='forget is still pending; no file written')
                return []
            if card is not None and forgotten is None:
                for name, data in original['members'].items():
                    if name.startswith('native/'):
                        target = Path(sources.antigravity_root).joinpath(*name.split('/')[1:])
                    elif name.startswith('run/'):
                        target = Path(health['state_root']).joinpath('antigravity', *name.split('/')[1:])
                    else:
                        continue
                    if _restore_file_matches(target, data, False) != 'equal':
                        item.update(outcome='conflict', detail='live target differs from the original: ' + str(target))
                        return []
                item.update(outcome='already-restored', detail='the execution is live and its restored files match')
                return list(original['manifest']['witnesses'])
        non_exec = [r for r in original.get('records', []) if r['kind'] != 'execution' or r['record_key'] != '']
        pages = [('records', batch) for batch in NeonTrim._neon_reinstate_pages(non_exec)]
        if not pages:
            pages = [('records', [])]
        pages += [('events', batch) for batch in NeonTrim._neon_reinstate_pages(original.get('events', []))]
        if native_only:
            first = host.call('antigravity', operation='restore_native', conversation_id=cid,
                              begin={'files': native['files'], 'original': native['original']}, wait=True)
        else:
            part, batch = pages.pop(0)
            first = host.call('reinstate', execution_id=eid, part=part, rows=batch, native=native, wait=True)
        if not isinstance(first, dict) or not first.get('restore'):
            item.update(outcome='failed', detail='restore did not begin; no file written', host=first)
            return []
        restore_id, prior = first['restore'], NativePrior(first['prior'])
        sent = {'records': len(batch), 'events': 0} if not native_only else {}
        stage = Path(health['state_root']) / 'antigravity-restoring' / restore_id
        plans = []
        for name, data in original['members'].items():
            if not (name.startswith('run/') or name.startswith('native/')):
                continue
            parts = name.split('/')
            is_native = parts[0] == 'native'
            target = (Path(sources.antigravity_root).joinpath(*parts[1:]) if is_native else
                      Path(health['state_root']).joinpath('antigravity', *parts[1:]))
            status = _restore_file_matches(target, data, False)
            if status == 'conflict' or (is_native and prior != NativePrior.REMOVED and status != 'equal'):
                item.update(outcome='conflict', detail='existing native targets differ; no file written: ' + str(target))
                return []
            plans.append((target, data, int(original['mtimes'][name] * 1000000000), is_native))
        written = []
        for target, data, mtime, is_native in plans:
            if _restore_file_matches(target, data, False) == 'equal':
                continue
            outcome = _restore_link_file(target, data, mtime, False, staging=stage if is_native else None)
            if outcome == 'conflict':
                item.update(outcome='conflict', detail='target appeared with differing bytes: ' + str(target),
                            files_written=written)
                return []
            if outcome == 'written':
                written.append(str(target))
        for target, data, _, _ in plans:
            if _restore_file_matches(target, data, False) != 'equal':
                item.update(outcome='conflict', detail='target changed after restoration: ' + str(target),
                            files_written=written)
                return []
        answer = first
        if not native_only:
            for part, batch in pages:
                answer = host.call('reinstate', execution_id=eid, part=part, rows=batch,
                                   restore=restore_id, wait=True)
                sent[part] += len(batch)
                restored = answer.get('restored') if isinstance(answer, dict) else None
                if (not isinstance(restored, dict)
                        or any(type(restored.get(kind)) is not int or restored[kind] != sent[kind]
                               for kind in ('records', 'events'))):
                    item.update(outcome='failed', detail='host reinstate running totals mismatch; commit not sent', host=answer)
                    return []
            answer = host.call('reinstate', execution_id=eid, restore=restore_id, commit={'record': record}, wait=True)
            if not isinstance(answer, dict) or not answer.get('reinstated'):
                item.update(outcome='failed', detail='host did not commit the restore', host=answer)
                return []
            after = NeonTrim._neon_read_card(host, eid, health, wait=True)
            if after is None or history._neon_forgotten(after):
                item.update(outcome='failed', detail='host did not verify the lifted execution')
                return []
        else:
            answer = host.call('antigravity', operation='restore_native', conversation_id=cid,
                              commit={'restore': restore_id}, wait=True)
            if not isinstance(answer, dict) or not (answer.get('restored') or answer.get('reinstated')):
                item.update(outcome='failed', detail='host did not commit the native restore', host=answer)
                return []
        resumability = 'resumable' if answer.get('resumable') else 'readable, not resumable'
        item.update(outcome='restored', files_written=written, host=answer,
                    resumability=resumability,
                    detail=resumability + ': native files restored without replacing any file; index rows were not written')
        return [] if native_only else list(original['manifest']['witnesses'])


    @staticmethod
    def _neon_run_folder(record, state_root, eid):
        """Neon execution root (every generation + workspace): record['run_dir']'s parent, else <state_root>/antigravity/<uuid>."""
        if isinstance(record, dict) and record.get('run_dir'):
            return Path(record['run_dir']).parent
        return Path(state_root) / 'antigravity' / eid.removeprefix('agy-') if state_root else None


    @staticmethod
    def _neon_safe_native_id(value):
        return isinstance(value, str) and bool(value) and '/' not in value and '\\' not in value and value not in ('.', '..')


    @staticmethod
    def _neon_native_files(native_root, native_session_id):
        """Return [(archive_member_name, disk_path), ...] for a Neon native conversation (empty when absent)."""
        if not native_root or not NeonTrim._neon_safe_native_id(native_session_id):
            return []
        root = Path(native_root)
        cid = native_session_id
        found = []
        conv_dir = root / 'conversations'
        for suffix in ('.db', '.db-wal', '.db-shm'):
            path = conv_dir / (cid + suffix)
            if path.exists() and not path.is_symlink() and path.is_file():
                found.append(('native/conversations/' + path.name, path))
        brain_dir = root / 'brain' / cid
        if brain_dir.is_dir() and not brain_dir.is_symlink():
            for path in sorted(brain_dir.rglob('*')):
                if path.is_symlink() or not path.is_file():
                    continue
                found.append(('native/brain/' + cid + '/' + path.relative_to(brain_dir).as_posix(), path))
        annotation = root / 'annotations' / (cid + '.pbtxt')
        if annotation.is_file() and not annotation.is_symlink():
            found.append(('native/annotations/' + annotation.name, annotation))
        return found


    @staticmethod
    def _neon_native_bytes(native_root, native_session_id):
        return sum(_trim_file_bytes(path) for _, path in NeonTrim._neon_native_files(native_root, native_session_id))


    @staticmethod
    def _neon_export_original(host, eid, *, max_attempts=3):
        """Read every stored agy_records and agy_events page of `eid` under one consistent `cut` (P1 rev 13 §5.3)."""
        host_uuid = eid.removeprefix('agy-')
        for _attempt in range(max_attempts):
            records_rows, events_rows, cut, record = [], [], None, None
            changed = False
            after = None
            while True:
                params = {'operation': 'export_original', 'execution_id': eid, 'part': 'records', 'limit': 200}
                if after is not None:
                    params['after'] = after
                page = host.call('antigravity', wait=False, **params)
                if page is None:
                    raise OriginalChanged(eid + ' is gone since it was verified')
                if not isinstance(page, dict) or page.get('execution_id') != eid or page.get('part') != 'records':
                    raise ValueError(f'{eid}: malformed export_original records page')
                page_cut = page.get('cut')
                if not isinstance(page_cut, dict) or not isinstance(page.get('rows'), list):
                    raise ValueError(f'{eid}: malformed export_original records page')
                if cut is None:
                    cut = page_cut
                    record = page.get('record')
                    if not isinstance(record, dict):
                        raise OriginalChanged(eid + ' export_original returned no execution record')
                    if record.get('forgotten'):
                        raise OriginalChanged(eid + ' is already forgotten on the host; live copy kept')
                elif page_cut != cut:
                    changed = True
                    break
                records_rows.extend(page['rows'])
                if not page.get('has_more'):
                    break
                nxt = page.get('next_after')
                if nxt is None or nxt == after:
                    raise ValueError(f'{eid}: export_original records cursor did not advance')
                after = nxt
            if changed:
                continue
            after = None
            while True:
                params = {'operation': 'export_original', 'execution_id': eid, 'part': 'events', 'limit': 200}
                if after is not None:
                    params['after'] = after
                page = host.call('antigravity', wait=False, **params)
                if page is None:
                    raise OriginalChanged(eid + ' is gone since it was verified')
                if not isinstance(page, dict) or page.get('execution_id') != eid or page.get('part') != 'events':
                    raise ValueError(f'{eid}: malformed export_original events page')
                page_cut = page.get('cut')
                if not isinstance(page_cut, dict) or not isinstance(page.get('rows'), list):
                    raise ValueError(f'{eid}: malformed export_original events page')
                if page_cut != cut:
                    changed = True
                    break
                events_rows.extend(page['rows'])
                if not page.get('has_more'):
                    break
                nxt = page.get('next_after')
                if nxt is None or nxt == after:
                    raise ValueError(f'{eid}: export_original events cursor did not advance')
                after = nxt
            if changed:
                continue
            exec_rows = [r for r in records_rows if isinstance(r, dict)
                         and r.get('kind') == 'execution' and r.get('record_key') == '']
            if len(exec_rows) != 1 or exec_rows[0].get('body') != record:
                raise ValueError(f'{eid}: export_original missing matching execution record row')
            if record.get('execution_id') != eid or record.get('host_uuid') != host_uuid:
                raise ValueError(f'{eid}: export_original execution record identity mismatch')
            return record, records_rows, events_rows, cut
        raise OriginalChanged(f'{eid} changed while reading export_original; live copy kept')


    @staticmethod
    def _neon_original_members(main, *, sources, host, state_root=None):
        """Build the three-part Neon original file list (run folder, native files, agy_records + agy_events)."""
        health = host.call('health', wait=False)
        if not isinstance(health, dict) or 'export_original' not in (health.get('antigravity_operations') or ()):
            raise OriginalChanged('host does not advertise export_original; live copy kept')
        eid = main['id']
        host_uuid = eid.removeprefix('agy-')
        record, records_rows, events_rows, cut = NeonTrim._neon_export_original(host, eid)
        now = int(time.time())
        files = []
        run_root = NeonTrim._neon_run_folder(record, state_root or health.get('state_root'), eid)
        if run_root and run_root.is_dir():
            prefix = 'run/' + host_uuid + '/'
            for path in sorted(run_root.rglob('*')):
                if path.is_symlink() or not path.is_file():
                    continue
                data, mtime = _read_unchanged(path)
                files.append((prefix + path.relative_to(run_root).as_posix(), str(path), data, mtime))
        native_id = record.get('native_session_id')
        if native_id is not None and native_id != '':
            if not NeonTrim._neon_safe_native_id(native_id):
                raise OriginalChanged(f'{eid}: invalid native_session_id {native_id!r}; live copy kept')
            for member_name, path in NeonTrim._neon_native_files(sources.antigravity_root, native_id):
                data, mtime = _read_unchanged(path)
                files.append((member_name, str(path), data, mtime))
        if sources.live_witness(main) != main['witness']:
            raise OriginalChanged(main['key'] + ' changed since it was verified')
        files.append(('agy-records.json', 'host antigravity export_original records ' + eid, _original_json(records_rows), now))
        files.append(('agy-events.json', 'host antigravity export_original events ' + eid, _original_json(events_rows), now))
        files.append(('agy-cut.json', 'host antigravity export_original cut ' + eid, _original_json(cut), now))
        if native_id:
            files.append(('native-index.json', 'Antigravity index for ' + native_id,
                          _original_json(NeonTrim._native_index(sources.antigravity_root, native_id)), now))
        return files


    @staticmethod
    def _neon_reinstate_pages(rows, *, limit=NEON_REINSTATE_PAGE_ROWS, max_bytes=NEON_REINSTATE_PAGE_BYTES):
        """Yield pages of `rows` in order, each at most `limit` rows and `max_bytes` UTF-8 JSON bytes (at least 1 row)."""
        batch, size = [], 0
        for row in rows:
            encoded = len(json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
            if batch and (len(batch) >= limit or size + encoded > max_bytes):
                yield batch
                batch, size = [], 0
            batch.append(row)
            size += encoded
        if batch:
            yield batch


    @staticmethod
    def _neon_read_card(host, eid, health, *, wait=False):
        ops = health.get('antigravity_operations') or () if isinstance(health, dict) else ()
        if 'card' in ops:
            return host.call('antigravity', operation='card', execution_id=eid, wait=wait)
        return host.call('antigravity', operation='state', execution_id=eid, wait=wait)


    @staticmethod
    def _restore_antigravity(original, sources, host, item):
        """Restore a Neon original's files without replacement, then call paged reinstate (P4 §6.1 N1.3); an execution-only original sends one empty records page, with running totals checked before commit."""
        if host is None:
            from oc_backend import HostConnection, host_socket
            host = HostConnection(host_socket())
        health = host.call('health', wait=True)
        if 'forget_native' in health.get('antigravity_operations', ()):
            return NeonTrim._restore_managed(original, sources, host, item)
        manifest, record = original['manifest'], original['record']
        eid = manifest['id']
        host_uuid = eid.removeprefix('agy-')
        card_ans = NeonTrim._neon_read_card(host, eid, health, wait=True)
        forgotten_state = history._neon_forgotten(card_ans)
        if forgotten_state == 'pending':
            item.update(outcome='forget-pending',
                        detail="forget is still removing this conversation's files; restore again when it is done")
            return []
        already_live = card_ans is not None and forgotten_state is None

        plans = []
        for name, data in original['members'].items():
            if name in ('manifest.json', 'agy-records.json', 'agy-events.json', 'agy-cut.json', 'native-index.json'):
                continue
            parts = name.split('/')
            if parts[0] == 'run':
                target = Path(health['state_root']).joinpath('antigravity', *parts[1:])
            else:
                target = Path(sources.antigravity_root).joinpath(*parts[1:])
            mtime_ns = int(original['mtimes'][name] * 1000000000)
            plans.append((target, data, mtime_ns))
        for target, data, _ in plans:
            if _restore_file_matches(target, data, False) == 'conflict':
                item.update(outcome='conflict', detail='existing target differs; nothing written: ' + str(target))
                return []
        written = []
        for target, data, mtime_ns in plans:
            if _restore_file_matches(target, data, False) == 'equal':
                continue
            status = _restore_link_file(target, data, mtime_ns, False)
            if status == 'conflict':
                item.update(outcome='conflict', detail='a target appeared with differing bytes: ' + str(target),
                            files_written=written)
                return []
            if status == 'written':
                written.append(str(target))
        for target, data, _ in plans:
            if _restore_file_matches(target, data, False) != 'equal':
                item.update(outcome='conflict', detail='target changed after writing: ' + str(target),
                            files_written=written)
                return []
        item['files_written'] = written
        item['cwd'] = record.get('cwd')

        implemented = set(health.get('implemented') or ())
        if not ({'reinstate', 'forget_neon'} <= implemented):
            item.update(outcome='waiting-for-host-restart', detail=(
                'files are back; the host needs N1 (forget_neon and Neon reinstate) via the Manager\'s guarded restart; '
                'then run the same command again'))
            return []

        answer = None
        if not already_live:
            live_early = False
            non_exec = [r for r in original['records'] if not (r['kind'] == 'execution' and r['record_key'] == '')]
            sent = {'records': 0, 'events': 0}
            for part, rows in (('records', non_exec), ('events', original['events'])):
                pages = NeonTrim._neon_reinstate_pages(rows) if rows or part != 'records' or original['events'] else [[]]
                for batch in pages:
                    page_ans = host.call('reinstate', execution_id=eid, part=part, rows=batch, wait=True)
                    if isinstance(page_ans, dict) and page_ans.get('reinstated') is False and page_ans.get('from') == 'live':
                        live_early = True
                        answer = page_ans
                        break
                    sent[part] += len(batch)
                    restored = page_ans.get('restored') if isinstance(page_ans, dict) else None
                    got_records = restored.get('records') if isinstance(restored, dict) else None
                    got_events = restored.get('events') if isinstance(restored, dict) else None
                    if (type(got_records) is not int or type(got_events) is not int
                            or got_records != sent['records'] or got_events != sent['events']):
                        item.update(
                            outcome='failed',
                            host=page_ans,
                            detail=(
                                f'files are back; host reinstate running totals mismatch on {part} page '
                                f'(expected records={sent["records"]}, events={sent["events"]}; '
                                f'host reported {restored!r}); commit not sent; run the same command again'
                            ),
                        )
                        return []
                if live_early:
                    break
            if not live_early:
                answer = host.call('reinstate', execution_id=eid, commit={'record': record}, wait=True)
            item['host'] = answer

        after = NeonTrim._neon_read_card(host, eid, health, wait=True)
        if after is None or history._neon_forgotten(after) is not None:
            item['detail'] = 'files are back; host did not verify the lifted Neon execution; run the same command again'
            return []
        reinstated = bool(isinstance(answer, dict) and answer.get('reinstated'))
        item['outcome'] = 'restored' if written or reinstated else 'already-restored'
        resumable = (answer.get('resumable') if isinstance(answer, dict) and isinstance(answer.get('resumable'), bool)
                     else health.get('antigravity_restore_resumable')
                     if isinstance(health.get('antigravity_restore_resumable'), bool)
                     else False if (not original.get('run_folder')
                                    or (record.get('native_session_id') and not original.get('native_files')))
                     else NEON_RESTORE_RESUMABLE)
        if resumable is True:
            item['resumability'] = 'resumable'
            item['detail'] = 'resumable: the next input loads it through session/load'
        else:
            item['resumability'] = 'readable, not resumable'
            item['detail'] = 'readable, not resumable: the conversation reads from History and the original; start a fresh seat for new work'
        return list(manifest['witnesses'])


    def _witness(self, original):
        parsed = history.read_original(original['path'])
        return {'cut': json.loads(parsed['members']['agy-cut.json']),
                'native': self._native_witness(parsed, original['path'])}


    @staticmethod
    def _native_witness(original, path):
        cid = original.get('record', {}).get('native_session_id') or original['manifest'].get('native_id')
        if not cid:
            return None
        return {'conversation': cid,
                'files': [{'path': f['name'].removeprefix('native/'), 'size': f['bytes'], 'sha256': f['sha256']}
                          for f in original['manifest']['files'] if f['name'].startswith('native/')],
                'original': {'name': str(path), 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}}


    @staticmethod
    def _native_index(root, cid):
        """Copy one committed index snapshot, including its WAL, without writing it."""
        import base64
        root = Path(root)
        result = {'conversation_id': cid, 'summary': [], 'parents': [], 'chunks': [], 'metadata': None}

        def copied(row):
            # raw_summary is a protobuf BLOB in the native schema. JSON records
            # its exact bytes rather than decoding it as text or dropping it.
            return {key: {'$bytes': base64.b64encode(value).decode('ascii')} if isinstance(value, bytes) else value
                    for key, value in dict(row).items()}
        index = root / 'conversation_summaries.db'
        if index.exists():
            con = sqlite3.connect(index.resolve().as_uri() + '?mode=ro', uri=True)
            con.row_factory = sqlite3.Row
            try:
                con.execute('BEGIN')
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for key, table in (('summary', 'conversation_summaries'), ('parents', 'conversation_parents'),
                                   ('chunks', 'conversations_fts')):
                    if table in tables:
                        result[key] = [copied(r) for r in con.execute('SELECT * FROM ' + table + ' WHERE conversation_id=?', (cid,))]
            finally:
                con.close()
        metadata = root / 'cache/conversation_metadata.json'
        if metadata.exists():
            body = json.loads(metadata.read_text(encoding='utf-8'))
            if isinstance(body, dict):
                result['metadata'] = (body.get('conversations') or body).get(cid)
            elif isinstance(body, list):
                result['metadata'] = [r for r in body if isinstance(r, dict) and
                                      (r.get('conversation_id') == cid or r.get('conversationId') == cid)]
        return result




_TRIM_ADAPTERS = {
    'claude': ClaudeTrim,
    'opencode': OpenCodeTrim,
    'antigravity': NeonTrim,
}


def _trim_adapters(**context):
    return {name: cls(**context) for name, cls in _TRIM_ADAPTERS.items()}


# @beacon[
#   id=history-trim@_write_originals,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Ask the adapter for every member of an action's removal closure, publish each full original and read it back by exact hashes before any forget request. Neon includes the export cut, annotations and native index snapshot; the same archive remains the witness for the adapter's effect-time call.,
# ]
def _write_originals(con, settings, row, removed, *, sources, host, state_root=None):
    """Everything one deletion removes, compressed beside the backups; returns the verified files.

    OpenCode: one file per removed session (session.json, messages.json). Claude: one file for
    the main conversation, holding its transcript, its folder and run folder, and host-record.json.
    Neon: one file for the execution, holding its run folder, native conversation files
    (conversations/<id>.db with -wal/-shm and brain/<id>/ when a native_session_id exists), and
    agy-records.json + agy-events.json from P1's export_original under one cut.
    Each file carries manifest.json (keys, stored witnesses, sources, sizes, SHA-256).
    The host-state observation stays fast even on a supplied required connection.
    """
    stored = {r['key']: dict(r) for r in con.execute(
        f"SELECT key,backend,id,program_core,title,created_at,witness,source_json FROM sessions WHERE key IN "
        f"({','.join('?' for _ in removed)})", tuple(removed))}
    missing = sorted(set(removed) - set(stored))
    if missing:
        raise OriginalChanged('not archived: ' + ', '.join(missing))
    groups = _trim_adapters()[row['backend']].original_groups(row, removed)
    adapters = _trim_adapters(sources=sources, host=host)
    written = []
    for keys in groups:
        main, now = stored[keys[0]], int(time.time())
        witnesses = {key: json.loads(stored[key]['witness']) for key in keys}
        files = adapters[main['backend']].original_members(main, row, keys, witnesses, state_root=state_root)
        manifest = {'format': 'session-history-original', 'format_version': 1, 'key': main['key'],
                    'backend': main['backend'], 'id': main['id'], 'program_core': main['program_core'],
                    'title': main['title'], 'created_at': main['created_at'], 'written_at': history.now_ms(),
                    'witnesses': witnesses, 'files': [{'name': name, 'source': source, 'bytes': len(data),
                    'sha256': hashlib.sha256(data).hexdigest()} for name, source, data, _ in files]}
        members = [('manifest.json', json.dumps(manifest, ensure_ascii=True, indent=1).encode('ascii'), now)]
        members += [(name, data, mtime) for name, _source, data, mtime in files]
        path = Path(settings.originals_dir) / history.period_for(main['created_at']) / (main['key'].replace(':', '-') + '.tar.gz')
        written.append({'key': main['key'], 'path': str(path), 'bytes': _publish_original(path, members),
                        'files': len(files)})
    return written


# @beacon[
#   id=opc-history@_freestanding_keeps,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=What trimming keeps whatever its age: the current primary Manager and every listed sub-session, the watch, the inbox and allocator agents (oc.sh managers' own state), every parked seat base, and every live doorbell waiter's target and holder. Any unreadable source returns an error that holds every freestanding conversation and every Manager.,
# ]
def _freestanding_keeps():
    """``{'conversations': {id: (rule, reason)}, 'targets': [wait targets], 'error': str | None}``, read once per plan."""
    keeps, targets = {}, []
    try:
        import oc_managers
        state = asyncio.run(oc_managers.manager_state())
        if not state.get('current'):
            raise ValueError('no current primary Manager found')
        for entry in state.get('sessions') or []:
            for conv in [entry.get('conversation') or {}] + list(entry.get('others') or []):
                if conv.get('id'):
                    keeps[conv['id']] = ('R5', f"Manager-Session-{entry.get('id')} ({entry.get('kind')}, {entry.get('state')}) is current")
        for name, conv in (('the watch', (state.get('watch') or {}).get('conversation')),
                           ("programs' ask target", (state.get('programs_ask') or {}).get('conversation'))):
            if isinstance(conv, dict) and conv.get('id'):
                keeps.setdefault(conv['id'], ('R1', f'{name} runs here'))
        for name in ('inbox_agent', 'allocator'):
            agent = state.get(name) or {}
            if agent.get('status') == 'unknown':
                raise ValueError(f"{name} unreadable: {agent.get('reason')}")
            if agent.get('session'):
                keeps.setdefault(agent['session'], ('R1', f"the current {name.replace('_', ' ')}"))
        import oc_seat
        for handle, sid in oc_seat.read_map().items():
            keeps.setdefault(sid, ('R1', f'parked seat base {handle}'))
        import oc_doorbells
        from oc_socket_wait import canonical
        for waiter in oc_doorbells.registered_waiters():
            if waiter.get('target'):
                targets.append(canonical(waiter['target']))
            if waiter.get('conversation'):
                keeps.setdefault(waiter['conversation'], ('R3', 'holds a live wait'))
    except BaseException as error:  # noqa: BLE001 — SystemExit from a bad seat map included: nothing is judged
        if isinstance(error, KeyboardInterrupt):
            raise
        return {'conversations': {}, 'targets': [], 'error': f'{type(error).__name__}: {error}'[:300]}
    return {'conversations': keeps, 'targets': targets, 'error': None}


def _waited_on(ident, socket, targets):
    """A live doorbell waiter names this conversation: its exact id, a unique-looking id prefix, or its socket."""
    from oc_socket_wait import canonical
    handle = canonical(socket) if isinstance(socket, str) and socket else None
    return any(t == ident or t == handle or (len(t) >= 11 and ident.startswith(t)) for t in targets if t)


_NAMED_CC = re.compile(r'(?<![0-9A-Za-z])cc-([0-9a-f]{8}(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?)(?![0-9a-f])')


_NAMED_AGY = re.compile(r'(?<![0-9A-Za-z])agy-([0-9a-f]{8}(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?)(?![0-9a-f])')


_NAMED_UUID = re.compile(r'(?<![0-9A-Za-z-])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9A-Za-z])')


_NAMED_SES = re.compile(r'(?<![0-9A-Za-z_])ses_[0-9A-Za-z]{8,}')


def _state_names(texts):
    """Every session id the texts name (whole ids and the short prefixes agents write), for _named."""
    names = set()
    for text in texts:
        text = html.unescape(text or '')
        names.update('cc-' + m.group(1) for m in _NAMED_CC.finditer(text))
        names.update('agy-' + m.group(1) for m in _NAMED_AGY.finditer(text))
        names.update('cc-' + m.group(0) for m in _NAMED_UUID.finditer(text))
        names.update(m.group(0) for m in _NAMED_SES.finditer(text))
    return names


def _named(ident, names):
    """The program's state names this session: its exact id, or a short prefix of it (cc- + 8 hex, ses_ + 8)."""
    return ident in names or any(len(name) >= 11 and ident.startswith(name) for name in names)


def _state_handles(texts):
    """Every Anchor Point handle the texts name, canonical: a baton may name a session by its socket alone."""
    from oc_socket_wait import canonical
    return {canonical(f'[ap:{core}]') for text in texts for core in re.findall(r'\[ap:([0-9A-Z]{6})\]', html.unescape(text or ''))}


# @beacon[
#   id=opc-history@_relay_named,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Session ids named anywhere in relay state files; a BACK resumes its leg. Each call lists and reads files afresh; a run-local SHA-256 cache reuses expensive decoding and regex extraction only for identical bytes, even if timestamps did not change. New or changed bytes are extracted, removed files leave the answer, and read failures still hold trimming. No cached eligibility or verification.,
# ]
def _relay_named(cache=None):
    """Read relay references, reusing extraction only for identical bytes.

    A BACK resumes a leg's own seat. Scan the same whole texts, not a second
    interpretation of relay JSON. Every recheck rereads and hashes the bytes:
    size/mtime/ctime can all stay equal across rapid same-size writes. No error,
    directory observation, or verification result is cached.
    """
    from oc_relay import state_root
    folder = state_root()
    cache = {} if cache is None else cache
    try:
        paths = sorted(path for path in folder.iterdir() if path.suffix == '.json')
    except FileNotFoundError:
        cache.clear()
        return set()
    names, present = set(), set(paths)
    for path in paths:
        data = path.read_bytes()
        digest = hashlib.sha256(data).digest()
        hit = cache.get(path)
        if hit is None or hit[0] != digest:
            found = _state_names([data.decode('utf-8')])
            cache[path] = digest, found
        else:
            found = hit[1]
        names.update(found)
    for path in set(cache) - present:
        del cache[path]
    return names


def _program_newest(points, days, now):
    """(newest, woke) for a program that is not sealed: the activity its sessions' idleness is measured against.

    `points` are its sessions' last-activity times (ms). Normally the newest of them (Dan's rule). When the newest run of
    activity (points at most `days` apart) began less than `days` ago, after a quiet spell longer than `days`, the
    program is measured as it was before it woke, from the newest activity before that spell: so a question to its
    Conductor after a holiday never, by itself, makes a session trimmable. `woke` then says when it woke and from what."""
    points = sorted({p for p in points if type(p) in (int, float)}, reverse=True)
    if not points:
        return None, None
    gap, start = days * 86400000, 0
    while start + 1 < len(points) and points[start] - points[start + 1] <= gap:
        start += 1
    if start + 1 < len(points) and now - points[start] < gap:
        return points[start + 1], {'woke_at': points[start], 'measured_from': points[start + 1]}
    return points[0], None


# @beacon[
#   id=opc-history@_program_trim_state,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=What trimming inside a program that is not sealed reads from Workflowy, once per program with a candidate: the root's pure raw program_interface, its seal and ConductorState references (the ConductorState title regex is local, no registry authority), then each remaining socket's newest landing from read_landing; a current PARTIAL holds its conversation. A seal not reopened, or anything unreadable or unparseable, holds the program.,
# ]
def _program_trim_state(wanted, workflowy_factory):
    """{core: {'name', 'persisted', 'error', 'names', 'handles', 'sockets': {handle: None | 'partial' | 'unreadable: …'}}}.

    `wanted` maps each core to [(session id, socket), …], its candidates; a socket is read only for a candidate the
    program's state names neither by id nor by socket. Failures are per core (a socket failure only for that socket).
    `names` and `handles` are sorted lists, so the plan file holds them and the executor's recheck reuses them."""
    from oc_common import Workflowy, extract_yaml_block, note_json, program_short_name
    from oc_archive_inventory import decode_record, title
    from oc_sessions import PERSIST_RE
    from oc_socket_wait import canonical
    from oc_landing import read_landing
    STATE_TITLE = re.compile(r"^\W*ConductorState(?:\s*·|\s*$)")   # `⚙️ ConductorState · …`; the emoji is optional
    out = {core: {'name': core, 'persisted': False, 'error': None, 'names': [], 'handles': [], 'sockets': {}}
           for core in wanted}

    async def read_state(wf, core):
        fact = out[core]
        name, note = await wf.read_note(f'[ap:{core}]')
        note = html.unescape(note or '')
        fact['name'], fact['persisted'] = program_short_name(name, core), bool(PERSIST_RE.search(name or ''))
        interface = (extract_yaml_block(note, "program_interface") or {}).get("program_interface")
        if not isinstance(interface, dict):
            raise ValueError('the root note has no readable program_interface')
        if interface.get('seal'):
            _, seal = await wf.read_note(str(interface['seal']))
            block = extract_yaml_block(html.unescape(seal or ''), 'program_seal') or {}
            state = (block.get('program_seal') or {}).get('state')
            if state != 'reopened':
                raise ValueError(f"its seal note says state {state or 'unreadable'} and the seal ledger has no line")
        texts = [note]
        if re.search(r'^\s*quick_state:', note, re.M):
            if not isinstance((extract_yaml_block(note, 'quick_state') or {}).get('quick_state'), dict):
                raise ValueError('quick_state does not parse')
        else:
            pointer = interface.get('state')
            if not pointer:
                reply = note_json(await wf.call('node', 'scry', {'root_handle': f'[ap:{core}]', 'depth': 1,
                                                                'allow_anchor_dock': True, 'size_limit': 0}))
                if not isinstance(reply, dict) or reply.get('success') is False or not isinstance(reply.get('root'), dict):
                    raise ValueError('its children could not be listed: ' + str(reply)[:200])
                titled = [child for child in reply.get('children') or []
                          if isinstance(child, dict) and STATE_TITLE.match(title({'name': child.get('name')}))]
                if len(titled) > 1:
                    raise ValueError('two root children are titled ⚙️ ConductorState ·')
                pointer = titled[0].get('id') if titled else None
            if pointer:
                _, state_note = await wf.read_note(str(pointer))
                if decode_record(html.unescape(state_note or ''), 'conductor_state') is None:
                    raise ValueError(f'its ConductorState {pointer} does not parse')
                texts.append(state_note)
        fact['names'], fact['handles'] = sorted(_state_names(texts)), sorted(_state_handles(texts))

    async def read():
        async with (workflowy_factory or Workflowy)() as wf:
            for core, candidates in wanted.items():
                try:
                    await read_state(wf, core)
                except Exception as error:
                    out[core]['error'] = f'{type(error).__name__}: {error}'[:300]
                    continue
                for ident, socket in candidates:
                    sockets = out[core]['sockets']
                    if (not socket or socket in sockets or _named(ident, out[core]['names'])
                            or canonical(socket) in out[core]['handles']):
                        continue
                    try:
                        _, body = await wf.read_note(socket)
                        marker = read_landing(html.unescape(body or ''))
                        sockets[socket] = 'partial' if marker.state == 'partial' else None
                    except Exception as error:
                        sockets[socket] = f'unreadable: {error}'[:200]

    try:
        asyncio.run(read())
    except Exception as error:
        for fact in out.values():
            fact['error'] = fact['error'] or f'Workflowy unavailable: {error}'[:300]
    return out


def _mark_page_rows(page):
    """The rows of one Room mark page: Room answers `items=[...]` at the top level, `data` is null or carries the same list."""
    holders = [page.get("data"), page] if isinstance(page, dict) else [page]
    for holder in holders:
        if isinstance(holder, list):
            return holder
        if isinstance(holder, dict):
            for name in ("rows", "marks", "notes", "items", "results"):
                if isinstance(holder.get(name), list):
                    return holder[name]
    return []


def _page_more(page):
    """Whether one Room mark page names another page after it."""
    data = page.get("data") if isinstance(page, dict) else None
    marker = page.get("has_more", page.get("more")) if isinstance(page, dict) else None
    if marker is None and isinstance(data, dict):
        marker = data.get("has_more", data.get("more"))
    return bool(marker)


def _page_cursor(page):
    """The cursor one Room mark page names for the next page."""
    data = page.get("data") if isinstance(page, dict) else None
    for holder in (page, data):
        if isinstance(holder, dict):
            for name in ("next_cursor", "cursor"):
                if holder.get(name) is not None:
                    return holder[name]
    return None


def _raise_mark_page(page):
    """Fail closed on one refused Room mark page; a pending migration keeps its own error."""
    from engine.mark import MarkMigrationPendingError
    error = page.get("error") if isinstance(page, dict) else None
    code = error.get("code") if isinstance(error, dict) else error
    message = error.get("message") if isinstance(error, dict) else page.get("message")
    if code == "mark_migration_pending" or message == "mark_migration_pending":
        raise MarkMigrationPendingError(message or "mark_migration_pending")
    raise RuntimeError(message or code or "the mark store could not be read")


def _page_refused(page):
    """True when one Room page reports a refusal (a page without ``ok`` is not refused)."""
    if not isinstance(page, dict):
        return False
    return page.get("ok") is False or bool(page.get("error"))


# @beacon[
#   id=history-trim@_room_pins,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=The trim policy's active stars and Keeps read only through Room, paged to the last page and converted to the wire-key pin document R1 to R7 consume. A refused page raises MarkMigrationPendingError instead of falling back to an empty or JSON document, so an unmigrated store blocks every trim rather than trimming everything.,
# ]
def _room_pins():
    """The active star/Keep standing document via Room.marks only; an unmigrated store fails closed."""
    from engine.mark import addresses
    from engine.room import Room
    room = Room.open()
    try:
        pinned, kept = {}, set()
        for kind in ('star', 'keep'):
            cursor = None
            while True:
                page = room.marks(kind=kind, limit=100, cursor=cursor)
                if _page_refused(page):
                    _raise_mark_page(page)
                for row in _mark_page_rows(page):
                    subject = row.get('subject')
                    if not isinstance(subject, str):
                        continue
                    if kind == 'keep':
                        kept.add(subject)
                    elif subject.startswith(('program:', 'session:')):
                        pinned[addresses.to_wire(subject)] = {'pinned_at': row.get('set_at')}
                if not _page_more(page):
                    break
                cursor = _page_cursor(page)
        for subject in kept:
            if not subject.startswith(('program:', 'session:')):
                continue
            wire = addresses.to_wire(subject)
            if wire in pinned:
                pinned[wire]['mark'] = 'keep'
        return {'state': 'ok', 'pins': pinned, 'path': str(room.store.path or ''), 'detail': ''}
    finally:
        room.store.close()


def _active_session_references(active_refs=None):
    """Room.active_session_references() with its store closed in finally; a test may inject the answer."""
    if active_refs is not None:
        return active_refs() if callable(active_refs) else active_refs
    from engine.room import Room
    room = Room.open()
    try:
        return room.active_session_references()
    finally:
        room.store.close()


def _reference_state(active_refs=None):
    """(referenced session ids, error): any Room failure or non-ok coverage is fatal, never an empty set."""
    try:
        answer = _active_session_references(active_refs)
    except Exception as error:
        return set(), f'{type(error).__name__}: {error}'[:300]
    if not isinstance(answer, dict) or answer.get('ok') is not True or answer.get('error') is not None:
        return set(), 'the answer is not ok'
    coverage = answer.get('coverage')
    if not isinstance(coverage, dict) or coverage.get('store') != 'ok':
        return set(), 'store coverage is not ok'
    data = answer.get('data')
    sessions = data.get('sessions') if isinstance(data, dict) else None
    if not isinstance(sessions, list) or any(not isinstance(item, str) or not item for item in sessions):
        return set(), 'the session list is missing or malformed'
    return set(sessions), None


def _escalation_state(health):
    """(open escalation execution ids, error): absent or malformed Host.health escalation state is fatal."""
    if not isinstance(health, dict):
        return set(), 'host health is unreadable'
    count, sessions = health.get('open_escalations'), health.get('open_escalation_sessions')
    if type(count) is not int or count < 0 or not isinstance(sessions, list):
        return set(), 'open escalation state is missing or malformed'
    if any(not isinstance(item, str) or not item.startswith('cc-') for item in sessions):
        return set(), 'an open escalation session id is malformed'
    named = set(sessions)
    if count == 0 and named:
        return set(), 'the open escalation count disagrees with its session list'
    if count > 0 and not named:
        return set(), 'open escalations are reported without a session list'
    if len(named) > count:
        return set(), 'more distinct escalation sessions are reported than open escalations'
    return named, None


# @beacon[
#   id=history-trim@plan,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=The shared R1 to R7 policy consumes normalized adapter inventories and evidence. Keep, program or session stars (read only through Room.marks, never a JSON or MarkStore path), persist, current work, program references, closure and verified backups retain their holds; the seven-day activation grace and the first-launch grace floor (freestanding, unsealed and sealed-program members) are unchanged. Room.active_session_references() must answer ok with ok store coverage or every row is held, every referenced session eid is held, and an absent or unreadable Host.health open-escalation state holds every row while named open escalations hold their sessions. One-key now bypasses age only. The core contains no runtime branch.,
# ]
def plan(now=None, *, con=None, settings=None, sources=None, host=None, workflowy_factory=None,
         pins=None, older_than_days=None, ledger=None, program_facts=None, recheck_key=None, exports=None,
         programs=None, automatic=False, keeps=None, program_states=None, relay_cache=None, ignore_age=False,
         active_refs=None):
    """The shared R1 to R7 policy. Adapters enumerate and judge runtime evidence.

    ignore_age belongs only to trim_one's --now door. It changes no structural
    hold, verification, owner proof or original requirement.

    active_refs is the test seam for Room.active_session_references(): a dict
    answer or a callable returning one. By default Room is opened and closed here.
    An unreadable reference or host escalation answer holds every row.
    """
    from oc_backend import HostConnection, host_socket
    from oc_socket_wait import canonical
    start = time.perf_counter()
    now = history.now_ms() if now is None else now
    settings, sources = settings or oc_history_settings.load(), sources or history.Sources()
    ledger = oc_seal_ledger.read() if ledger is None else ledger
    if pins is None:
        standing = _room_pins()
        pinned = standing['pins']
    else:
        standing = pins.standing()
        pinned = standing['pins']
    owned = con is None
    if owned:
        con = history.open_archive(settings.archive_path, readonly=True)
    try:
        sources._history_con, sources._history_writable = con, False
        references, reference_error = _reference_state(active_refs)
        keep_since = int(history.meta_get(con, 'keep_rule_since') or 0)
        columns = ('key,unit_key,backend,id,native_uuid,program_core,parent_key,kind,role,title,source_json,'
                   'raw_bytes,pruned_at,is_subagent,agent_id')
        if con and 'restored_at' in {r[1] for r in con.execute('PRAGMA table_info(sessions)')}:
            columns += ',restored_at'
        archived = {r['key']: dict(r) for r in con.execute('SELECT ' + columns + ' FROM sessions')} if con else {}
        rows = {key: {**row, 'evidence': 'archive-only'} for key, row in archived.items()}
        adapters = _trim_adapters(sources=sources, host=host, archived=archived)
        failures, errors = [], {}
        if reference_error:
            failures.append({'source': 'room-active-refs', 'reason': reference_error})

        def inventory(adapter, scope):
            try:
                rows.update((r['key'], r) for r in adapter.inventory(scope))
            except Exception as error:
                errors[(adapter.backend, scope.get('core'))] = str(error)
                failures.append({'source': adapter.backend, 'core': scope.get('core'), 'reason': str(error)})

        for adapter in adapters.values():
            if adapter.initial_inventory:
                inventory(adapter, {})
        all_cores = set(ledger) | {r['program_core'] for r in rows.values() if r.get('program_core')}
        if programs is not None:
            all_cores &= {_core(p) or p for p in programs}
        target = rows.get(recheck_key, {}) if recheck_key else {}
        if recheck_key:
            all_cores = {target.get('program_core')} - {None}
        loose = programs is None and not target.get('program_core')
        days = settings.trim_sealed_days if older_than_days is None else older_than_days
        free_days, member_days = settings.trim_freestanding_days, settings.trim_program_idle_days
        eligible_at = {core: max(ledger[core]['sealed_at'] + days * 86400000,
                                keep_since + 7 * 86400000 if keep_since else 0)
                       for core in all_cores if core in ledger}
        old = sorted(core for core, at in eligible_at.items() if ignore_age or at <= now)
        facts = (program_facts if program_facts is not None else _trim_program_notes(old, ledger, workflowy_factory)) if old else {}
        viable = [core for core in old if facts.get(core, {}).get('sealed')]
        unsealed = sorted(core for core in all_cores if core not in ledger)
        for adapter in adapters.values():
            if adapter.initial_inventory:
                continue
            if loose and (not recheck_key or recheck_key.split(':', 1)[0] == adapter.backend):
                inventory(adapter, {'loose': True, **({'key': recheck_key} if recheck_key else {})})
            for core in unsealed + viable:
                inventory(adapter, {'core': core})
        live = {key: r for key, r in rows.items() if r['evidence'] == 'live'}
        if viable or any(r.get('program_core') in unsealed or not r.get('program_core') for r in live.values()):
            for adapter in adapters.values():
                if hasattr(adapter, 'refresh_status') and (adapter.backend, None) not in errors:
                    try:
                        adapter.refresh_status()
                    except Exception as error:
                        errors[(adapter.backend, None)] = str(error)
                        failures.append({'source': adapter.backend, 'reason': str(error)})
        health = {}
        if viable or any(not r.get('program_core') or adapters[r['backend']].can_trim_needs_health for r in live.values()):
            try:
                host = host or HostConnection(host_socket())
                health = host.call('health', wait=False)
            except Exception as error:
                failures.append({'source': 'host-health', 'reason': str(error)})
        if not health and live:
            # The escalation gate needs the host's own answer; never plan an offered row without it.
            try:
                host = host or HostConnection(host_socket())
                health = host.call('health', wait=False)
            except Exception as error:
                failures.append({'source': 'host-health', 'reason': str(error)})
        for adapter in adapters.values():
            adapter.host, adapter.health = host, health
        if live or viable:
            escalations, escalation_error = _escalation_state(health)
            if escalation_error:
                failures.append({'source': 'host-escalations', 'reason': escalation_error})
        else:
            escalations, escalation_error = set(), None
        selected = set(_trim_descendants(live, recheck_key)) if recheck_key else set(rows)
        exports = exports or history.ExportIndex(settings)
        groups, pending = [], {}

        def exclude(row, rule, reason, blocked_by=None):
            row.update(eligible=False, rule=rule, reason=reason, blocked_by=blocked_by)

        def manager(row):
            return bool(row.get('manager') or str(row.get('role') or '').lower() == 'manager'
                        or archived.get(row['key'], {}).get('role') == 'manager')

        def kept(row):
            nonlocal keeps
            if keeps is None:
                keeps = _freestanding_keeps()
            if keeps.get('error'):
                return 'R5' if manager(row) else 'R1', 'current Managers, standing agents and live waits unreadable: ' + keeps['error'], None
            value = keeps['conversations'].get(row['id'])
            if value:
                return ('R5' if manager(row) else value[0]), value[1], None
            if _waited_on(row['id'], adapters[row['backend']].socket(row), keeps['targets']):
                return 'R3', 'watched by a live wait', None

        def root(row):
            seen = set()
            while row.get('parent_key') in rows and row['key'] not in seen:
                seen.add(row['key'])
                row = rows[row['parent_key']]
            return row

        def host_hold(row):
            """R3 fail-closed holds for Room's active references and Host.health's open escalations."""
            if reference_error:
                return 'R3', 'active session references unreadable: ' + reference_error, 'room-active-refs'
            if row.get('id') in references:
                return 'R3', 'an active session reference (open item, leg or tenure)', row['id']
            if escalation_error:
                return 'R3', 'host escalation state unreadable: ' + escalation_error, 'host-escalations'
            if row.get('id') in escalations:
                return 'R3', 'an open escalation', row['id']

        def admit(row):
            if hold := host_hold(row):
                exclude(row, *hold)
                return
            ok, rule, reason, by = adapters[row['backend']].can_trim(row)
            if not ok:
                exclude(row, rule, reason, by)
                return
            ok, reason = history.verified(row['key'], con=con, settings=settings, sources=sources, exports=exports)
            row['verification'] = reason
            if ok:
                row.update(eligible=True, rule=None, reason='ok', blocked_by=None)
            else:
                exclude(row, 'R7', reason)

        fork_bases = {adapters[r['backend']].labels(r).get('seat_base') for r in live.values()}
        fork_bases |= {adapters[r['backend']].labels(r).get('warm_sid') for r in live.values()}
        relay, relay_error = set(), None
        if unsealed:
            try:
                relay = _relay_named(relay_cache)
            except Exception as error:
                relay_error = f'{type(error).__name__}: {error}'[:300]
                failures.append({'source': 'relay', 'reason': relay_error})

        def source_problem(core, backend=None):
            for adapter in adapters.values():
                if backend is not None and adapter.backend != backend:
                    continue
                error = errors.get((adapter.backend, core))
                if core is None or adapter.initial_inventory:
                    error = error or errors.get((adapter.backend, None))
                if error:
                    return 'R3', adapter.backend + ' live membership or status is unavailable: ' + error, adapter.backend + ':*'

        def member_hold(row, *, core=None, cutoff=None, conductors=()):
            if hold := host_hold(row):
                return hold
            parent = root(row)
            adapter = adapters[parent['backend']]
            fields, ident = adapter.labels(parent), parent['id']
            if row['evidence'] != 'live' or row.get('already_archived') or parent['evidence'] != 'live':
                return 'R7', 'source-gone', None
            if row.get('unclear') or parent.get('unclear'):
                return 'R1', f'its program is unclear ({row.get("unclear") or parent.get("unclear")})', None
            if hold := kept(parent):
                return ('R2', hold[1], hold[2]) if core and hold[0] == 'R1' else hold
            if fields.get('kind') == 'warm':
                return 'R2' if core else 'R1', 'a parked seat base', None
            if adapter.live(parent) or adapters[row['backend']].live(row):
                return 'R3', 'live or waiting work', parent['key']
            if not adapter.ended(parent):
                return 'R3', 'not ended on the host', parent['key']
            if core:
                if fields.get('pre_pass') or ident in fork_bases:
                    return 'R2', 'a pre-pass or fork base the program can fork again', None
                if ident in conductors:
                    return 'R2', "the program's newest Conductor", None
                if _named(ident, relay):
                    return 'R2', 'a relay series leg (a BACK resumes it)', None
            if standing['state'] != 'ok':
                return 'R4', f"★ store {standing['state']}: {standing['path']}" + (
                    f" ({standing['detail']})" if standing.get('detail') else ''), 'star-store'
            if 'session:' + parent['key'] in pinned:
                return 'R4', 'conversation is starred', 'session:' + parent['key']
            last, launched = adapter.activity(parent), adapter.launched(parent)
            if not ignore_age and (last is None or cutoff is None):
                return 'R2' if core else 'R1', 'no activity time', None
            if not ignore_age and (last > cutoff or (launched is not None and launched > cutoff)):
                return ('R2', f"active within {member_days:g} days of its program's newest activity", None) if core else (
                    'R1', f'active within the last {free_days:g} days', None)
            if automatic and row.get('restored_at') is not None:
                return 'R7', 'restored by hand; automatic trimming keeps it live', None

        for core in sorted(all_cores):
            members = [r for r in rows.values() if r.get('program_core') == core]
            fact, entry = facts.get(core, {}), ledger.get(core)
            group = {'core': core, 'name': fact.get('name', core), 'sealed_at': (entry or {}).get('sealed_at'),
                     'eligible_at': eligible_at.get(core), 'seal': fact.get('seal') or (entry or {}).get('seal'),
                     'sealed': fact.get('sealed', False), 'persisted': fact.get('persisted', False),
                     'sessions': members, 'exclusion': None}
            groups.append(group)
            problem = source_problem(core) if not entry or core in viable else None
            if entry:
                if core not in old:
                    problem = ('R2', 'Keep rule activated less than 7 days ago' if keep_since and now < keep_since + 7 * 86400000
                               else f'program was sealed less than {days:g} days ago', None)
                elif not fact.get('sealed'):
                    problem = ('R2', 'seal is not in force (state is not sealed)' + (
                        ': ' + fact['seal_error'] if fact.get('seal_error') else ''), None)
                if problem is None:
                    for row in members:
                        adapter = adapters[row['backend']]
                        if row['evidence'] != 'live' or row.get('delete_with') or row.get('already_archived'):
                            continue
                        if adapter.live(row) or not adapter.ended(row):
                            problem = ('R3', 'program has live or waiting work' if adapter.live(row) else 'not ended on the host', row['key'])
                            break
            elif relay_error:
                problem = ('R2', 'relay series state unreadable: ' + relay_error, 'relay')
            if problem is None and standing['state'] != 'ok':
                problem = ('R4', f"★ store {standing['state']}: {standing['path']}" + (
                    f" ({standing['detail']})" if standing.get('detail') else ''), 'star-store')
            pin = 'program:' + core
            if entry and problem is None:
                if pinned.get(pin, {}).get('mark') == 'keep':
                    problem = ('R4', 'program is kept', pin)
                elif pin in pinned:
                    problem = ('R4', 'program is starred', pin)
            if problem:
                group['exclusion'] = dict(zip(('rule', 'reason', 'blocked_by'), problem))
            if not entry:
                newest, woke = _program_newest([adapters[r['backend']].activity(r) for r in members
                                               if r['evidence'] == 'live' and not r.get('delete_with')], member_days, now)
                group.update(unsealed=True, newest_activity=newest, woke=woke)
                conductors = [r for r in members if r['evidence'] == 'live' and str(r.get('role') or '').lower() == 'conductor']
                def number(row):
                    value = adapters[row['backend']].labels(row).get('registry_n')
                    return value if type(value) is int else -1

                newest_conductors = ({max(conductors, key=lambda r: (number(r),
                                        adapters[r['backend']].activity(r) or 0))['id'],
                                      max(conductors, key=lambda r: adapters[r['backend']].activity(r) or 0)['id']} if conductors else set())
            for row in members:
                hold = problem
                if hold is None and entry:
                    hold = (kept(row) if manager(row) else None)
                    if hold is None and (fact.get('persisted') or fact.get('root_error')):
                        hold = ('R6', '#oc-persist program' if fact.get('persisted') else 'program root unavailable: ' + fact['root_error'], None)
                    if hold is None and (row['evidence'] != 'live' or row.get('already_archived')):
                        hold = ('R7', 'source-gone' if core in viable else 'live membership not enumerated', None)
                    if hold is None and automatic and row.get('restored_at') is not None:
                        hold = ('R7', 'restored by hand; automatic trimming keeps it live', None)
                    if hold is None and not ignore_age:
                        launched = adapters[row['backend']].launched(row)
                        if launched is not None and launched > now - member_days * 86400000:
                            hold = ('R2', f'launched within the last {member_days:g} days', None)
                elif hold is None:
                    hold = member_hold(row, core=core, cutoff=newest - member_days * 86400000 if newest is not None else None,
                                       conductors=newest_conductors)
                if hold is None:
                    hold = host_hold(row)
                if hold:
                    exclude(row, *hold)
                elif not entry:
                    pending.setdefault(core, []).append(row)
                elif row['key'] in selected:
                    admit(row)
            if recheck_key:
                group['sessions'] = [r for r in members if r['key'] in selected]
        states = dict(program_states or {})
        wanted = {core: [(root(r)['id'], adapters[root(r)['backend']].socket(root(r))) for r in candidates]
                  for core, candidates in pending.items() if core not in states}
        if wanted:
            states.update(_program_trim_state(wanted, workflowy_factory))
        for core, candidates in pending.items():
            state = states.get(core) or {'error': 'program state not read', 'names': [], 'sockets': {}}
            group = next(g for g in groups if g['core'] == core)
            group.update(name=state.get('name') or group['name'], persisted=bool(state.get('persisted')))
            for row in candidates:
                parent = root(row)
                socket = adapters[parent['backend']].socket(parent)
                seen = state.get('sockets') or {}
                hold = None
                if state.get('error'):
                    hold = ('R2', 'program state unreadable: ' + state['error'], 'program:' + core)
                elif state.get('persisted'):
                    hold = ('R6', '#oc-persist program', None)
                elif _named(parent['id'], state.get('names') or ()):
                    hold = ('R2', "named by its program's state (root note or ConductorState)", None)
                elif socket and canonical(socket) in set(state.get('handles') or ()):
                    hold = ('R2', "its socket is named by its program's state (root note or ConductorState)", socket)
                elif socket and socket not in seen:
                    hold = ('R2', 'its socket was not read', socket)
                elif socket and seen[socket]:
                    hold = ('R2', 'its socket holds a ## PARTIAL' if seen[socket] == 'partial' else 'its socket is ' + seen[socket], socket)
                if hold is None:
                    hold = host_hold(row)
                if hold:
                    exclude(row, *hold)
                elif row['key'] in selected:
                    admit(row)
        freestanding = [r for r in rows.values() if not r.get('program_core') and r['key'] in selected] if loose else []
        for row in freestanding:
            hold = source_problem(None, row['backend']) or member_hold(row, cutoff=now - free_days * 86400000)
            if hold:
                exclude(row, *hold)
            else:
                admit(row)
        for row in live.values():
            if row['key'] not in selected or not row.get('eligible'):
                continue
            row['removes'] = _trim_descendants(live, row['key'])
            for key in row['removes']:
                child = rows[key]
                if not child.get('eligible'):
                    exclude(row, 'R7', f"deletion would remove a kept conversation ({child.get('rule')}: {child.get('reason')})", key)
                    break
        for row in live.values():
            if row.get('eligible') and row.get('delete_with') and not rows[row['delete_with']].get('eligible'):
                exclude(row, 'R7', 'main conversation is kept', row['delete_with'])
        offered = [r for group in groups for r in group['sessions']] + freestanding
        totals = dict.fromkeys((name for a in adapters.values() for name in getattr(a, 'byte_stores', ())), 0)
        eligible = [r for r in offered if r.get('eligible')]
        for row in eligible:
            sizes = dict.fromkeys(totals, 0)
            try:
                sizes.update(adapters[row['backend']].bytes(row))
            except OSError as error:
                row['bytes_error'] = str(error)
            row['bytes'] = sizes
            for store, size in sizes.items():
                totals[store] += size
        host_caps = {name: name in (health.get('implemented') or ()) for name in
                     {getattr(a, 'forget_capability', None) for a in adapters.values()
                      if getattr(a, 'forget_capability', None)} | {'hold'}}
        host_caps.update(antigravity_operations=health.get('antigravity_operations') or [], state_root=health.get('state_root'))
        host_caps['runtime_health'] = health
        originals = sum(not r.get('delete_with') and adapters[r['backend']].can_forget(host_caps) for r in eligible)
        return {'created_at': now, 'trim_sealed_days': days, 'trim_enabled': settings.trim_enabled,
                'keep_rule_since': keep_since or None, 'trim_freestanding_days': free_days,
                'trim_program_idle_days': member_days, 'keeps': keeps, 'program_states': states,
                'stars': {'state': standing.get('state'), 'path': standing.get('path')},
                'programs': groups, 'freestanding': freestanding, 'eligible': [r['key'] for r in eligible],
                'summary': {'programs': sum(any(r.get('eligible') for r in g['sessions']) for g in groups),
                    'sessions': len(eligible), 'backends': dict(Counter(r['backend'] for r in eligible)), 'bytes': totals,
                    'checks': {'managers': sum(manager(r) for r in eligible),
                               'unsealed_programs': sum(any(r.get('eligible') for r in g['sessions']) and not g['sealed'] for g in groups),
                               'held_units': sum('program:' + g['core'] in pinned or
                                   any('session:' + r['key'] in pinned for r in g['sessions']) for g in groups)
                                   + len({root(r)['key'] for r in freestanding if 'session:' + root(r)['key'] in pinned}),
                               'unverified_sessions': sum(r.get('verification') != 'ok' for r in eligible)},
                    'excluded_by_rule': dict(Counter(r.get('rule') for r in offered if not r.get('eligible')))},
                'host': host_caps, 'originals': {'dir': settings.originals_dir, 'files': originals},
                'program_facts': facts, 'source_failures': failures,
                'metrics': json.loads(history.compact(
                    vars(getattr(sources, 'metrics', None)) if getattr(sources, 'metrics', None) is not None else {})),
                'inventory': getattr(sources, 'neon_inventory_status', None),
                'duration_seconds': time.perf_counter() - start,
                'legacy_copies': "not measured by the archiver (OpenCode's database is not read; §5 D9)"}
    finally:
        if owned and con is not None:
            con.close()




# @beacon[
#   id=opc-history@_write_plan,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The sole unchanged-format plan writer: after success with trim enabled and trim_plans_keep set remove older exact-name plans beyond the newest observed count independently of retention_rules_enabled while protecting this pass's own plan. Cleanup errors append through the permanent receipt owner and never fail the write; overlaps may leave surplus until a quiescent pass.,
# ]
def _write_plan(plan, settings):
    """Write unchanged plan bytes/path, then retain newest plans when trim is on.

    A configured trim_plans_keep is independent of retention_rules_enabled.
    Only exact-name regular files beside archive_path are candidates. Own P is
    protected even when superseded; overlap/error surplus is not a completed
    bound. No diagnostic, permanent receipt or legacy gzip is owned here.
    """
    folder = Path(settings.archive_path).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.fromtimestamp(plan['created_at'] / 1000, timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    path = folder / f'prune-plan-{stamp}.json'
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as output:
        output.write(history.compact(plan) + '\n')
    if getattr(settings, 'trim_enabled', False) and getattr(settings, 'trim_plans_keep', None) is not None:
        keep = max(1, int(getattr(settings, 'trim_plans_keep', oc_history_settings.DEFAULTS['trim_plans_keep'])))
        try:
            with os.scandir(folder) as entries:
                plans = sorted((folder / entry.name for entry in entries
                                if history.TRIM_PLAN_RE.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)),
                               key=lambda candidate: candidate.name)
        except OSError as error:
            history.history_log(f'trim plan retention: could not list {folder}: {error}', settings)
        else:
            for old in plans[:-keep]:
                if old == path:
                    continue
                try:
                    old.unlink()
                except FileNotFoundError:
                    pass
                except OSError as error:
                    history.history_log(f'trim plan retention: could not remove {old.name}: {error}', settings)
    return str(path)


def _trim_rows(plan):
    return {r['key']: r for g in plan['programs'] for r in g['sessions']} | {
        r['key']: r for r in plan['freestanding']}


def _mark_pruned(con, keys):
    """Record an observed completed deletion, advancing the existing export clock."""
    changed = []
    con.execute('BEGIN IMMEDIATE')
    try:
        latest = con.execute('''SELECT max(max(s.archived_at,coalesce(s.pruned_at,0),coalesce(u.archived_at,0)))
            FROM sessions s LEFT JOIN units u ON u.unit_key=s.unit_key''').fetchone()[0]
        at = max(history.now_ms(), (latest or 0) + 1)
        for key in keys:
            if con.execute('UPDATE sessions SET pruned_at=? WHERE key=? AND pruned_at IS NULL', (at, key)).rowcount:
                changed.append(key)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return changed


# @beacon[
#   id=opc-history@_mark_restored,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=For verified restored keys, durably record restored_at and clear pruned_at together, advancing archived_at beyond the export clock. Repeated completed restores write nothing; the next export heals interrupted publication.,
# ]
def _mark_restored(con, keys):
    """Record hand restoration only for verified live keys; retain it across explicit re-trims."""
    changed = []
    con.execute('BEGIN IMMEDIATE')
    try:
        # Keep the clock expression identical to _mark_pruned; lowering through
        # would otherwise leave an image saying trimmed after a successful restore.
        latest = con.execute('''SELECT max(max(s.archived_at,coalesce(s.pruned_at,0),coalesce(u.archived_at,0)))
            FROM sessions s LEFT JOIN units u ON u.unit_key=s.unit_key''').fetchone()[0]
        at = max(history.now_ms(), (latest or 0) + 1)
        for key in keys:
            if con.execute('UPDATE sessions SET pruned_at=NULL,restored_at=coalesce(restored_at,?),archived_at=? '
                           'WHERE key=? AND (pruned_at IS NOT NULL OR restored_at IS NULL)', (at, at, key)).rowcount:
                changed.append(key)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return changed










def _restore_file_matches(path, data, transcript):
    """Absent, equal/grown or conflict; planning never changes a target."""
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        return 'absent'
    except IsADirectoryError:
        return 'conflict'
    if hashlib.sha256(current).digest() == hashlib.sha256(data).digest() or transcript and current.startswith(data):
        return 'equal'
    return 'conflict'


def _restore_private_dirs(folder):
    """Every newly created directory is 0700; existing directories are never chmodded."""
    absent, current = [], folder
    while not current.exists():
        absent.append(current)
        current = current.parent
    for path in reversed(absent):
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            if not path.is_dir():
                raise


def _restore_link_file(path, data, mtime_ns, transcript, *, staging=None):
    """Publish a complete file by no-replace link; native temporary bytes stay in the host restore folder."""
    _restore_private_dirs(path.parent)
    staging = Path(staging) if staging is not None else path.parent
    _restore_private_dirs(staging)
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=staging)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), 0o600)
            os.utime(out.fileno(), ns=(mtime_ns, mtime_ns))
            os.fsync(out.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            if _restore_file_matches(path, data, transcript) != 'equal':
                return 'conflict'
            return 'equal'
        return 'written'
    finally:
        os.unlink(temp)




# @beacon[
#   id=history-trim@restore,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Restore one permanent History key through its adapter from a verified read-only original. Native restore starts on the host before files and carries the restore id through pages and commit; files replace nothing, parked files are never opened and index rows are never written. Only verified restored keys clear trim marks and republish images.,
# ]
def restore(key, *, con=None, settings=None, sources=None, host=None):
    """Parent-first native restore; reconcile or healing its image is restored, a completed re-run is not.

    Publication recovery changes only the outcome label, never the writer rule or native data.
    """
    settings = settings or oc_history_settings.load()
    sources = sources or history.Sources()
    owned = con is None
    if owned:
        history.seed_missing(settings)
        con = history.open_archive(settings.archive_path)
    adapters = _trim_adapters(sources=sources, host=host, settings=settings)
    result = {'key': key, 'conversations': [], 'history_cleared': [], 'exports': {'exported': [], 'failures': []}}
    try:
        key = result['key'] = history._restore_key(key)
        adapter = next(a for a in adapters.values() if key.startswith(a.backend + ':') or
                       (getattr(a, 'native_prefix', None) and key.startswith(a.native_prefix)))
        rows = adapter.restore_rows(con, key)
    except Exception as error:
        rows = []
        result['conversations'].append({'key': key, 'backend': key.split(':')[0], 'outcome': 'failed',
            'original': None, 'detail': str(error), 'differences': [], 'not_imported': []})
    verified_keys = []
    for row in rows:
        path = Path(row['_original_path']) if row.get('_original_path') else history.original_path(settings, row)
        item = {'key': row['key'], 'backend': row['backend'], 'outcome': 'failed', 'original': str(path),
                'detail': '', 'differences': [], 'not_imported': []}
        result['conversations'].append(item)
        try:
            original = history.read_original(path)
            original['_path'] = str(path)
            verified_keys.extend(adapters[row['backend']].restore(original, sources, host, item))
        except Exception as error:
            item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
            if isinstance(error, history.OriginalUnusable):
                item['original_verdict'] = error.kind
        if item['outcome'] not in ('restored', 'already-restored'):
            break
    if verified_keys:
        try:
            result['history_cleared'] = _mark_restored(con, verified_keys)
            completed = set(result['history_cleared'])
            # Also heals H-1, a previous run stopped after reconcile but before export.
            result['exports'] = history.export_archive(con, settings)
            published = {image['period'] for image in result['exports']['exported']}
            if published:
                for verified_key in verified_keys:
                    row = con.execute('SELECT created_at FROM sessions WHERE key=?', (verified_key,)).fetchone()
                    if row is not None and history.period_for(row['created_at'], settings.export_grain) in published:
                        completed.add(verified_key)
            for item in result['conversations']:
                if item['outcome'] == 'already-restored' and (item['key'] in completed or (
                        adapters[item['backend']].owns_children and any(key.startswith(item['key'] + '/') for key in completed))):
                    item['outcome'] = 'restored'
        except Exception as error:
            result['conversations'][-1].update(outcome='failed', detail='native data is back; History reconcile/publication: ' + str(error))
    for item in result['conversations']:
        history.history_log('restore ' + history.compact(item), settings)
    if owned:
        con.close()
    return result




# @beacon[
#   id=history-trim@run,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=The one trim executor for the sweep and both CLI doors: reuse the sweep's held maintenance lock or acquire it for standalone calls, read the active star/Keep document only through Room.marks (fail closed pre-migration), then lock each removal closure, replan (re-reading Room.active_session_references and the Host.health escalation state), publish and read back originals, verify again, ask the adapter to forget and observe completion before stamping. Capture admission stays independent. Automatic runs include the capability-gated native sweep and pack bookkeeping only after a program is wholly trimmed.,
# ]
def run(con=None, settings=None, *, sources=None, host=None, workflowy_factory=None, pins=None,
        older_than_days=None, dry_run=False, print_report=True, programs=None, automatic=False,
        key=None, now=False, lock_held=False, active_refs=None):
    """Execute the one plan and pack fully trimmed programs, or write only its dry run. No confirmation or cap.

    Claude and Neon completion are observed once after forget (Claude: state shows archived without
    forget_pending; Neon: card shows forgotten without pending); an unfinished background job stays
    pending and the next run observes its tombstone again. Accepting a job is never recorded as a
    completed deletion (L-04). Explicit forget waits before connect; observations do not inherit that
    required wait.
    The same Library star store is passed to every per-action recheck, which
    reads fresh standing and skips if the star list broke after planning.
    automatic is set only by sweep; explicit commands may trim restored rows.
    lock_held passes the sweep's maintenance-lock ownership across the CLI/import
    module boundary; standalone calls acquire their own maintenance lock.
    Maintenance admission never excludes captures. Publication locks cover each
    action's entire planned removal closure, from the fresh recheck through
    originals and deletion; a closure enlarged since planning is not deleted.
    Captures try these locks without waiting and continue unrelated keys. The
    same R7 gate runs again after originals, so a source observed changing by a
    deferred capture is not deleted under the original's earlier witness.
    History's locks exclude archive publication, not native source writers.
    Ended/idle eligibility and fresh witnesses retain the existing live-source
    race boundary: no History lock can atomically stop a backend resuming after
    the final witness check.
    Just before each OpenCode DELETE, every OpenCode session it removes has its
    time.updated read again (_moved_since_verified); one that moved since the
    final witness check is kept, skipped, never deleted (Ledger CF-01). This
    only narrows the window, to the moment between that read and the DELETE:
    OpenCode's Session.remove takes the id alone and deletes unconditionally,
    so nothing History does can close it (CF-04). A re-read that fails leaves
    the DELETE to report for itself, as before.
    active_refs is the test seam for Room.active_session_references(); every
    plan, including each per-action recheck, re-reads it and the host's open
    escalation state, so a session referenced after planning is kept.
    """
    from oc_backend import HostConnection, host_socket
    requested_key = key
    settings = settings or oc_history_settings.load()
    sources, host = sources or history.Sources(), host or HostConnection(host_socket())
    if pins is None:
        # The executor reads Room.marks through this function on every plan and per-conversation
        # replan, so a Keep written after the trim started is observed rather than frozen.
        pins = SimpleNamespace(standing=_room_pins)
    run_lock = ExitStack()   # serialize trim executors; capture has separate admission and per-key publication
    if not dry_run and not lock_held:
        run_lock.enter_context(history.history_lock(settings, 'prune', wait_seconds=history.HISTORY_LOCK_WAIT_SECONDS))
    owned = con is None
    try:
        if owned:
            if not dry_run:
                history.seed_missing(settings)  # history prune and sessions --prune: never trim against an empty new archive
            con = history.open_archive(settings.archive_path, readonly=dry_run)
        exports = history.ExportIndex(settings)  # signatures rechecked by verified; never a cached ok
        relay_cache = {}  # only extraction is reused; every recheck rereads every relay state file
        report = plan(con=con, settings=settings, sources=sources, host=host,
                         workflowy_factory=workflowy_factory, pins=pins, older_than_days=older_than_days,
                         exports=exports, programs=programs, automatic=automatic, relay_cache=relay_cache,
                         recheck_key=key, ignore_age=now, active_refs=active_refs)
        path = _write_plan(report, settings)
        result = {'plan': report, 'plan_path': path, 'deleted': [], 'skipped': [], 'pending': [],
                  'waiting': [], 'failures': [], 'originals': [],
                  'pruned_at_policy': 'Record completion only after the adapter observes its native removal',
                  'exports': {'exported': [], 'failures': []}}
        if print_report:
            history.print_trim_plan(report, dry_run=dry_run)
            print('Every conversation and exclusion: ' + path)
        if dry_run:
            return result
        rows, blocked = _trim_rows(report), {}
        if requested_key and requested_key not in report['eligible']:
            held = rows.get(requested_key) or {}
            result['skipped'].append({'key': requested_key, 'reason': held.get('reason', 'source-gone'),
                                      'blocked_by': held.get('blocked_by') or requested_key})
        adapters = _trim_adapters(sources=sources, host=host, health=report['host'].get('runtime_health') or {})


        def skip(key, reason, failing=None):
            failing = failing or key
            result['skipped'].append({'key': key, 'reason': reason, 'blocked_by': failing})
            current, seen = key, set()
            while current and current not in seen:
                seen.add(current)
                blocked[current] = {'reason': reason, 'blocked_by': failing}
                current = rows.get(current, {}).get('parent_key')

        def observe(row, removed):
            if not adapters[row['backend']].observe(row):
                return False
            result['deleted'].extend(_mark_pruned(con, removed))
            return True

        # A previous run may have returned while forget was still working.
        # Only a completed tombstone, freshly observed by exact id, closes it.
        for row in rows.values():
            if not row.get('delete_with') and row.get('already_archived') and row.get('pruned_at') is None:
                try:
                    removed = _trim_descendants({key: dict(r) for key, r in rows.items() if r['backend'] == row['backend']}, row['key'])
                    with history.history_session_locks(settings, removed, 'prune', wait_seconds=history.HISTORY_LOCK_WAIT_SECONDS):
                        deadline = time.monotonic() + (90 if requested_key else 0)
                        completed = observe(row, removed)
                        while not completed and time.monotonic() < deadline:
                            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
                            completed = observe(row, removed)
                        if not completed:
                            result['pending'].append({'key': row['key'], 'reason': 'forget is still pending'})
                except Exception as error:
                    result['failures'].append({'key': row['key'], 'reason': str(error)})
        order, seen = [], set()
        for key in report['eligible']:
            for member in _trim_descendants(rows, key):
                if member in report['eligible'] and member not in seen:
                    seen.add(member)
                    order.append(member)
        for key in order:
            row = rows[key]
            if row.get('delete_with'):
                continue
            if key in blocked:
                skip(key, **{'reason': blocked[key]['reason'], 'failing': blocked[key]['blocked_by']})
                continue
            if not adapters[row['backend']].can_forget(report['host']):
                verb = adapters[row['backend']].forget_capability
                result['waiting'].extend({'key': member, 'reason': f"waiting for the host's `{verb}` verb"}
                    for member in _trim_descendants(rows, key) if member in report['eligible'])
                continue
            try:
                locked = set(_trim_descendants(rows, key))
                with history.history_session_locks(settings, locked, 'prune', wait_seconds=history.HISTORY_LOCK_WAIT_SECONDS):
                    fresh = plan(con=con, settings=settings, sources=sources, host=host, pins=pins,
                                      older_than_days=older_than_days, program_facts=report['program_facts'],
                                      recheck_key=key, exports=exports, automatic=automatic,
                                      keeps=report.get('keeps'), program_states=report.get('program_states'),
                                      relay_cache=relay_cache, ignore_age=now, active_refs=active_refs)
                    current = _trim_rows(fresh)
                    rows.update(current)
                    decision = current.get(key, {})
                    if not decision.get('eligible'):
                        skip(key, decision.get('reason', 'source-gone'), decision.get('blocked_by'))
                        continue
                    removed = decision['removes']
                    if unlocked := set(removed) - locked:
                        skip(key, 'removal closure changed since planning', sorted(unlocked)[0])
                        continue
                    try:
                        result['originals'].extend(_write_originals(con, settings, decision, removed, sources=sources,
                                                                   host=host, state_root=report['host'].get('state_root')))
                    except OriginalChanged as error:
                        skip(key, str(error))
                        continue
                    except Exception as error:
                        result['failures'].append({'key': key, 'reason': 'full original not written: ' + str(error)})
                        skip(key, 'full original not written: ' + str(error))
                        continue
                    # A capture can now observe live changes while an original
                    # is being made. Its publication is deferred, not that live
                    # observation: re-use R7 immediately before deleting.
                    changed = False
                    for member in removed:
                        ok, reason = history.verified(member, con=con, settings=settings, sources=sources, exports=exports)
                        if not ok:
                            skip(key, reason, member)
                            changed = True
                            break
                    if changed:
                        continue
                    adapter = adapters[row['backend']]
                    originals = {o['key']: o for o in result['originals']}
                    action = {**row, '_ref': 'trim:' + Path(path).stem,
                              '_con': con, '_rows': rows, '_removed': removed}
                    try:
                        answer = adapter.forget(action, originals.get(key))
                    except Exception as error:
                        from claude_headless.errors import UNKNOWN_METHOD, error_code
                        if error_code(error) != UNKNOWN_METHOD or getattr(error, 'lost', False):
                            raise
                        result['waiting'].append({'key': key, 'reason': 'waiting for the host forget capability'})
                        continue
                    refusal = next((r for r in answer.get('skipped', []) if r['id'] == row['id']), None)
                    if refusal:
                        skip(key, refusal['reason'], refusal.get('blocked_by'))
                    elif row['id'] in answer.get('accepted', []):
                        deadline = time.monotonic() + (90 if requested_key else 0)
                        completed = observe(row, removed)
                        while not completed and time.monotonic() < deadline:
                            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
                            completed = observe(row, removed)
                        if not completed:
                            result['pending'].append({'key': key, 'job': answer.get('job'),
                                                      'reason': 'forget accepted; completion not yet observed'})
                    else:
                        skip(key, 'forget did not accept this id')
            except history.HistoryBusy as error:
                skip(key, str(error))
            except Exception as error:
                result['failures'].append({'key': key, 'reason': str(error)})
                skip(key, str(error))
        if automatic:
            for adapter in adapters.values():
                if hasattr(adapter, 'unnamed'):
                    native = adapter.unnamed(con, settings)
                    result['native'] = native
                    result['failures'].extend(native.get('failures', []))
        if requested_key and print_report:
            if requested_key in result['deleted']:
                print(requested_key + ': removed')
            elif any(r['key'] == requested_key for r in result['pending']):
                print(requested_key + ': removing')
        # The existing publisher also heals an earlier run interrupted after
        # pruned_at committed. It owns the format and atomic replacement.
        if con is not None:
            result['exports'] = history.export_archive(con, settings)
            result['failures'].extend({'source': 'export', **failure} for failure in result['exports']['failures'])
            from conductor_bookkeeping import pack_finished
            deleted = set(result['deleted'])
            for group in report['programs']:
                core, members = group['core'], group['sessions']
                if members and all(row['key'] in deleted or row.get('pruned_at') is not None for row in members) and not con.execute(
                        'SELECT 1 FROM sessions WHERE program_core=? AND pruned_at IS NULL LIMIT 1', (core,)).fetchone():
                    try:
                        packed = pack_finished(program=f'[ap:{core}]', trimmed=True, library_directory=settings.library_dir)
                        result.setdefault('bookkeeping', {})[core] = packed
                        if not packed['ok']:
                            result['failures'].append({'source': 'bookkeeping', 'core': core, 'reason': packed['error']})
                    except Exception as error:
                        result['failures'].append({'source': 'bookkeeping', 'core': core, 'reason': str(error)})
        history.history_log('prune ' + history.compact({k: v for k, v in result.items() if k != 'plan'}), settings)
        if print_report:
            print(f"Trim result: {len(result['deleted'])} conversations deleted; {len(result['skipped'])} skipped; {len(result['pending'])} forgotten on the host, recorded on the next run; {len(result['waiting'])} waiting for forget; {len(result['failures'])} failures.")
            print(f"Full originals: {len(result['originals'])} files written and read back ({sum(o['bytes'] for o in result['originals']):,} bytes) in {report['originals']['dir']}.")
            for item in result['skipped']:
                print(f"  Kept {item['key']}: {item['reason']} (because of {item['blocked_by']}).")
        return result
    finally:
        if owned and con is not None:
            con.close()
        run_lock.close()


# @beacon[
#   id=history-trim@trim_one,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=The one-key door uses the same plan and executor; now removes only age holds, never Keep, stars, persist, liveness or verification. It reads the active star/Keep document through Room.marks before planning, so an unmigrated store fails closed. Native-only keys delegate to the native adapter after the host advertises the capability; the door observes for at most 90 seconds and prints the actual end.,
# ]
def trim_one(key, now=False, *, con=None, settings=None, sources=None, host=None,
             dry_run=False, print_report=True, **kwargs):
    """Trim one recorded key; no confirmation and no second deletion mechanism."""
    from oc_backend import HostConnection, host_socket
    key = history._restore_key(key)
    settings, sources = settings or oc_history_settings.load(), sources or history.Sources()
    host = host or HostConnection(host_socket())
    adapters = _trim_adapters(sources=sources, host=host, settings=settings)
    for adapter in adapters.values():
        if getattr(adapter, 'native_prefix', None) and key.startswith(adapter.native_prefix):
            owned = con is None
            try:
                if owned:
                    if not dry_run:
                        history.seed_missing(settings)
                    con = history.open_archive(settings.archive_path, readonly=dry_run)
                adapter.health = host.call('health', wait=False)
                with ExitStack() as locks:
                    if not dry_run:
                        locks.enter_context(history.history_lock(settings, 'prune', wait_seconds=history.HISTORY_LOCK_WAIT_SECONDS))
                    native = adapter._trim_native_one(key.removeprefix(adapter.native_prefix), con, settings,
                                                     now=now, dry_run=dry_run, wait=True)
                result = {'key': key, 'native': native, 'deleted': [key] if native['removed'] else [],
                          'skipped': [] if native['removed'] or native['pending'] or dry_run and native['eligible'] else
                                     [{'key': key, 'reason': native.get('reason') or native['state']}],
                          'failures': [], 'originals': native['originals']}
                if print_report:
                    print(key + ': ' + str(native['state']) + (': ' + str(native['reason']) if native.get('reason') else ''))
                return result
            finally:
                if owned and con is not None:
                    con.close()
    return run(con, settings, sources=sources, host=host, key=key, now=now,
               dry_run=dry_run, print_report=print_report, **kwargs)

