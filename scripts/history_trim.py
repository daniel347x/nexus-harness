"""Read-only trim planning over Room.trim_facts and exact restore of older originals.

plan enumerates candidates from History's key/backend/id/restored_at only, asks
Room.trim_facts for every candidate, and holds any absent, None, not recorded or
not known fact. Live deletion refuses trim_pending_design_rev until
post-Core-LOCK Design F2 locks and builds first-class per-engine garbage
collection. restore is concrete for Claude, OpenCode and existing pre-cutover
Antigravity execution originals, files-only and no-replace.

Tolerated: warm prompts are not owed work (Room.owes_work's exact answer).
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import tempfile

import oc_client
import oc_history as history
import oc_history_settings
import session_ids

__all__ = ['run', 'plan', 'trim_one', 'restore']

NEON_ORIGINAL_META = 'agy-meta.json'
ANTIGRAVITY_ROOT = Path.home() / '.gemini/antigravity-cli'
TRIM_PENDING_CODE = 'trim_pending_design_rev'
TRIM_PENDING_REASON = (
    'live conversation deletion is refused until post-Core-LOCK Design F2 locks '
    'and builds first-class per-engine garbage collection; nothing was written or deleted')
_NEON_METADATA = frozenset((
    'manifest.json', NEON_ORIGINAL_META, 'native-index.json',
    'agy-records.json', 'agy-events.json', 'agy-cut.json'))


def _program_handle(value):
    """Return the exact Room program handle form [ap:CORE] for a supplied handle or core."""
    if isinstance(value, str) and value.startswith('[ap:') and value.endswith(']') and len(value) > 6:
        return value
    if isinstance(value, str) and value:
        return '[ap:' + value + ']'
    raise ValueError('program must be a Room program handle')


def _room_error_text(answer):
    """Readable code and message from one refused Room answer."""
    if isinstance(answer, dict):
        error = answer.get('error')
        if isinstance(error, dict):
            code, message = error.get('code'), error.get('message')
            return f'{code}: {message}' if code else str(message)
        if error is not None:
            return str(error)
        if answer.get('code'):
            return f"{answer.get('code')}: {answer.get('message')}"
    return 'Room did not answer ok'


def _program_mark_kinds(room, handle, failures):
    """Active program mark kinds through Room.marks only, paged to completion; None when unknown."""
    subject = 'program:' + handle
    kinds = set()
    for kind in ('star', 'keep'):
        cursor = None
        while True:
            try:
                page = room.marks(kind=kind, subject=subject, limit=100, cursor=cursor)
            except Exception as error:
                failures.append({'source': 'room-marks', 'subject': subject, 'kind': kind,
                                 'reason': f'{type(error).__name__}: {error}'})
                return None
            if not isinstance(page, dict) or page.get('ok') is not True:
                failures.append({'source': 'room-marks', 'subject': subject, 'kind': kind,
                                 'reason': _room_error_text(page)})
                return None
            items = page.get('items')
            if not isinstance(items, list):
                failures.append({'source': 'room-marks', 'subject': subject, 'kind': kind,
                                 'reason': 'Room.marks answer has no items list'})
                return None
            if items:
                kinds.add(kind)
            if not page['more']:
                break
            next_cursor = page['cursor']
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
                failures.append({'source': 'room-marks', 'subject': subject, 'kind': kind,
                                 'reason': 'Room.marks more without an advancing cursor'})
                return None
            cursor = next_cursor
    return kinds


def _mark_phrase(kinds):
    if {'star', 'keep'} <= set(kinds):
        return 'starred and kept'
    if 'star' in kinds:
        return 'starred'
    if 'keep' in kinds:
        return 'kept'
    return 'marked'


def _apply_facts(row, facts):
    """Copy only the Room facts the plan reports, keeping JSON-friendly values."""
    scope = facts.get('program_scope')
    if isinstance(scope, (tuple, list)) and len(scope) == 2:
        row['program_scope'] = [scope[0], scope[1]]
    elif scope is None:
        row['program_scope'] = None
    else:
        row['program_scope'] = scope
    row['program_lifecycle'] = facts.get('program_lifecycle')
    transcript = facts.get('transcript_path')
    row['transcript_path'] = transcript if isinstance(transcript, str) else None


def _eligibility_hold(row, facts, *, con, settings, sources, exports, verify, automatic, room, failures):
    """The eight packet clauses; any absent, None, not recorded or not known fact holds.

    Clause 5 open programs use the exact Room answers stop_kind == 'done' and
    owes_work is False. Tolerated: warm prompts are not owed work.
    """
    holds_seat = facts.get('holds_seat')
    if holds_seat is not False:
        if holds_seat is True:
            return 'holds_seat', 'session holds a seat', 'session:' + str(row['id'])
        return 'holds_seat', 'holds_seat is not known', None
    if facts.get('close_requested_at') in (None, 'not recorded', 'not known', 'not_recorded', 'not_known'):
        return 'not_closed', 'close_requested_at is not recorded', None
    process = facts.get('process')
    if process != 'gone':
        if process == 'alive':
            return 'process_not_gone', 'process is alive', None
        return 'process_not_gone', f'process is {process!r}, not known to be gone', None
    ring = facts.get('has_waiting_ring')
    if ring is not False:
        if ring is True:
            return 'waiting_ring', 'session has a waiting ring', None
        return 'waiting_ring', 'waiting ring state is not known', None
    scope = facts.get('program_scope')
    if isinstance(scope, (tuple, list)) and len(scope) == 2:
        kind, handle = scope[0], scope[1]
    else:
        kind, handle = None, None
    program_handle = None
    if kind == 'program':
        if not isinstance(handle, str) or not handle:
            return 'program', 'program handle is not recorded', None
        program_handle = handle
        lifecycle = facts.get('program_lifecycle')
        if lifecycle == 'sealed':
            pass
        elif lifecycle == 'open':
            stop_kind = facts.get('stop_kind')
            if stop_kind != 'done':
                return 'program', f'program is open and stop_kind is {stop_kind!r}, not done', 'program:' + handle
            owed = facts.get('owes_work')
            if owed is not False:
                if owed is True:
                    return 'program', 'program is open and session owes work', 'program:' + handle
                return 'program', 'owes_work is not known', 'program:' + handle
        else:
            return 'program', f'program lifecycle is {lifecycle!r}, not sealed or open', 'program:' + handle
    elif kind == 'freestanding':
        return ('freestanding_pending',
                'explicit freestanding birth has no locked first-class representation yet '
                '(pending post-Core-LOCK Design F2 I-2/I-4)', 'design-f2')
    elif kind == 'not_recorded':
        return 'program', 'program is not recorded', None
    else:
        return 'program', 'program scope is not known', None
    marks = facts.get('marks')
    if not isinstance(marks, list) or any(not isinstance(item, dict) for item in marks):
        failures.append({'source': 'room', 'key': row['key'], 'id': row['id'],
                         'reason': 'Room.trim_facts marks is not a list of active marks'})
        return 'marked', 'session mark state is not known', None
    if marks:
        kinds = {item.get('kind') for item in marks if isinstance(item.get('kind'), str)}
        return 'marked', 'session is ' + _mark_phrase(kinds), 'session:' + str(row['id'])
    if program_handle is not None:
        program_kinds = _program_mark_kinds(room, program_handle, failures)
        if program_kinds is None:
            return 'marked', 'program mark state is not known', 'program:' + program_handle
        if program_kinds:
            return ('marked', 'program is ' + _mark_phrase(program_kinds),
                    'program:' + program_handle)
    try:
        ok, verify_reason = verify(row['key'], con=con, settings=settings, sources=sources, exports=exports)
    except Exception as error:
        reason = f'{type(error).__name__}: {error}'
        failures.append({'source': 'history-verified', 'key': row['key'], 'reason': reason})
        return 'history_unverified', 'History verification failed: ' + reason, row['key']
    row['verification'] = verify_reason
    if ok is not True or verify_reason != 'ok':
        return 'history_unverified', 'History verification failed: ' + str(verify_reason), row['key']
    if row.get('backend') == 'claude':
        transcript = facts.get('transcript_path')
        if not isinstance(transcript, str) or not transcript:
            return ('history_unverified',
                    'recorded transcript_path is not known; subagent transcripts cannot be verified', row['key'])
        subagents = Path(transcript).with_suffix('') / 'subagents'
        try:
            if subagents.exists() and not subagents.is_dir():
                return 'history_unverified', 'recorded subagents path is not a directory: ' + str(subagents), row['key']
            children = sorted(subagents.glob('agent-*.jsonl')) if subagents.is_dir() else []
        except OSError as error:
            return 'history_unverified', 'subagent transcripts are unreadable: ' + str(error), row['key']
        for child in children:
            child_key = row['key'] + '/' + child.stem
            try:
                child_ok, child_reason = verify(child_key, con=con, settings=settings, sources=sources,
                                                exports=exports)
            except Exception as error:
                reason = f'{type(error).__name__}: {error}'
                failures.append({'source': 'history-verified', 'key': child_key, 'reason': reason})
                return 'history_unverified', f'subagent {child_key} verification failed: ' + reason, child_key
            if child_ok is not True or child_reason != 'ok':
                return ('history_unverified',
                        f'subagent {child_key} failed verification: {child_reason}', child_key)
            if automatic:
                restored = con.execute('SELECT restored_at FROM sessions WHERE key=?', (child_key,)).fetchone()
                if restored is not None and restored['restored_at'] is not None:
                    return ('restored_by_hand', 'a subagent was restored by hand; automatic trimming keeps it live',
                            child_key)
    if automatic and row.get('restored_at') is not None:
        return 'restored_by_hand', 'restored by hand; automatic trimming keeps it live', row['key']
    return None


def _claude_unarchived(sources, archive_keys):
    """Report unarchived byte keys through their one native discovery owner."""
    return sorted(set(sources.transcripts()) - archive_keys)


def _opencode_unarchived(opencode_sessions, archive_keys):
    """Report OpenCode HTTP sessions with no History row; malformed answers are not clean."""
    lister = oc_client.oc_sessions if opencode_sessions is None else opencode_sessions
    infos = lister()
    if not isinstance(infos, list):
        raise ValueError('OpenCode session listing is not a list')
    found = set()
    for info in infos:
        if not isinstance(info, dict) or not isinstance(info.get('id'), str) or not info['id']:
            raise ValueError('OpenCode session listing has a malformed entry')
        key = 'opencode:' + info['id']
        if key not in archive_keys:
            found.add(info['id'])
    return sorted(found)


# @beacon[
#   id=history-trim@plan,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=Read-only trim gate using Room facts and exact program mark pages: managed candidates use only History key/backend/id/restored_at for enumeration, native Claude children verify through the recorded parent transcript, all eight clauses hold on unknown facts, and unreadable Room coverage holds the complete plan without writing or deleting anything.,
# ]
def plan(*, con=None, settings=None, sources=None, exports=None, programs=None, key=None,
         automatic=False, room=None, verified=None, opencode_sessions=None):
    """Build the read-only trim plan without writing anything.

    con is a read-only History connection or None (opened read-only here). room,
    verified and opencode_sessions are injectable collaborators. Any Room failure
    holds affected rows and populates failures; an unavailable Room holds every row.
    """
    settings = settings or oc_history_settings.load()
    sources = sources or history.Sources()
    exports = exports or history.ExportIndex(settings)
    verify = history.verified if verified is None else verified
    failures = []
    owned_con = con is None
    if owned_con:
        con = history.open_archive(settings.archive_path, readonly=True)
    try:
        archive = [dict(row) for row in con.execute(
            'SELECT key,backend,id,restored_at FROM sessions ORDER BY key')] if con is not None else []
        archive_keys = {row['key'] for row in archive}
        wanted_key, key_error = None, None
        if key is not None:
            try:
                wanted_key = history._restore_key(key, con=con)
            except Exception as error:
                key_error = str(error)
                failures.append({'source': 'key', 'key': key, 'reason': key_error})
        wanted_programs = None if programs is None else {_program_handle(item) for item in programs}
        # Native internal Claude children have no managed sessions row. Their
        # identities are archive syntax, and clause 7 verifies them under the
        # parent's recorded transcript path rather than inventing a Room row.
        candidates = [row for row in archive if not (
            row['backend'] == 'claude' and session_ids.parse_session_id(row['id']).agent_id is not None)]
        if key_error is not None:
            candidates = []
        elif wanted_key is not None:
            candidates = [row for row in archive if row['key'] == wanted_key]
            if not candidates:
                candidates = [{'key': wanted_key, 'backend': None, 'id': None, 'restored_at': None}]
        owned_room = room is None
        room_obj = room
        room_failure = None
        if owned_room:
            try:
                from engine.room import Room
                room_obj = Room.open()
            except Exception as error:
                room_failure = f'{type(error).__name__}: {error}'
        if room_failure is not None:
            failures.append({'source': 'room', 'reason': room_failure})
        try:
            sessions = []
            for raw in candidates:
                row = {'key': raw['key'], 'backend': raw.get('backend'), 'id': raw.get('id'),
                       'restored_at': raw.get('restored_at'), 'eligible': False, 'rule': None,
                       'reason': None, 'blocked_by': None, 'verification': None,
                       'program_scope': None, 'program_lifecycle': None, 'transcript_path': None}
                if raw.get('id') is None:
                    row.update(rule='not_archived', reason='History has no row for ' + str(raw['key']))
                    sessions.append(row)
                    continue
                if room_failure is not None:
                    row.update(rule='room_unavailable', reason='Room is unavailable: ' + room_failure)
                    sessions.append(row)
                    continue
                try:
                    answer = room_obj.trim_facts(raw['id'])
                except Exception as error:
                    reason = f'{type(error).__name__}: {error}'
                    failures.append({'source': 'room', 'key': raw['key'], 'id': raw['id'], 'reason': reason})
                    row.update(rule='room_error', reason='Room.trim_facts failed: ' + reason)
                    sessions.append(row)
                    continue
                if not isinstance(answer, dict) or answer.get('ok') is not True:
                    code, message = None, None
                    if isinstance(answer, dict):
                        error = answer.get('error')
                        if isinstance(error, dict):
                            code, message = error.get('code'), error.get('message')
                        if code is None:
                            code = answer.get('code')
                        if message is None:
                            message = answer.get('message')
                    if code == 'not_found':
                        row.update(rule='room_not_found',
                                   reason='Room.trim_facts answered not_found: ' + str(message or raw['id']))
                    else:
                        reason = f'{code}: {message}' if code else 'Room.trim_facts did not answer ok'
                        failures.append({'source': 'room', 'key': raw['key'], 'id': raw['id'],
                                         'code': code, 'reason': reason})
                        row.update(rule='room_error', reason='Room.trim_facts failed: ' + reason)
                    sessions.append(row)
                    continue
                facts = answer.get('data')
                if not isinstance(facts, dict):
                    failures.append({'source': 'room', 'key': raw['key'], 'id': raw['id'],
                                     'reason': 'Room.trim_facts data is not a mapping'})
                    row.update(rule='room_error', reason='Room.trim_facts data is not a mapping')
                    sessions.append(row)
                    continue
                _apply_facts(row, facts)
                if wanted_programs is not None:
                    scope = facts.get('program_scope')
                    if not (isinstance(scope, (tuple, list)) and len(scope) == 2
                            and scope[0] == 'program' and scope[1] in wanted_programs):
                        continue
                held = _eligibility_hold(row, facts, con=con, settings=settings, sources=sources,
                                         exports=exports, verify=verify, automatic=automatic,
                                         room=room_obj, failures=failures)
                if held is None:
                    row.update(eligible=True, rule=None, reason='ok', blocked_by=None)
                else:
                    row.update(eligible=False, rule=held[0], reason=held[1],
                               blocked_by=held[2] if len(held) > 2 else None)
                sessions.append(row)
        finally:
            if owned_room and room_obj is not None:
                room_obj.store.close()
        room_failures = [failure for failure in failures if failure['source'] in ('room', 'room-marks')]
        if room_failures:
            for row in sessions:
                if row['eligible']:
                    row.update(eligible=False, rule='room_unavailable',
                               reason='Room coverage is unavailable: ' + room_failures[0]['reason'])
        program_groups = {}
        freestanding, not_recorded = [], []
        for row in sessions:
            scope = row.get('program_scope')
            if (isinstance(scope, list) and len(scope) == 2 and scope[0] == 'program'
                    and isinstance(scope[1], str)):
                group = program_groups.setdefault(scope[1], {'handle': scope[1], 'lifecycle': None, 'sessions': []})
                if row.get('program_lifecycle') is not None:
                    group['lifecycle'] = row['program_lifecycle']
                group['sessions'].append(row)
            elif isinstance(scope, list) and len(scope) == 2 and scope[0] == 'freestanding':
                freestanding.append(row)
            else:
                not_recorded.append(row)
        groups = [program_groups[handle] for handle in sorted(program_groups)]
        eligible = [row['key'] for row in sessions if row['eligible']]
        unarchived = {'claude': None, 'opencode': None}
        if key is None and programs is None:
            try:
                unarchived['claude'] = _claude_unarchived(sources, archive_keys)
            except Exception as error:
                failures.append({'source': 'claude-files', 'reason': f'{type(error).__name__}: {error}'})
            try:
                unarchived['opencode'] = _opencode_unarchived(opencode_sessions, archive_keys)
            except Exception as error:
                failures.append({'source': 'opencode-http', 'reason': f'{type(error).__name__}: {error}'})
        summary = {
            'candidates': len(sessions), 'sessions': len(eligible),
            'programs': sum(1 for group in groups if group['sessions']),
            'freestanding': len(freestanding), 'not_recorded': len(not_recorded),
            'backends': dict(Counter(row['backend'] for row in sessions if row['eligible'] and row['backend'])),
            'excluded_by_rule': dict(Counter(row['rule'] for row in sessions if not row['eligible'])),
        }
        return {'created_at': history.now_ms(), 'trim_enabled': settings.trim_enabled,
                'automatic': bool(automatic), 'sessions': sessions, 'eligible': eligible,
                'programs': groups, 'freestanding': freestanding, 'not_recorded': not_recorded,
                'summary': summary, 'failures': failures, 'unarchived': unarchived}
    finally:
        if owned_con and con is not None:
            con.close()


def _print_report(report, *, dry_run=True):
    """Print the useful plan summary without the retired idle or age configuration."""
    summary = report['summary']
    print(('DRY RUN - nothing deleted. ' if dry_run else '')
          + f"{summary['sessions']} of {summary['candidates']} conversations would leave the live stores.")
    print('Live deletion refuses ' + TRIM_PENDING_CODE + ' until post-Core-LOCK Design F2 locks '
          'first-class per-engine garbage collection.')
    for group in report['programs']:
        print(f"Program {group['handle']} (lifecycle {group['lifecycle']}): {len(group['sessions'])} conversation(s)")
        for row in group['sessions']:
            print('  ' + row['key'] + ': ' + ('eligible' if row['eligible'] else row['reason']))
    for label in ('freestanding', 'not_recorded'):
        rows = report.get(label) or []
        if rows:
            print(label.capitalize() + ' conversations: ' + str(len(rows)))
            for row in rows:
                print('  ' + row['key'] + ': ' + ('eligible' if row['eligible'] else row['reason']))
    unarchived = report.get('unarchived') or {}
    if unarchived.get('claude') is not None:
        print('Claude transcripts not in History: '
              + (', '.join(unarchived['claude']) if unarchived['claude'] else 'none'))
    if unarchived.get('opencode') is not None:
        print('OpenCode sessions not in History: '
              + (', '.join(unarchived['opencode']) if unarchived['opencode'] else 'none'))
    for failure in report.get('failures', ()):
        print('Source unavailable: ' + history.compact(failure))


def _pending_trim_result(**extra):
    result = {'plan': None, 'deleted': [], 'skipped': [], 'pending': [], 'waiting': [],
              'failures': [{'code': TRIM_PENDING_CODE, 'reason': TRIM_PENDING_REASON}],
              'originals': [], 'exports': {'exported': [], 'failures': []}}
    result.update(extra)
    return result


# @beacon[
#   id=history-trim@run,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=The trim door: dry_run=True runs plan read-only with no plan-file publication or rotation; live runs return trim_pending_design_rev in failures with zero deleted, originals or store writes before any effect,
# ]
def run(con=None, settings=None, *, sources=None, host=None, dry_run=False, print_report=True,
        programs=None, automatic=False, key=None, room=None, exports=None, verified=None,
        opencode_sessions=None):
    """Run the read-only plan on dry_run; refuse every live deletion before any write."""
    settings = settings or oc_history_settings.load()
    if not dry_run:
        result = _pending_trim_result()
        if print_report:
            print('history prune: ' + TRIM_PENDING_CODE + ': ' + TRIM_PENDING_REASON)
        return result
    owned = con is None
    if owned:
        con = history.open_archive(settings.archive_path, readonly=True)
    try:
        report = plan(con=con, settings=settings, sources=sources, exports=exports, programs=programs,
                      key=key, automatic=automatic, room=room, verified=verified,
                      opencode_sessions=opencode_sessions)
    finally:
        if owned and con is not None:
            con.close()
    if print_report:
        _print_report(report, dry_run=True)
    return {'plan': report, 'dry_run': True, 'deleted': [], 'skipped': [], 'pending': [], 'waiting': [],
            'failures': list(report['failures']), 'originals': [],
            'exports': {'exported': [], 'failures': []}}


# @beacon[
#   id=history-trim@trim_one,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=The one-key trim door: dry_run=True delegates to the read-only plan for that key; live calls return trim_pending_design_rev in failures before any original, file or store write,
# ]
def trim_one(key, *, con=None, settings=None, sources=None, host=None, dry_run=False,
             print_report=True, room=None, exports=None, verified=None, opencode_sessions=None):
    """Plan one recorded key on dry_run; refuse every live deletion before any write."""
    if not dry_run:
        result = _pending_trim_result(key=key)
        if print_report:
            print('history prune ' + str(key) + ': ' + TRIM_PENDING_CODE + ': ' + TRIM_PENDING_REASON)
        return result
    return run(con, settings, sources=sources, host=host, dry_run=True, print_report=print_report,
               key=key, room=room, exports=exports, verified=verified,
               opencode_sessions=opencode_sessions)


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


def _restore_file_matches(path, data, transcript):
    """Absent, equal (exact SHA-256 or transcript prefix growth) or conflict; never changes a target."""
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        return 'absent'
    except IsADirectoryError:
        return 'conflict'
    if hashlib.sha256(current).digest() == hashlib.sha256(data).digest() or transcript and current.startswith(data):
        return 'equal'
    return 'conflict'


def _restore_link_file(path, data, mtime_ns, transcript):
    """Publish a complete file by no-replace link; an existing differing target is a conflict."""
    _restore_private_dirs(path.parent)
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=path.parent)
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
#   id=opc-history@_mark_restored,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=For verified restored keys returned by the concrete restorers, durably record restored_at and clear pruned_at together while advancing archived_at beyond the export clock; Neon execution restore returns no keys and never reaches this; repeated completed restores write nothing and the next export heals interrupted publication.,
# ]
def _mark_restored(con, keys):
    """Record hand restoration only for verified live keys; retain it across explicit re-trims."""
    changed = []
    con.execute('BEGIN IMMEDIATE')
    try:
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


def _restore_item(row, path):
    return {'key': row['key'], 'backend': row['backend'], 'outcome': 'failed', 'original': str(path),
            'detail': '', 'differences': [], 'not_imported': []}


def _failed_item(key, backend, detail):
    return {'key': key, 'backend': backend, 'outcome': 'failed', 'original': None,
            'detail': detail, 'differences': [], 'not_imported': []}


def _log_restore(result, settings):
    for item in result['conversations']:
        history.history_log('restore ' + history.compact(item), settings)
    return result


def _commit_restored(con, settings, result, verified_keys, *, owns_children):
    """Mark verified restored keys and publish; heal an interrupted restore on retry."""
    if not verified_keys:
        return
    try:
        result['history_cleared'] = _mark_restored(con, verified_keys)
        completed = set(result['history_cleared'])
        result['exports'] = history.export_archive(con, settings)
        published = {image['period'] for image in result['exports']['exported']}
        if published:
            for verified_key in verified_keys:
                row = con.execute('SELECT created_at FROM sessions WHERE key=?', (verified_key,)).fetchone()
                if row is not None and history.period_for(row['created_at'], settings.export_grain) in published:
                    completed.add(verified_key)
        for item in result['conversations']:
            if item['outcome'] == 'already-restored' and (item['key'] in completed or (
                    owns_children and any(key.startswith(item['key'] + '/') for key in completed))):
                item['outcome'] = 'restored'
    except Exception as error:
        result['conversations'][-1].update(
            outcome='failed', detail='native data is back; History reconcile/publication: ' + str(error))


# @beacon[
#   id=history-trim@restore,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Restore one archived key by its archived backend column: read and validate every original first, take maintenance and full restored-key closure locks non-blocking before any filesystem or import effect, then run the concrete Claude, OpenCode or pre-cutover Antigravity restore and heal interrupted restoration through _mark_restored plus export publication; antigravity-native keys refuse antigravity_native_restore_removed with zero host verbs,
# ]
def restore(key, *, con=None, settings=None, sources=None, host=None, room=None,
            import_session=None, antigravity_root=None):
    """Read and validate all originals, lock non-blocking, then restore concrete older originals."""
    settings = settings or oc_history_settings.load()
    sources = sources or history.Sources()
    result = {'key': key, 'conversations': [], 'history_cleared': [],
              'exports': {'exported': [], 'failures': []}}
    if isinstance(key, str) and key.startswith('antigravity-native:'):
        result['conversations'].append({
            'key': key, 'backend': 'antigravity-native', 'outcome': 'refused', 'original': None,
            'code': 'antigravity_native_restore_removed',
            'detail': ('antigravity_native_restore_removed: host-assisted antigravity-native restore '
                       'was removed with the host native tombstone; old antigravity-native archives '
                       'remain readable offline through oc_history.read_original'),
            'differences': [], 'not_imported': []})
        return _log_restore(result, settings)
    owned = con is None
    if owned:
        history.seed_missing(settings)
        con = history.open_archive(settings.archive_path)
    try:
        try:
            key = result['key'] = history._restore_key(key, con=con)
        except Exception as error:
            result['conversations'].append(_failed_item(key, None, str(error)))
            return _log_restore(result, settings)
        row = con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()
        if row is None:
            result['conversations'].append(_failed_item(key, None, 'History has no row for ' + key))
            return _log_restore(result, settings)
        row = dict(row)
        backend = row['backend']
        if backend == 'claude':
            return _restore_claude_flow(con, settings, sources, host, result, row)
        if backend == 'opencode':
            return _restore_opencode_flow(con, settings, sources, result, row, import_session)
        if backend == 'antigravity':
            return _restore_antigravity_flow(con, settings, sources, host, result, row, room, antigravity_root)
        result['conversations'].append(_failed_item(key, backend, 'unsupported archived backend: ' + str(backend)))
        return _log_restore(result, settings)
    finally:
        if owned and con is not None:
            con.close()


def _restore_claude_flow(con, settings, sources, host, result, row):
    key = row['key']
    path = history.original_path(settings, row)
    item = _restore_item(row, path)
    result['conversations'].append(item)
    try:
        original = history.read_original(path)
    except Exception as error:
        item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
        if isinstance(error, history.OriginalUnusable):
            item['original_verdict'] = error.kind
        return _log_restore(result, settings)
    keys = list(original['manifest']['witnesses'])
    with history.history_lock(settings, 'restore', blocking=False):
        with history.history_session_locks(settings, keys, 'restore', blocking=False):
            try:
                verified_keys = _restore_claude_original(original, sources, host, item)
            except Exception as error:
                item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
                verified_keys = []
            _commit_restored(con, settings, result, verified_keys, owns_children=True)
    return _log_restore(result, settings)


def _restore_opencode_flow(con, settings, sources, result, row, import_session):
    key = row['key']
    try:
        ordered = _restore_rows(con, key, sources)
    except Exception as error:
        result['conversations'].append(_failed_item(key, row['backend'], str(error)))
        return _log_restore(result, settings)
    prepared = []
    for member in ordered:
        path = history.original_path(settings, member)
        try:
            original = history.read_original(path)
        except Exception as error:
            item = _restore_item(member, path)
            item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
            if isinstance(error, history.OriginalUnusable):
                item['original_verdict'] = error.kind
            result['conversations'].append(item)
            return _log_restore(result, settings)
        prepared.append((member, path, original))
    keys = [member['key'] for member, _, _ in prepared]
    with history.history_lock(settings, 'restore', blocking=False):
        with history.history_session_locks(settings, keys, 'restore', blocking=False):
            verified_keys = []
            for member, path, original in prepared:
                item = _restore_item(member, path)
                result['conversations'].append(item)
                try:
                    verified_keys.extend(_restore_opencode_original(original, sources, item,
                                                                    import_session=import_session))
                except Exception as error:
                    item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
                if item['outcome'] not in ('restored', 'already-restored'):
                    break
            _commit_restored(con, settings, result, verified_keys, owns_children=False)
    return _log_restore(result, settings)


def _restore_antigravity_flow(con, settings, sources, host, result, row, room, antigravity_root):
    key = row['key']
    path = history.original_path(settings, row)
    item = _restore_item(row, path)
    result['conversations'].append(item)
    if not path.exists():
        item.update(outcome='refused', code='antigravity_not_archived',
                    detail=('antigravity_not_archived: no original exists at ' + str(path)
                            + '; Antigravity is purge-only and post-cutover sessions are not '
                            'archived as raw bytes; read the reduced History with oc.sh history show '
                            'or oc.sh search'))
        return _log_restore(result, settings)
    try:
        original = history.read_original(path)
    except Exception as error:
        item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
        if isinstance(error, history.OriginalUnusable):
            item['original_verdict'] = error.kind
        return _log_restore(result, settings)
    with history.history_lock(settings, 'restore', blocking=False):
        with history.history_session_locks(settings, [key], 'restore', blocking=False):
            try:
                verified_keys = _restore_antigravity_original(
                    original, sources, host, item, room=room, antigravity_root=antigravity_root)
            except Exception as error:
                item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
                verified_keys = []
            _commit_restored(con, settings, result, verified_keys, owns_children=False)
    return _log_restore(result, settings)


# @beacon[
#   id=history-trim@_restore_claude_original,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Restore one Claude original files-only by no-replace links after prechecking every target: exact SHA-256 or transcript prefix growth is equal and any differing target is a conflict writing nothing; Host.health.state_root is read only when run members exist, with zero host state or reinstate calls, and the native resume hint comes from the historical record only,
# ]
def _restore_claude_original(original, sources, host, item):
    """Plan all Claude targets, precheck, link no-replace, re-verify; return witness keys."""
    manifest, record = original['manifest'], original['record']
    state_root = None
    if any(name.startswith('run/') for name in original['members']):
        if host is None:
            from oc_backend import HostConnection, host_socket
            host = HostConnection(host_socket())
        health = host.call('health', wait=True)
        if not isinstance(health, dict) or not isinstance(health.get('state_root'), str) or not health['state_root']:
            raise ValueError('Host.health did not provide a state_root for the run members')
        state_root = health['state_root']
    plans = []
    for name, data in original['members'].items():
        if name in ('manifest.json', 'host-record.json'):
            continue
        parts = name.split('/')
        if parts[0] == 'projects':
            target = Path(sources.projects).joinpath(*parts[1:])
        elif parts[0] == 'run':
            target = Path(state_root).joinpath(*parts[1:])
        else:
            raise ValueError('unexpected Claude original member: ' + name)
        witness = original['transcripts'].get(name)
        transcript = name.startswith('projects/') and name.endswith('.jsonl')
        mtime_ns = witness['mtime_ns'] if witness is not None else int(original['mtimes'][name] * 1_000_000_000)
        plans.append((target, data, mtime_ns, transcript))
    for target, data, _, transcript in plans:
        if _restore_file_matches(target, data, transcript) == 'conflict':
            item.update(outcome='conflict', detail='existing target differs; nothing written: ' + str(target))
            return []
    written = []
    for target, data, mtime_ns, transcript in plans:
        if _restore_file_matches(target, data, transcript) == 'equal':
            continue
        status = _restore_link_file(target, data, mtime_ns, transcript)
        if status == 'conflict':
            item.update(outcome='conflict', detail='a target appeared with differing bytes: ' + str(target),
                        files_written=written)
            return []
        if status == 'written':
            written.append(str(target))
    for target, data, _, transcript in plans:
        if _restore_file_matches(target, data, transcript) != 'equal':
            item.update(outcome='conflict', detail='target changed after writing: ' + str(target),
                        files_written=written)
            return []
    item['files_written'] = written
    item['cwd'] = record['cwd']
    item['native_uuid'] = record['native_uuid']
    hint = f"claude --resume {record['native_uuid']} from {record['cwd']}"
    if original['run_folder']:
        item.update(outcome='restored' if written else 'already-restored',
                    detail='files are back; native resume hint from the historical record: ' + hint)
    else:
        item.update(outcome='restored' if written else 'already-restored', run_folder=False,
                    detail=('restored without its run folder (gone before it was trimmed): the transcript is back '
                            'and native resume works as ' + hint + '; the launch prompt went with the run folder'))
    return list(manifest['witnesses'])


def _original_message_settled(message):
    """OpenCode 2.0.24 transfer.ts isSettled, for reporting omissions, not dropping stored bytes."""
    if message['type'] == 'assistant':
        return 'completed' in (message.get('time') or {})
    return message['type'] not in ('shell', 'compaction') or message.get('status') != 'running'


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
                differences.extend(_restore_json_differences(original[key], live[key], child))
        return sorted(differences, key=lambda d: d['path'])
    if isinstance(original, list) and isinstance(live, list):
        differences = []
        if len(original) != len(live):
            differences.append({'path': path + '.length', 'kind': 'changed',
                                'original': len(original), 'live': len(live)})
        for index, (before, after) in enumerate(zip(original, live)):
            differences.extend(_restore_json_differences(before, after, f'{path}[{index}]'))
        return differences
    if type(original) is not type(live) or original != live:
        return [{'path': path, 'kind': 'changed', 'original': original, 'live': live}]
    return []


# @beacon[
#   id=history-trim@_restore_rows,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Order one OpenCode restore closure: missing ancestors found by HTTP 404 first, then the selected row and its History descendants in deterministic key order; any non-404 OpenCode error or missing History ancestor raises,
# ]
def _restore_rows(con, key, sources):
    """Missing OpenCode ancestors first, then the selected row and its History descendants."""
    rows = {row['key']: dict(row) for row in con.execute('SELECT * FROM sessions')}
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
        for child in sorted(row['key'] for row in rows.values() if row.get('parent_key') == parent):
            visit(child)

    visit(key)
    return ordered


# @beacon[
#   id=history-trim@_restore_opencode_original,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Import one OpenCode original through the injected or real oc_import_session on HTTP 404, keep 409 as verify-the-winner, and never overwrite: compare $.info.id, $.info.parentID, the settled-prefix message id order and changed or missing fields of every settled original message, accepting appended suffix messages and live-only keys as already-restored,
# ]
def _restore_opencode_original(original, sources, item, *, import_session=None):
    """One import route, then the same field-by-field verification for imports and existing ids."""
    info, messages = original['info'], original['messages']
    imported = False
    try:
        live = sources.opencode_session(info['id'])
    except oc_client.OpenCodeError as error:
        if error.status != 404:
            raise
        importer = oc_client.oc_import_session if import_session is None else import_session
        status, answer = importer(info, messages, info['location']['directory'])
        if status >= 400 and status != 409:
            item['detail'] = f'OpenCode import HTTP {status}: ' + json.dumps(answer, ensure_ascii=True,
                                                                              separators=(',', ':'))
            item['import_error'] = {'status': status, 'body': answer}
            return []
        imported = status != 409
        live = sources.opencode_session(info['id'])
    live_messages = sources.opencode_messages(info['id'])
    expected = [message for message in messages if _original_message_settled(message)]
    item['not_imported'] = [message['id'] for message in messages if not _original_message_settled(message)]
    differences = _restore_json_differences(info, live, '$.info')
    item['differences'].extend(differences)
    conflicts = [{'path': '$.info.' + field, 'kind': 'changed',
                  'original': info.get(field), 'live': live.get(field)}
                 for field in ('id', 'parentID') if info.get(field) != live.get(field)]
    original_ids, live_ids = [message['id'] for message in expected], [message['id'] for message in live_messages]
    if live_ids[:len(original_ids)] != original_ids:
        conflicts.append({'path': '$.messages.ids', 'kind': 'changed', 'original': original_ids,
                          'live': live_ids[:len(original_ids)]})
    by_id = {message['id']: message for message in live_messages}
    for index, message in enumerate(expected):
        if message['id'] in by_id:
            delta = _restore_json_differences(message, by_id[message['id']], f'$.messages[{index}]')
            item['differences'].extend(delta)
            conflicts.extend(entry for entry in delta if entry['kind'] != 'live-only')
    if conflicts:
        item['outcome'] = 'conflict'
        item['detail'] = 'live conversation differs from the original; existing data was not changed'
        item['conflicts'] = conflicts
        return []
    item['outcome'] = 'restored' if imported else 'already-restored'
    return [item['key']]


# @beacon[
#   id=history-trim@_restore_antigravity_original,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Restore an existing pre-cutover Antigravity execution original files-only: Room.session must show close_requested_at not None or the restore holds with nothing written, Host.health.state_root is read only when run members exist, only native and run members are linked no-replace while metadata is skipped, the outcome reports readable not resumable, and it returns no keys so pruned_at stays set,
# ]
def _restore_antigravity_original(original, sources, host, item, *, room=None, antigravity_root=None):
    """Restore a Neon execution original's run and native files without replacing; host rows stay untouched."""
    manifest, record = original['manifest'], original['record']
    eid = manifest['id']
    owned_room = room is None
    if owned_room:
        from engine.room import Room
        room = Room.open()
    try:
        try:
            answer = room.session(eid)
        except Exception as error:
            item.update(outcome='held', code='room_unknown',
                        detail='Room.session is unavailable: ' + str(error) + '; nothing written')
            return []
        if not isinstance(answer, dict) or answer.get('ok') is not True or not isinstance(answer.get('data'), dict):
            detail = answer.get('error') if isinstance(answer, dict) else answer
            item.update(outcome='held', code='room_unknown',
                        detail='Room.session did not answer ok: ' + history.compact(detail) + '; nothing written')
            return []
        close_requested = answer['data'].get('close_requested_at')
    finally:
        if owned_room and room is not None:
            room.store.close()
    if close_requested is None:
        item.update(outcome='held', code='session_open',
                    detail='Room.session shows close_requested_at is None; nothing written')
        return []
    state_root = None
    if any(name.startswith('run/') for name in original['members']):
        if host is None:
            from oc_backend import HostConnection, host_socket
            host = HostConnection(host_socket())
        health = host.call('health', wait=True)
        if not isinstance(health, dict) or not isinstance(health.get('state_root'), str) or not health['state_root']:
            raise ValueError('Host.health did not provide a state_root for the run members')
        state_root = health['state_root']
    root = Path(antigravity_root) if antigravity_root is not None else ANTIGRAVITY_ROOT
    plans = []
    for name, data in original['members'].items():
        if name in _NEON_METADATA:
            continue
        parts = name.split('/')
        if name.startswith('run/'):
            target = Path(state_root).joinpath('antigravity', *parts[1:])
        elif name.startswith('native/'):
            target = root.joinpath(*parts[1:])
        else:
            continue
        mtime_ns = int(original['mtimes'][name] * 1_000_000_000)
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
    item.update(outcome='restored' if written else 'already-restored',
                resumability='readable, not resumable',
                detail=('readable, not resumable: native and run-folder files restored on disk; '
                        'host rows are not reinstated'))
    return []
