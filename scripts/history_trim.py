"""F2 first-class garbage collection, 3-step sweep, explicit purge, and restore.

Implements simplified Design F2 (§3.9.1-§3.9.6):
- Read-only trim planning over Room.trim_facts (`plan`)
- 3-step automatic sweep (`sweep_purges`): deleting recovery, prior-planned execution
  gated on plan_notice_key=='passed', and single ('purge','state') plan + Mail.send notice
- Per-engine purge: Claude (verified .tar.gz + manifest unlink + /proc in-use),
  OpenCode (HTTP API checks + verified .tar.gz + leaves-first oc_delete),
  Antigravity/Neon (purge-only, zero new .tar.gz, F_OFD_SETLK + scope_emptied +
  history_captures live re-hash/final capture gate + carried T2 re-capture)
- Explicit CLI acts (--key, --batch, --replan, --list, --foreign --list) and
  plain delete for foreign:claude:* and foreign:antigravity:* (§3.9.5)
- Post-C7 restore wiring (purged -> restored on archived Claude/OpenCode;
  antigravity_not_archived on post-C7 Neon; pre-cutover files-only Neon restore kept)

Tolerated: warm prompts are not owed work (Room.owes_work's exact answer).
"""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import tarfile
import tempfile
import uuid

import oc_client
import oc_history as history
import oc_history_settings
import session_ids

__all__ = [
    'run',
    'plan',
    'trim_one',
    'restore',
    'restore_purged',
    'sweep_purges',
    'assess_purge',
    'purge_one',
    'purge_batch',
    'replan_purge',
    'list_purges',
    'list_foreign',
]

NEON_ORIGINAL_META = 'agy-meta.json'
ANTIGRAVITY_ROOT = Path.home() / '.gemini/antigravity-cli'
_NEON_METADATA = frozenset((
    'manifest.json', NEON_ORIGINAL_META, 'native-index.json',
    'agy-records.json', 'agy-events.json', 'agy-cut.json'))

F_OFD_GETLK = getattr(fcntl, 'F_OFD_GETLK', 36)
F_OFD_SETLK = getattr(fcntl, 'F_OFD_SETLK', 37)
_SQLITE_LOCK_START = 0x40000000
_SQLITE_LOCK_LEN = 512
_FLOCK_FMT = 'hhqqi0q'


class OriginalChanged(Exception):
    """Live file or OpenCode source changed while preparing an archive."""


class PurgeHold(Exception):
    """Typed non-destructive hold reason during a purge or recovery attempt."""

    def __init__(self, reason):
        self.reason = str(reason)
        super().__init__(self.reason)


def _neon_capture_hold(error: history.NeonCaptureError) -> PurgeHold:
    detail = str(getattr(error, 'message', '') or '').strip()
    return PurgeHold(f'{error.code}:{detail}' if detail else error.code)


# ------------------------------------------------------------------ time, JSON, identity helpers


def _utc_iso(now=None):
    if now is None:
        return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    if isinstance(now, str):
        return now
    return datetime.fromtimestamp(float(now), tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'), sort_keys=True)


def _original_json(value):
    return json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode('ascii')


def _current_boot_id(boot_id_path=None):
    from engine.state import process as state_process
    path = state_process.BOOT_ID_PATH if boot_id_path is None else Path(boot_id_path)
    return state_process._read_boot_id(path)


def _plan_notice_key(planned_pairs):
    """Content-addressed notice key strictly from sorted (target, plan_count + 1) pairs (§3.9.4)."""
    payload = [[target, int(plan_count) + 1] for target, plan_count in sorted(planned_pairs)]
    digest = hashlib.sha256(_canonical_json(payload).encode('utf-8')).hexdigest()[:16]
    return 'purge-plan:' + digest


def _parse_foreign_target(target):
    """Parse 'foreign:<engine>:<native_id>' strictly; return (engine, native_id) or None."""
    if not isinstance(target, str) or not target.startswith('foreign:'):
        return None
    parts = target.split(':', 2)
    if len(parts) != 3 or not parts[2]:
        raise ValueError(f'malformed foreign target: {target!r}')
    engine, native_id = parts[1], parts[2]
    if engine not in ('claude', 'opencode', 'antigravity'):
        raise ValueError(f'unsupported foreign engine: {engine!r}')
    if engine in ('claude', 'antigravity'):
        try:
            if str(uuid.UUID(native_id)) != native_id:
                raise ValueError('not canonical UUID')
        except ValueError:
            raise ValueError(f'foreign {engine} id must be a canonical UUID: {native_id!r}') from None
    elif '/' in native_id or native_id in ('.', '..'):
        raise ValueError(f'invalid foreign opencode id: {native_id!r}')
    return engine, native_id


def _normalize_target(target):
    """Accept bare session id, foreign:* target, or canonical '<engine>:<id>' archive key."""
    if not isinstance(target, str) or not target.strip():
        raise ValueError('target must be a non-empty string')
    text = target.strip()
    if text.startswith('foreign:'):
        _parse_foreign_target(text)
        return text
    if ':' in text:
        prefix, rest = text.split(':', 1)
        if prefix in ('claude', 'opencode', 'antigravity') and rest:
            return rest
    return text


def _snap_tx(snap):
    class _SnapTx:
        def execute(self, sql, args=()):
            snap_rows = snap.read(sql, args)

            class _Cur:
                def fetchone(self):
                    return snap_rows[0] if snap_rows else None

                def fetchall(self):
                    return list(snap_rows)

            return _Cur()

    return _SnapTx()


def _attested_session_caller(store, caller=None, env=None):
    from engine.state import sessions as state_sessions
    with store.read_snapshot() as snap:
        row = state_sessions.check_caller(_snap_tx(snap), caller, env)
        return row['id']


def is_attested_sweep_unit(env=None):
    """Return True strictly when kernel cgroup-v2 attests job:oc-history-sweep (blocking=True)."""
    from engine.identity import IdentityRefused, attested_unit, load_non_session_actors
    try:
        kind, bare = attested_unit(environ=env)
        actors = load_non_session_actors()
    except IdentityRefused:
        return False
    row = actors.get(f'{bare}.service') or {}
    return kind == 'job' and bare == 'oc-history-sweep' and 'purge_sweep' in (row.get('acts') or ())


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


def _room_error_code(answer):
    if isinstance(answer, dict):
        error = answer.get('error')
        if isinstance(error, dict) and error.get('code'):
            return error['code']
        if answer.get('code'):
            return answer['code']
    return None


def _writable_store(candidate):
    """Return True strictly when candidate is a writable Store (never read_only=True)."""
    return (
        candidate is not None
        and hasattr(candidate, 'write')
        and not getattr(candidate, 'read_only', False)
    )


def _open_store_and_room(stack, *, room=None, store=None):
    """Resolve (engine_store, reading_room), closing anything opened here via ExitStack."""
    engine_store = store if _writable_store(store) else None
    if engine_store is None and room is not None:
        candidate = getattr(room, 'store', None)
        if _writable_store(candidate):
            engine_store = candidate
    reading = room
    if reading is None:
        from engine.room import Room
        if engine_store is not None:
            reading = Room.over(engine_store)
        else:
            from engine.store import Store
            store_path = getattr(store, 'path', None) if store is not None else None
            owned_store = Store.open(store_path) if store_path is not None else Store.open()
            stack.callback(owned_store.close)
            engine_store = owned_store
            reading = Room.over(owned_store)
    return engine_store, reading


def _ensure_store(stack, engine_store, *, room=None):
    if _writable_store(engine_store):
        return engine_store
    from engine.store import Store
    source_store = engine_store if engine_store is not None else getattr(room, 'store', None)
    store_path = getattr(source_store, 'path', None)
    owned = Store.open(store_path) if store_path is not None else Store.open()
    stack.callback(owned.close)
    return owned


# ------------------------------------------------------------------ Linux F_OFD_SETLK locks (Neon)


@contextmanager
def _neon_ofd_locks(db_paths, *, probe_only=False):
    """Hold SQLite OFD locks for apply, or read their current conflicts without acquiring on preview.

    Uses open-file-description locks ONLY (never process-scoped POSIX locks) on dedicated fds kept open
    from before the reduced-History gate until after all unlinks and the purged commit.
    """
    fds = []
    flock_req = struct.pack(_FLOCK_FMT, fcntl.F_WRLCK, os.SEEK_SET, _SQLITE_LOCK_START, _SQLITE_LOCK_LEN, 0)
    try:
        for raw_path in sorted(dict.fromkeys(str(p) for p in db_paths)):
            path = Path(raw_path)
            try:
                fd = os.open(path, (os.O_RDONLY if probe_only else os.O_RDWR) | os.O_NOFOLLOW)
            except FileNotFoundError:
                continue
            except OSError as error:
                if error.errno == errno.ELOOP:
                    raise PurgeHold(f'neon_db_symlink:{path.name}') from None
                raise PurgeHold(f'neon_db_unopenable:{path.name}:{error}') from None
            fds.append((fd, path))
            try:
                if probe_only:
                    probe = fcntl.fcntl(fd, F_OFD_GETLK, flock_req)
                    l_type, _, _, _, l_pid = struct.unpack(_FLOCK_FMT, probe)
                    if l_type != fcntl.F_UNLCK:
                        raise PurgeHold(f'sqlite_lock_held:{path.name}:pid={l_pid}')
                else:
                    fcntl.fcntl(fd, F_OFD_SETLK, flock_req)
            except (BlockingIOError, OSError) as error:
                if error.errno in (errno.EAGAIN, errno.EACCES):
                    holder = 'unknown'
                    try:
                        probe = fcntl.fcntl(fd, F_OFD_GETLK, flock_req)
                        l_type, _, _, _, l_pid = struct.unpack(_FLOCK_FMT, probe)
                        if l_type != fcntl.F_UNLCK:
                            holder = f'pid={l_pid}'
                    except OSError:
                        pass
                    raise PurgeHold(f'sqlite_lock_held:{path.name}:{holder}') from None
                raise PurgeHold(f'sqlite_lock_error:{path.name}:{error}') from None
        yield
    finally:
        for fd, _ in reversed(fds):
            try:
                os.close(fd)
            except OSError:
                pass


# ------------------------------------------------------------------ safe file & archive helpers


def _read_regular_file(path, *, expected_witness=None):
    """Read whole non-symlink file with before/after fstat stability check."""
    target = Path(path)
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise OriginalChanged(f'{target} is gone') from None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise OriginalChanged(f'{target} is a symlink') from None
        raise OriginalChanged(f'{target}: {error}') from None
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise OriginalChanged(f'{target} is not a regular file')
        chunks = []
        while True:
            block = os.read(fd, 65536)
            if not block:
                break
            chunks.append(block)
        data = b''.join(chunks)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    try:
        current = os.lstat(target)
    except OSError as error:
        raise OriginalChanged(f'{target}: {error}') from None
    if (
        (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        or (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino)
        or len(data) != before.st_size
    ):
        raise OriginalChanged(f'{target} changed while read')
    if expected_witness is not None and (
        (after.st_ino, after.st_size, after.st_mtime_ns)
        != (expected_witness.get('ino'), expected_witness.get('size'), expected_witness.get('mtime_ns'))
    ):
        raise OriginalChanged(f'{target} changed since verified')
    return data, hashlib.sha256(data).hexdigest(), after


def _publish_original(path, members, *, no_replace=False):
    """Publish a verified Claude/OpenCode .tar.gz original, fsync, and read back every member."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    expected = {name: hashlib.sha256(data).hexdigest() for name, data, _ in members}
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as raw:
            with tarfile.open(fileobj=raw, mode='w:gz', compresslevel=6) as tar:
                for name, data, mtime in members:
                    info = tarfile.TarInfo(name)
                    info.size, info.mtime, info.mode = len(data), int(mtime), 0o600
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
            raise ValueError(f'{path}: readback does not match written members')
        history.read_original(path)
        archive_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path, archive_sha256, path.stat().st_size


def _staging_archive_path(settings, key, created_at):
    """Free archive path whose basename always matches read_original's '<key>.tar.gz' contract."""
    canonical = history.original_path(settings, {'key': key, 'created_at': created_at})
    if not canonical.exists():
        return canonical
    nonce = uuid.uuid4().hex[:12]
    return canonical.parent / ('p-' + nonce) / canonical.name


def _remove_unreferenced_archive(path):
    if path is None:
        return
    target = Path(path)
    try:
        target.unlink(missing_ok=True)
    except OSError:
        return
    if target.parent.name.startswith('p-'):
        try:
            target.parent.rmdir()
        except OSError:
            pass


def _verify_archive_file(archive_path, expected_sha256):
    path = Path(archive_path)
    if not path.is_file():
        raise PurgeHold(f'archive_missing:{path}')
    actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if expected_sha256 and actual_sha != expected_sha256:
        raise PurgeHold(f'archive_sha256_mismatch:{path}')
    try:
        parsed = history.read_original(path)
    except Exception as error:
        raise PurgeHold(f'archive_unreadable:{path}:{error}') from None
    return parsed, actual_sha


def _safe_unlink_path(path_str):
    """Unlink one recorded file or directory tree without ever following symlinks.

    Returns 'deleted' or 'already_absent'.
    """
    target = Path(path_str)
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return 'already_absent'
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        os.unlink(target)
        return 'deleted'
    # Walk bottom-up without following symlinks.
    for root, dirs, files in os.walk(target, topdown=False, followlinks=False):
        root_path = Path(root)
        for name in files:
            os.unlink(root_path / name)
        for name in dirs:
            child = root_path / name
            child_st = os.lstat(child)
            if stat.S_ISLNK(child_st.st_mode):
                os.unlink(child)
            else:
                os.rmdir(child)
    os.rmdir(target)
    return 'deleted'


def _rmdir_if_empty_bottom_up(dirs):
    """Remove recorded directories deepest-first; non-empty dirs raise PurgeHold."""
    unique = sorted({str(Path(d)) for d in dirs if d}, key=lambda p: len(Path(p).parts), reverse=True)
    for raw in unique:
        path = Path(raw)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise PurgeHold(f'dir_is_symlink:{path}')
        if not stat.S_ISDIR(st.st_mode):
            continue
        # Remove empty nested subdirs first (e.g. subagents/, tool-results/).
        for root, subdirs, files in os.walk(path, topdown=False, followlinks=False):
            if files:
                raise PurgeHold(f'dir_not_empty:{root}')
            for sub in subdirs:
                sub_p = Path(root) / sub
                sub_st = os.lstat(sub_p)
                if stat.S_ISLNK(sub_st.st_mode):
                    raise PurgeHold(f'dir_is_symlink:{sub_p}')
                os.rmdir(sub_p)
        os.rmdir(path)


# ------------------------------------------------------------------ read-only plan helpers (preserved)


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
            if not page['has_more']:
                break
            next_cursor = page['next_cursor']
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
                failures.append({'source': 'room-marks', 'subject': subject, 'kind': kind,
                                 'reason': 'Room.marks has_more without an advancing next_cursor'})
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
    """Read-only plan clauses (§3.9.2); any absent, None, not recorded or not known fact holds.

    Clause 4 open programs use the exact Room answers stop_kind == 'done' and
    owes_work is False, and freestanding sessions pass directly under locked F2.
    Tolerated: warm prompts are not owed work.
    """
    holds_seat = facts.get('holds_seat')
    if holds_seat is not False:
        if holds_seat is True:
            return 'holds_seat', 'session holds a seat', 'session:' + str(row['id'])
        return 'holds_seat', 'holds_seat is not known', None
    if facts.get('live_state') != 'stopped':
        return 'not_stopped', 'session is not stopped', None
    if automatic:
        age_hold = _retention_hold(facts, settings.retention_days)
        if age_hold:
            return age_hold, age_hold.replace('_', ' '), None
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
        pass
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
        subjects = {item.get('subject') for item in marks if isinstance(item.get('subject'), str)}
        if program_handle is not None and ('program:' + program_handle) in subjects:
            return 'marked', 'program is ' + _mark_phrase(kinds), 'program:' + program_handle
        return 'marked', 'session is ' + _mark_phrase(kinds), 'session:' + str(row['id'])
    if program_handle is not None and hasattr(room, 'marks'):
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
            children = sorted(path for path in subagents.iterdir()
                              if path.name.startswith('agent-') and path.suffix == '.jsonl')
        except FileNotFoundError:
            children = []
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
#   comment=Read-only trim plan over Room.trim_facts and exact program mark pages: freestanding sessions pass under locked F2, native Claude children verify through the recorded parent transcript, unknown facts hold, and unreadable Room coverage holds the complete plan without writing or deleting anything.,
# ]
def plan(*, con=None, settings=None, sources=None, exports=None, programs=None, key=None,
         automatic=False, room=None, verified=None, opencode_sessions=None):
    """Build the read-only trim plan without writing anything."""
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
        return {'created_at': history.now_ms(),
                'automatic': bool(automatic), 'sessions': sessions, 'eligible': eligible,
                'programs': groups, 'freestanding': freestanding, 'not_recorded': not_recorded,
                'summary': summary, 'failures': failures, 'unarchived': unarchived}
    finally:
        if owned_con and con is not None:
            con.close()


def _print_report(report, *, dry_run=True):
    summary = report['summary']
    print(('DRY RUN - nothing deleted. ' if dry_run else '')
          + f"{summary['sessions']} of {summary['candidates']} conversations would leave the live stores.")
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


# ------------------------------------------------------------------ F2 §3.9.2 store predicates


def _retention_hold(facts, retention_days, now=None):
    """The automatic purge's age rule; explicit purges do not call this."""
    if retention_days is None:
        return 'retention_days_not_set'
    activity = facts.get('last_activity_at')
    if activity is None:
        return 'last_activity_not_recorded'
    stamp = datetime.now(timezone.utc).timestamp() if now is None else float(now)
    if stamp - activity < retention_days * 86400:
        return 'retention_not_elapsed'
    return None


def _eval_facts_1_to_5(facts, *, allow_unrecorded_program=False, automatic=False,
                       retention_days=None, now=None):
    """Evaluate §3.9.2 facts 1-5 on one Room.trim_facts payload; return None or holding fact."""
    if facts.get('live_state') != 'stopped':
        return 'not_stopped'
    if automatic:
        hold = _retention_hold(facts, retention_days, now)
        if hold:
            return hold
    holds_seat = facts.get('holds_seat')
    if holds_seat is not False:
        return 'holds_seat' if holds_seat is True else 'holds_seat_not_known'
    if facts.get('has_active_messages') is not False:
        return 'active_messages' if facts.get('has_active_messages') is True else 'active_messages_not_known'
    if facts.get('has_waiting_ring') is not False:
        return 'waiting_ring' if facts.get('has_waiting_ring') is True else 'waiting_ring_not_known'

    scope = facts.get('program_scope')
    kind, handle = (scope[0], scope[1]) if isinstance(scope, (tuple, list)) and len(scope) == 2 else (None, None)
    if kind == 'freestanding':
        pass
    elif kind == 'program':
        if not isinstance(handle, str) or not handle:
            if not allow_unrecorded_program:
                return 'program_not_recorded'
        else:
            lifecycle = facts.get('program_lifecycle')
            if lifecycle == 'sealed':
                pass
            elif lifecycle == 'open':
                if facts.get('stop_kind') != 'done':
                    return 'program_open_not_done'
                if facts.get('owes_work') is not False:
                    return 'program_open_owes_work' if facts.get('owes_work') is True else 'owes_work_not_known'
            elif lifecycle in (None, 'not_recorded'):
                if not allow_unrecorded_program:
                    return 'program_lifecycle_not_recorded'
            else:
                return f'program_lifecycle_unknown:{lifecycle}'
    elif kind in (None, 'not_recorded'):
        if not allow_unrecorded_program:
            return 'program_not_recorded'
    else:
        return f'program_scope_unknown:{kind}'

    marks = facts.get('marks')
    if not isinstance(marks, list) or any(not isinstance(item, dict) for item in marks):
        return 'marks_not_known'
    if marks:
        kinds = sorted({str(item.get('kind') or 'mark') for item in marks})
        return 'marked:' + ','.join(kinds)
    return None


def _read_trim_facts(room, sid, *, tx=None):
    ans = room.trim_facts(sid, tx=tx) if tx is not None else room.trim_facts(sid)
    if not isinstance(ans, dict) or ans.get('ok') is not True or not isinstance(ans.get('data'), dict):
        code = _room_error_code(ans) or 'room_error'
        raise PurgeHold(f'trim_facts_unavailable:{sid}:{code}')
    return ans['data']


def _cohort_owner_ids(room, engine, target, engine_session_id, *, tx=None):
    """Strict §3.9.2 fact 7 sibling cohort: NEVER groups NULL engine_session_id rows."""
    if engine != 'antigravity' or not engine_session_id:
        return [target]
    ans = (
        room.sessions_by_engine_session_id(engine_session_id, tx=tx)
        if tx is not None
        else room.sessions_by_engine_session_id(engine_session_id)
    )
    if not isinstance(ans, dict) or ans.get('ok') is not True or not isinstance(ans.get('items'), list):
        raise PurgeHold(f'room_unreadable:sessions_by_engine_session_id:{engine_session_id}')
    ids = [row['id'] for row in ans['items'] if row.get('engine') == 'antigravity']
    if target not in ids:
        ids.append(target)
    return sorted(set(ids))


def _eval_planning_predicate(room, target, *, tx=None, retention_days=None, now=None):
    """Evaluate §3.9.2 planning predicate ONLY (facts 1-5, fact 7 store half, fact 8)."""
    try:
        facts = _read_trim_facts(room, target, tx=tx)
    except PurgeHold as hold:
        return hold.reason, None
    hold = _eval_facts_1_to_5(
        facts, allow_unrecorded_program=False, automatic=True, retention_days=retention_days, now=now,
    )
    if hold is not None:
        return hold, facts
    engine = facts['engine']
    esid = facts.get('engine_session_id')
    if engine == 'antigravity' and not esid:
        return 'engine_session_id_not_recorded', facts
    native_id = esid if engine == 'antigravity' else target
    try:
        owners = _cohort_owner_ids(room, engine, target, esid, tx=tx)
    except PurgeHold as err:
        return err.reason, facts
    for owner_id in owners:
        if owner_id == target:
            continue
        try:
            sib_facts = _read_trim_facts(room, owner_id, tx=tx)
        except PurgeHold as err:
            return f'sibling_unreadable:{owner_id}:{err.reason}', facts
        sib_hold = _eval_facts_1_to_5(
            sib_facts, allow_unrecorded_program=False, automatic=True, retention_days=retention_days, now=now,
        )
        if sib_hold is not None:
            return f'sibling_held:{owner_id}:{sib_hold}', facts
    pn_ans = (
        room.purges_by_native(engine, native_id, tx=tx)
        if tx is not None
        else room.purges_by_native(engine, native_id)
    )
    if not isinstance(pn_ans, dict) or pn_ans.get('ok') is not True:
        return 'room_unreadable:purges_by_native', facts
    for prow in pn_ans.get('items', ()):
        if prow['target'] != target and prow['state'] == 'deleting':
            return f"sibling_deleting:{prow['target']}", facts
    uses_ans = (
        room.purge_uses_active(engine, native_id, tx=tx)
        if tx is not None
        else room.purge_uses_active(engine, native_id)
    )
    if not isinstance(uses_ans, dict) or uses_ans.get('ok') is not True:
        return 'room_unreadable:purge_uses_active', facts
    active_uses = uses_ans.get('items', ())
    if active_uses:
        return f"active_purge_use:{active_uses[0]['use_id']}", facts
    return None, facts


def _cutover_boot_id(room, *, tx=None):
    ans = room.cutover(tx=tx) if tx is not None else room.cutover()
    if isinstance(ans, dict) and ans.get('ok') is True and isinstance(ans.get('data'), dict):
        return ans['data'].get('boot_id')
    if _room_error_code(ans) == 'not_found':
        return None
    raise PurgeHold('room_unreadable:cutover')


def _eval_row_quiescence_and_drain(facts, *, current_boot_id, cutover_boot_id, boot_id_path, cgroup_root):
    """Evaluate §3.9.3 store drain/process/run_scope + carried/boot-change rule for one row."""
    from claude_headless import census

    if not current_boot_id:
        return 'boot_id_unavailable'
    row_boot = facts.get('boot_id')
    if row_boot is None:
        # Carried pre-C7 row: requires kernel boot change after cutover.boot_id (§3.9.3:30).
        if not cutover_boot_id or current_boot_id == cutover_boot_id:
            return 'carried_requires_reboot'
        return None
    if current_boot_id != row_boot:
        # Later kernel boot proves every process and scope from row_boot ended (§3.9.3:30).
        return None
    if facts.get('process') != 'gone':
        return 'process_not_gone'
    gen = facts.get('generation')
    drained = facts.get('drained_generation')
    if gen is None or drained is None or drained != gen:
        return 'drain_not_observed'
    if facts.get('engine') == 'antigravity':
        run_scope = facts.get('run_scope')
        if not run_scope:
            return 'run_scope_not_recorded'
        kwargs = {'recorded_boot_id': row_boot}
        if boot_id_path is not None:
            kwargs['boot_id_path'] = Path(boot_id_path)
        if cgroup_root is not None:
            kwargs['cgroup_root'] = Path(cgroup_root)
        scope_state = census.scope_emptied(run_scope, **kwargs)
        if scope_state != 'emptied':
            return f'run_scope_{scope_state}'
    return None


def _reconcile_boot_uses(store, *, current_boot_id, now_iso):
    if not current_boot_id or store is None:
        return 0
    from engine.purge.fillers import reconcile_purge_uses_for_boot
    with store.write('purge') as tx:
        return reconcile_purge_uses_for_boot(tx, current_boot_id=current_boot_id, now=now_iso)


# ------------------------------------------------------------------ Claude live checks, archive & delete


def _parse_proc_stat(text):
    end = text.rfind(')')
    if end < 0 or text[end + 1:end + 2] != ' ':
        return None
    fields = text[end + 2:].split()
    if len(fields) < 20:
        return None
    try:
        return fields[0], int(fields[19])
    except ValueError:
        return None


def _default_claude_sessions_dir():
    cfg = os.environ.get('CLAUDE_CONFIG_DIR')
    base = Path(cfg) if cfg else (Path.home() / '.claude')
    return base / 'sessions'


# @beacon[
#   id=history-trim@_claude_live_in_use,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Single pass over own-UID /proc checking ~/.claude/sessions/<pid>.json, cmdline, and tasks/run_dir fds (§3.9.3:6 amended by Desk D-744 rev 1): positive matches, unreadable /proc root, malformed readable stat, and unreadable/malformed session records hold fail-closed; unreadable per-PID /proc/<pid> entries increment proc_unreadable without holding while continuing the pass so every readable check and later PID still catches positive matches (zero daemon-name allowlist or start-time rule).,
# ]
def _claude_live_in_use(
    native_uuids,
    run_dirs,
    *,
    current_boot_id,
    proc_root=None,
    claude_sessions_dir=None,
    tmp_root=None,
):
    """Single pass over our user's /proc checking ~/.claude/sessions/<pid>.json, cmdline, and fds (§3.9.3:6, Desk D-744 rev 1); returns (hold_reason_or_none, proc_unreadable)."""
    proc_path = Path('/proc') if proc_root is None else Path(proc_root)
    sessions_dir = _default_claude_sessions_dir() if claude_sessions_dir is None else Path(claude_sessions_dir)
    tmp_base = Path('/tmp') if tmp_root is None else Path(tmp_root)
    my_uid = os.getuid()
    my_pid = os.getpid()
    id_tokens = {u for u in native_uuids if isinstance(u, str) and u}
    for u in list(id_tokens):
        if u.startswith('cc-'):
            id_tokens.add(u.removeprefix('cc-'))
        else:
            id_tokens.add('cc-' + u)
    norm_run_dirs = [os.path.normpath(str(d)) for d in run_dirs if d]
    tasks_prefix = os.path.normpath(str(tmp_base / f'claude-{my_uid}'))

    try:
        entries = list(proc_path.iterdir())
    except OSError as error:
        return f'claude_proc_unreadable:{error}', 0

    proc_unreadable = 0
    pid_entries = sorted(
        ((int(entry.name), entry) for entry in entries if entry.name.isdigit()),
        key=lambda pair: pair[0],
    )
    for pid, entry in pid_entries:
        if pid == my_pid:
            continue
        try:
            st = entry.stat()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            proc_unreadable += 1
            continue
        if proc_root is None and st.st_uid != my_uid:
            continue
        proc_start = None
        stat_text = None
        try:
            stat_text = (entry / 'stat').read_text(encoding='utf-8', errors='replace')
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            if not entry.exists():
                continue
            proc_unreadable += 1
        if stat_text is not None:
            parsed = _parse_proc_stat(stat_text)
            if parsed is None:
                return f'claude_proc_unreadable:{pid}/stat:malformed', proc_unreadable
            proc_state, proc_start = parsed
            if proc_state in ('Z', 'X'):
                continue

        # 1. Per-process Claude session record ~/.claude/sessions/<pid>.json
        rec_file = sessions_dir / f'{pid}.json'
        if rec_file.exists():
            try:
                rec = json.loads(rec_file.read_text(encoding='utf-8'))
            except FileNotFoundError:
                rec = None
            except (OSError, ValueError) as error:
                return f'claude_session_record_unreadable:{pid}:{error}', proc_unreadable
            if isinstance(rec, dict):
                rec_pid = rec.get('pid')
                rec_start = rec.get('procStart')
                rec_boot = rec.get('bootId', rec.get('boot_id'))
                rec_sid = rec.get('sessionId')
                start_match = False
                if proc_start is not None:
                    if isinstance(rec_start, int) and not isinstance(rec_start, bool):
                        start_match = rec_start == proc_start
                    elif isinstance(rec_start, str) and rec_start.strip().isdigit():
                        start_match = int(rec_start.strip()) == proc_start
                boot_match = (rec_boot is None) or (current_boot_id is not None and str(rec_boot) == current_boot_id)
                if rec_pid == pid and start_match and boot_match and rec_sid in id_tokens:
                    return f'claude_session_record_live:pid={pid}', proc_unreadable

        # 2. /proc/<pid>/cmdline naming session id (e.g. hand-run claude --resume <uuid>)
        raw_cmd = None
        try:
            raw_cmd = (entry / 'cmdline').read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            if not entry.exists():
                continue
            proc_unreadable += 1
        if raw_cmd:
            argv_parts = [part.decode('utf-8', errors='replace') for part in raw_cmd.split(b'\x00') if part]
            for token in id_tokens:
                if any(token in arg for arg in argv_parts):
                    return f'claude_cmdline_live:pid={pid}', proc_unreadable

        # 3. /proc/<pid>/fd/* under /tmp/claude-<uid>/.../<uuid>/tasks or run_dir
        fd_dir = entry / 'fd'
        fd_entries = None
        try:
            fd_entries = list(fd_dir.iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            if not entry.exists():
                continue
            proc_unreadable += 1
        if fd_entries is not None:
            for fd_item in fd_entries:
                try:
                    link_target = os.readlink(fd_item)
                except (FileNotFoundError, ProcessLookupError):
                    continue
                except OSError:
                    if not entry.exists():
                        break
                    proc_unreadable += 1
                    continue
                norm_link = os.path.normpath(link_target)
                if norm_link.startswith(tasks_prefix + os.sep) or norm_link == tasks_prefix:
                    parts = norm_link.split(os.sep)
                    if 'tasks' in parts:
                        idx = parts.index('tasks')
                        if idx > 0 and parts[idx - 1] in id_tokens:
                            return f'claude_tasks_fd_live:pid={pid}', proc_unreadable
                for rdir in norm_run_dirs:
                    if norm_link == rdir or norm_link.startswith(rdir + os.sep):
                        return f'claude_rundir_fd_live:pid={pid}', proc_unreadable
    return None, proc_unreadable


def _claude_carried_archive_path(con, key, sources):
    """Locate a carried Claude row's transcript path only from History's own recorded capture."""
    if con is None:
        return None
    row = con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()
    if row is None:
        return None
    row = dict(row)
    try:
        witness = json.loads(row['witness'] or '{}')
    except (ValueError, TypeError):
        return None
    if not isinstance(witness, dict) or witness.get('kind') != 'claude-transcript':
        return None
    if sources is not None:
        found = sources.transcripts().get(key)
        if found is not None and found.path.is_file():
            try:
                st = found.path.stat()
            except OSError:
                return None
            if (st.st_ino, st.st_size, st.st_mtime_ns) == (
                witness.get('ino'), witness.get('size'), witness.get('mtime_ns')
            ):
                return str(found.path)
    return None


# @beacon[
#   id=history-trim@_resolve_claude_rowed_paths,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Validate caller-supplied --path entries and resolve (transcript_path, run_dir) for a rowed Claude purge; falls back to _claude_carried_archive_path strictly when transcript_path is absent and facts.get('boot_id') is None (pre-C7 carried rows), raising PurgeHold('transcript_path_not_recorded') for post-C7 null-path rows.,
# ]
def _resolve_claude_rowed_paths(target, facts, explicit_paths, *, con, sources):
    """Validate every caller-supplied --path for a rowed Claude purge (F19 / WO-13).

    Returns (transcript_path, run_dir). Refuses loudly on any missing, symlink, conflicting,
    or unrecognized path; never silently ignores extra paths even when transcript_path is recorded.
    """
    native = target.removeprefix('cc-')
    recorded_tpath = facts.get('transcript_path')
    recorded_run_dir = facts.get('run_dir')
    tpath = recorded_tpath
    run_dir = recorded_run_dir

    explicit_dirs = []
    if explicit_paths:
        norm_recorded_tpath = os.path.abspath(str(recorded_tpath)) if recorded_tpath else None
        explicit_tpath = None
        for raw in explicit_paths:
            if not isinstance(raw, (str, Path)) or not str(raw).strip():
                raise PurgeHold(f'claude_explicit_path_invalid:{raw!r}')
            p = Path(raw)
            if not os.path.lexists(p):
                raise PurgeHold(f'claude_explicit_path_missing:{p}')
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                raise PurgeHold(f'claude_explicit_path_symlink:{p}')
            if stat.S_ISREG(st.st_mode):
                if p.name != native + '.jsonl':
                    raise PurgeHold(f'claude_explicit_path_unrecognized:{p}')
                norm_p = os.path.abspath(str(p))
                if norm_recorded_tpath is not None and norm_p != norm_recorded_tpath:
                    raise PurgeHold(f'claude_explicit_path_conflicts_recorded_transcript:{p}')
                if explicit_tpath is not None and norm_p != os.path.abspath(explicit_tpath):
                    raise PurgeHold(f'claude_explicit_path_conflict_transcript:{p}')
                explicit_tpath = str(p)
            elif stat.S_ISDIR(st.st_mode):
                explicit_dirs.append(p)
            else:
                raise PurgeHold(f'claude_explicit_path_not_regular_or_dir:{p}')
        if not tpath and explicit_tpath is not None:
            tpath = explicit_tpath

    if not tpath and facts.get('boot_id') is None:
        tpath = _claude_carried_archive_path(con, 'claude:' + target, sources)
    if not tpath:
        raise PurgeHold('transcript_path_not_recorded')

    norm_sib = os.path.abspath(str(Path(tpath).with_suffix('')))
    norm_recorded_run_dir = os.path.abspath(str(recorded_run_dir)) if recorded_run_dir else None
    explicit_run_dir = None
    for p in explicit_dirs:
        norm_p = os.path.abspath(str(p))
        if norm_p == norm_sib:
            continue
        if norm_recorded_run_dir is not None:
            if norm_p == norm_recorded_run_dir:
                continue
            raise PurgeHold(f'claude_explicit_path_conflicts_recorded_run_dir:{p}')
        if p.name != native:
            raise PurgeHold(f'claude_explicit_path_unrecognized:{p}')
        if explicit_run_dir is not None and norm_p != os.path.abspath(explicit_run_dir):
            raise PurgeHold(f'claude_explicit_path_conflict_run_dir:{p}')
        explicit_run_dir = str(p)
    if run_dir is None and explicit_run_dir is not None:
        run_dir = explicit_run_dir

    return tpath, run_dir


# @beacon[
#   id=history-trim@_collect_claude_files,
#   slice_labels=opc-trim,opc-history,
#   kind=ast,
#   comment=Collect Claude transcript, sibling files and run_dir members for F2 purge: keeps transcript/siblings regular-only, separates run_dir regular byte-bearing files from kernel-typed S_ISFIFO runtime_channels (never reading FIFOs or following symlinks), and refuses other non-regular objects.,
# ]
def _collect_claude_files(transcript_path, run_dir, *, native_uuid, sources=None):
    """Build exact Claude regular archive members, typed run_dir FIFO channels, and dirs (no symlinks)."""
    file_specs = []  # (tar_name, disk_path, is_transcript, witness_key)
    channel_specs = []  # (chan_name, disk_path, kind, dev, ino)
    dirs_to_remove = []
    if transcript_path is not None:
        tpath = Path(transcript_path)
        if os.path.lexists(tpath):
            if tpath.is_symlink() or not tpath.is_file():
                raise PurgeHold(f'claude_transcript_not_regular:{tpath}')
            slug = tpath.parent.name
            file_specs.append((f'projects/{slug}/{tpath.name}', tpath, True, f'claude:cc-{native_uuid}'))
        else:
            raise PurgeHold(f'claude_transcript_missing:{tpath}')
        sib_dir = tpath.with_suffix('')
        if os.path.lexists(sib_dir):
            if sib_dir.is_symlink() or not sib_dir.is_dir():
                raise PurgeHold(f'claude_sibling_not_dir:{sib_dir}')
            dirs_to_remove.append(str(sib_dir))
            for root, subdirs, files in os.walk(sib_dir, topdown=True, followlinks=False):
                subdirs.sort()
                files.sort()
                root_p = Path(root)
                for fname in files:
                    fpath = root_p / fname
                    if fpath.is_symlink() or not fpath.is_file():
                        raise PurgeHold(f'claude_member_not_regular:{fpath}')
                    rel = fpath.relative_to(sib_dir).as_posix()
                    is_sub = fpath.parent == (sib_dir / 'subagents') and fpath.suffix == '.jsonl'
                    wkey = f'claude:cc-{native_uuid}/{fpath.stem}' if is_sub else None
                    file_specs.append((f'projects/{tpath.parent.name}/{sib_dir.name}/{rel}', fpath, is_sub, wkey))
    if run_dir is not None:
        rpath = Path(run_dir)
        if os.path.lexists(rpath):
            if rpath.is_symlink() or not rpath.is_dir():
                raise PurgeHold(f'claude_rundir_not_dir:{rpath}')
            dirs_to_remove.append(str(rpath))
            for root, subdirs, files in os.walk(rpath, topdown=True, followlinks=False):
                subdirs.sort()
                files.sort()
                root_p = Path(root)
                for sub in subdirs:
                    sub_p = root_p / sub
                    if sub_p.is_symlink():
                        raise PurgeHold(f'claude_rundir_member_not_regular:{sub_p}')
                for fname in files:
                    fpath = root_p / fname
                    try:
                        st = os.lstat(fpath)
                    except FileNotFoundError:
                        raise PurgeHold(f'claude_source_changed:{fpath} is gone') from None
                    except OSError as error:
                        raise PurgeHold(f'claude_source_changed:{fpath}: {error}') from None
                    if stat.S_ISLNK(st.st_mode):
                        raise PurgeHold(f'claude_rundir_member_not_regular:{fpath}')
                    rel = fpath.relative_to(rpath).as_posix()
                    tar_name = f'run/{native_uuid}/{rel}'
                    if stat.S_ISREG(st.st_mode):
                        file_specs.append((tar_name, fpath, False, None))
                    elif stat.S_ISFIFO(st.st_mode):
                        channel_specs.append((tar_name, fpath, 'fifo', st.st_dev, st.st_ino))
                    else:
                        raise PurgeHold(f'claude_rundir_member_not_regular:{fpath}')
    return file_specs, channel_specs, dirs_to_remove


# @beacon[
#   id=history-trim@_build_claude_original,
#   slice_labels=opc-trim,opc-history,
#   kind=ast,
#   comment=Build and readback-verify a Claude v1 .tar.gz original (or validate members on keyed purge preview when required_actions is given): archives remaining regular files (including legitimately empty retired stdout) with exact SHA-256, rechecks FIFO runtime_channels by kernel S_ISFIFO and (dev, ino) into manifest.runtime_channels without tar payload, and verifies publication through oc_history.read_original.,
# ]
def _build_claude_original(
    target, facts, file_specs, *, runtime_channels=(), con, settings, required_actions=None,
):
    """Read Claude original members and validate FIFO runtime_channels; preview stops before publishing."""
    native = target.removeprefix('cc-')
    key = 'claude:' + target
    created_at = None
    if con is not None:
        row = con.execute('SELECT created_at FROM sessions WHERE key=?', (key,)).fetchone()
        if row is not None:
            raw_created = row['created_at']
            if type(raw_created) is int and raw_created > 0:
                created_at = raw_created

    now_sec = int(datetime.now(timezone.utc).timestamp())
    tar_members = []
    manifest_files = []
    manifest_channels = []
    witnesses = {}
    disk_entries = []
    channel_entries = []

    for tar_name, disk_path, is_transcript, wkey in file_specs:
        try:
            data, sha_hex, st = _read_regular_file(disk_path)
        except OriginalChanged as error:
            raise PurgeHold(f'claude_source_changed:{error}') from None
        tar_members.append((tar_name, data, int(st.st_mtime)))
        entry = {
            'name': tar_name,
            'path': str(disk_path),
            'bytes': len(data),
            'sha256': sha_hex,
            'dev': st.st_dev,
            'ino': st.st_ino,
        }
        manifest_files.append(entry)
        disk_entries.append(entry)
        if wkey is not None:
            last_uuid = None
            try:
                for _, rec in history.transcript_records(disk_path):
                    if rec is not None and isinstance(rec.get('uuid'), str):
                        last_uuid = rec['uuid']
            except Exception as error:
                raise PurgeHold(f'claude_transcript_unreadable:{disk_path}:{error}') from None
            witnesses[wkey] = {
                'kind': 'claude-transcript',
                'ino': st.st_ino,
                'size': st.st_size,
                'mtime_ns': st.st_mtime_ns,
                'last_uuid': last_uuid,
            }

    for chan_name, chan_path, chan_kind, collected_dev, collected_ino in runtime_channels:
        try:
            st = os.lstat(chan_path)
        except FileNotFoundError:
            raise PurgeHold(f'claude_source_changed:{chan_path} is gone') from None
        except OSError as error:
            raise PurgeHold(f'claude_source_changed:{chan_path}: {error}') from None
        if chan_kind != 'fifo' or stat.S_ISLNK(st.st_mode) or not stat.S_ISFIFO(st.st_mode):
            raise PurgeHold(f'claude_source_changed:{chan_path} is not a fifo')
        if (st.st_dev, st.st_ino) != (collected_dev, collected_ino):
            raise PurgeHold(f'claude_source_changed:{chan_path} changed while read')
        channel_entry = {
            'name': chan_name,
            'path': str(chan_path),
            'kind': 'fifo',
            'dev': st.st_dev,
            'ino': st.st_ino,
        }
        manifest_channels.append(channel_entry)
        channel_entries.append(channel_entry)

    if key not in witnesses:
        witnesses[key] = {'kind': 'claude-no-transcript'}

    if required_actions is not None:
        required_actions.append({'action': 'publish_original', 'target': target})
        return None, None, disk_entries, channel_entries

    raw_cwd = facts.get('cwd')
    cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd else None
    record = {
        'native_uuid': native,
        'execution_id': target,
        'generation': facts.get('generation') or 1,
        'cwd': cwd,
    }
    rec_bytes = _original_json(record)
    tar_members.append(('host-record.json', rec_bytes, now_sec))
    manifest_files.append({
        'name': 'host-record.json',
        'bytes': len(rec_bytes),
        'sha256': hashlib.sha256(rec_bytes).hexdigest(),
    })

    manifest = {
        'format': 'session-history-original',
        'format_version': 1,
        'backend': 'claude',
        'id': target,
        'key': key,
        'witnesses': witnesses,
        'files': manifest_files,
        'runtime_channels': manifest_channels,
    }
    manifest_bytes = _original_json(manifest)
    all_members = [('manifest.json', manifest_bytes, now_sec), *tar_members]
    archive_path = _staging_archive_path(settings, key, created_at)
    published_path, archive_sha256, _ = _publish_original(archive_path, all_members, no_replace=True)
    parsed = history.read_original(published_path)
    if parsed.get('runtime_channels') != manifest_channels:
        _remove_unreferenced_archive(published_path)
        raise PurgeHold(f'claude_original_channel_readback_mismatch:{published_path}')
    return published_path, archive_sha256, disk_entries, channel_entries


# @beacon[
#   id=history-trim@_unlink_claude_verified,
#   slice_labels=opc-trim,
#   kind=ast,
#   comment=Exact-member Claude unlink for fresh purge and deleting recovery: verifies regular files by (bytes, sha256) and optional (dev, ino), verifies recorded FIFO runtime_channels strictly by kernel S_ISFIFO and exact (dev, ino) without reading bytes, removes directories deepest-first, and positively verifies zero remaining regular, channel or directory members.,
# ]
def _unlink_claude_verified(disk_entries, dirs_to_remove, *, runtime_channels=(), require_dev_ino=True):
    """Unlink verified regular files and typed FIFO channels, remove dirs last, and verify zero remain."""
    already_absent = []
    for entry in disk_entries:
        path = Path(entry['path'])
        try:
            st_check = os.lstat(path)
        except FileNotFoundError:
            already_absent.append(str(path))
            continue
        if stat.S_ISLNK(st_check.st_mode) or not stat.S_ISREG(st_check.st_mode):
            raise PurgeHold(f'claude_member_changed:{path}')
        try:
            data, sha_hex, st = _read_regular_file(path)
        except OriginalChanged as error:
            raise PurgeHold(f'claude_member_changed:{error}') from None
        if len(data) != entry['bytes'] or sha_hex != entry['sha256']:
            raise PurgeHold(f'claude_member_changed:{path}')
        if require_dev_ino and 'dev' in entry and 'ino' in entry:
            if (st.st_dev, st.st_ino) != (entry['dev'], entry['ino']):
                raise PurgeHold(f'claude_member_inode_changed:{path}')
        os.unlink(path)
    for entry in runtime_channels:
        path = Path(entry['path'])
        try:
            st_check = os.lstat(path)
        except FileNotFoundError:
            already_absent.append(str(path))
            continue
        if entry.get('kind') != 'fifo' or stat.S_ISLNK(st_check.st_mode) or not stat.S_ISFIFO(st_check.st_mode):
            raise PurgeHold(f'claude_channel_changed:{path}')
        dev = entry.get('dev')
        ino = entry.get('ino')
        if type(dev) is not int or type(ino) is not int or (st_check.st_dev, st_check.st_ino) != (dev, ino):
            raise PurgeHold(f'claude_channel_inode_changed:{path}')
        os.unlink(path)
    _rmdir_if_empty_bottom_up(dirs_to_remove)
    # Positive end-state verification: zero recorded members remain.
    for entry in disk_entries:
        if os.path.lexists(entry['path']):
            raise PurgeHold(f"claude_member_still_present:{entry['path']}")
    for entry in runtime_channels:
        if os.path.lexists(entry['path']):
            raise PurgeHold(f"claude_channel_still_present:{entry['path']}")
    for d in dirs_to_remove:
        if os.path.lexists(d):
            raise PurgeHold(f'claude_dir_still_present:{d}')
    return already_absent


# ------------------------------------------------------------------ OpenCode live checks, archive & delete


def _opencode_client(opencode=None, sources=None):
    if opencode is not None:
        return opencode
    if sources is not None and getattr(sources, 'opencode', None) is not None:
        return sources.opencode
    return oc_client


def _validate_opencode_children(sid, kids):
    """Fail-closed validation of OpenCode GET /api/session?parentID=... child list."""
    if not isinstance(kids, list):
        raise PurgeHold(f'opencode_children_malformed:{sid}')
    kid_ids = []
    for item in kids:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'].strip():
            raise PurgeHold(f'opencode_children_malformed:{sid}')
        kid_ids.append(item['id'])
    return sorted(kid_ids)


def _opencode_collect_tree(root_id, client):
    """Recursive descendant closure via GET /api/session?parentID=... (parent-first and leaves-first)."""
    parent_first = []
    children_by_id = {}
    seen = set()

    def visit(sid):
        if sid in seen:
            raise PurgeHold(f'opencode_cycle:{sid}')
        seen.add(sid)
        parent_first.append(sid)
        try:
            kids = client.oc_children(sid)
        except Exception as error:
            raise PurgeHold(f'opencode_children_unreadable:{sid}:{error}') from None
        kid_ids = _validate_opencode_children(sid, kids)
        children_by_id[sid] = kid_ids
        for kid in kid_ids:
            visit(kid)

    visit(root_id)

    leaves_first = []

    def post(sid):
        for kid in children_by_id[sid]:
            post(kid)
        leaves_first.append(sid)

    post(root_id)
    return parent_first, leaves_first, children_by_id


def _opencode_live_in_use_and_snapshot(
    root_id,
    parent_first,
    children_by_id,
    *,
    client,
    con=None,
    settings=None,
    sources=None,
    exports=None,
    require_history_verified=True,
):
    """Run all §3.9.3:12 OpenCode HTTP API in-use checks under history_lock; any error holds."""
    # 1. GET /api/session/active
    try:
        ok, active = client.oc_status()
    except Exception as error:
        raise PurgeHold(f'opencode_active_unreadable:{error}') from None
    if not ok or not isinstance(active, dict):
        raise PurgeHold('opencode_active_malformed')
    for sid in parent_first:
        if sid in active:
            raise PurgeHold(f'opencode_active:{sid}')

    # 2. GET /api/experimental/job?sessionID=<root>&descendants=true
    try:
        jobs = client.oc_get(f'/api/experimental/job?sessionID={root_id}&descendants=true')
    except Exception as error:
        raise PurgeHold(f'opencode_jobs_unreadable:{root_id}:{error}') from None
    if not isinstance(jobs, list):
        raise PurgeHold(f'opencode_jobs_malformed:{root_id}')
    if jobs:
        raise PurgeHold(f'opencode_job_active:{root_id}')

    # 3. Per-member inbox, info (suspended), messages (settled), and History witness
    infos = {}
    messages_by_id = {}
    updated_by_id = {}
    for sid in parent_first:
        try:
            inbox = client.oc_inbox(sid)
        except Exception as error:
            raise PurgeHold(f'opencode_inbox_unreadable:{sid}:{error}') from None
        if not isinstance(inbox, list):
            raise PurgeHold(f'opencode_inbox_malformed:{sid}')
        if inbox:
            raise PurgeHold(f'opencode_inbox_nonempty:{sid}')

        try:
            info = client.oc_session(sid)
            msgs = client.oc_messages(sid)
        except Exception as error:
            raise PurgeHold(f'opencode_session_unreadable:{sid}:{error}') from None
        if not isinstance(info, dict) or info.get('id') != sid or not isinstance(msgs, list):
            raise PurgeHold(f'opencode_session_malformed:{sid}')
        times = info.get('time') or {}
        if times.get('suspended') is not None:
            raise PurgeHold(f'opencode_suspended:{sid}')
        for msg in msgs:
            if not isinstance(msg, dict) or not _original_message_settled(msg):
                raise PurgeHold(f'opencode_unsettled_message:{sid}')

        if require_history_verified and con is not None:
            key = 'opencode:' + sid
            row = con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()
            if row is not None:
                ok_v, v_reason = history.verified(
                    key,
                    con=con,
                    settings=settings,
                    sources=sources if sources is not None else history.Sources(opencode=client),
                    exports=exports,
                    require_export=False,
                )
                if ok_v is not True or v_reason != 'ok':
                    raise PurgeHold(f'opencode_history_unverified:{sid}:{v_reason}')
                if history.opencode_witness(info, msgs) != row['witness']:
                    raise PurgeHold(f'opencode_witness_changed:{sid}')

        infos[sid] = info
        messages_by_id[sid] = msgs
        updated_by_id[sid] = times.get('updated')

    # 4. Verify children tree unchanged since collection
    for sid in parent_first:
        try:
            kids_raw = client.oc_children(sid)
        except Exception as error:
            raise PurgeHold(f'opencode_children_unreadable:{sid}:{error}') from None
        kids_now = _validate_opencode_children(sid, kids_raw)
        if kids_now != children_by_id[sid]:
            raise PurgeHold(f'opencode_children_changed:{sid}')

    return infos, messages_by_id, updated_by_id


def _build_opencode_original(sid, info, messages, *, con, settings, required_actions=None):
    """Prepare an OpenCode original; preview leaves publication and readback outstanding."""
    key = 'opencode:' + sid
    created_at = None
    if con is not None:
        row = con.execute('SELECT created_at FROM sessions WHERE key=?', (key,)).fetchone()
        if row is not None:
            raw_created = row['created_at']
            if type(raw_created) is int and raw_created > 0:
                created_at = raw_created
    if created_at is None:
        times = info.get('time') or {}
        native_created = times.get('created')
        if type(native_created) is int and native_created > 0:
            created_at = native_created
    now_sec = int(datetime.now(timezone.utc).timestamp())
    info_bytes = _original_json(info)
    msgs_bytes = _original_json(messages)
    manifest = {
        'format': 'session-history-original',
        'format_version': 1,
        'backend': 'opencode',
        'id': sid,
        'key': key,
        'witnesses': {key: json.loads(history.opencode_witness(info, messages))},
        'files': [
            {'name': 'session.json', 'bytes': len(info_bytes), 'sha256': hashlib.sha256(info_bytes).hexdigest()},
            {'name': 'messages.json', 'bytes': len(msgs_bytes), 'sha256': hashlib.sha256(msgs_bytes).hexdigest()},
        ],
    }
    manifest_bytes = _original_json(manifest)
    members = [
        ('manifest.json', manifest_bytes, now_sec),
        ('session.json', info_bytes, now_sec),
        ('messages.json', msgs_bytes, now_sec),
    ]
    if required_actions is not None:
        required_actions.append({'action': 'publish_original', 'target': sid})
        return None, None, None
    archive_path = _staging_archive_path(settings, key, created_at)
    return _publish_original(archive_path, members, no_replace=True)


def _opencode_recheck_before_delete(parent_first, updated_by_id, *, client):
    """Last read before first OpenCode DELETE (§3.9.3:13): any change withdraws and deletes nothing."""
    try:
        ok, active = client.oc_status()
    except Exception as error:
        return f'opencode_active_recheck_failed:{error}'
    if not ok or not isinstance(active, dict):
        return 'opencode_active_recheck_malformed'
    for sid in parent_first:
        if sid in active:
            return f'opencode_active_before_delete:{sid}'
        try:
            info = client.oc_session(sid)
        except Exception as error:
            return f'opencode_recheck_failed:{sid}:{error}'
        if ((info.get('time') or {}).get('updated')) != updated_by_id[sid]:
            return f'opencode_updated_before_delete:{sid}'
    return None


def _opencode_member_bindings(leaves_first, archives):
    """Build leaves-first durable per-member (id, archive_path, archive_sha256) bindings for purges.members_json."""
    return [
        {
            'id': sid,
            'archive_path': str(archives[sid][0]),
            'archive_sha256': archives[sid][1],
        }
        for sid in leaves_first
    ]


def _parse_opencode_member_bindings(members_json):
    """Parse and validate durable OpenCode per-member archive bindings from purges.members_json."""
    try:
        raw = json.loads(members_json or '[]')
    except (ValueError, TypeError) as error:
        raise PurgeHold(f'opencode_members_binding_invalid:{error}') from None
    if not isinstance(raw, list) or not raw:
        raise PurgeHold('opencode_members_binding_invalid:empty')
    bindings = []
    seen = set()
    for entry in raw:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get('id'), str) or not entry['id'].strip()
            or not isinstance(entry.get('archive_path'), str) or not entry['archive_path'].strip()
            or not isinstance(entry.get('archive_sha256'), str) or not entry['archive_sha256'].strip()
        ):
            raise PurgeHold('opencode_members_binding_invalid:malformed_entry')
        mid = entry['id']
        if mid in seen:
            raise PurgeHold(f'opencode_members_binding_invalid:duplicate:{mid}')
        seen.add(mid)
        bindings.append({
            'id': mid,
            'archive_path': entry['archive_path'],
            'archive_sha256': entry['archive_sha256'],
        })
    return bindings


def _opencode_delete_leaves_first(leaves_first, *, client):
    """DELETE /api/session/:id leaves-first, root last; positive 404 verification on every member."""
    for sid in leaves_first:
        try:
            status, body = client.oc_delete(sid)
        except Exception as error:
            raise PurgeHold(f'opencode_delete_failed:{sid}:{error}') from None
        if status < 200 or status >= 300:
            raise PurgeHold(f'opencode_delete_http_{status}:{sid}:{body}')
    # Positive end-state check: every member must now return 404.
    for sid in leaves_first:
        try:
            client.oc_session(sid)
        except oc_client.OpenCodeError as error:
            if error.status == 404:
                continue
            raise PurgeHold(f'opencode_verify_gone_failed:{sid}:HTTP_{error.status}') from None
        except Exception as error:
            raise PurgeHold(f'opencode_verify_gone_failed:{sid}:{error}') from None
        raise PurgeHold(f'opencode_still_present:{sid}')
    return []


def _opencode_recover_deleting(root_id, root_archive_path, root_archive_sha256, members_json, *, client):
    """Full crash-in-deleting recovery for OpenCode (§3.9.6): verify every member archive and live state
    against its verified saved original BEFORE issuing any DELETE; any change or live use holds with zero DELETE."""
    if not root_archive_path:
        raise PurgeHold('deleting_missing_archive_path')
    bindings = _parse_opencode_member_bindings(members_json)
    _verify_archive_file(root_archive_path, root_archive_sha256)
    verified_originals = {}
    for entry in bindings:
        mid = entry['id']
        orig, _ = _verify_archive_file(entry['archive_path'], entry['archive_sha256'])
        if orig['info'].get('id') != mid:
            raise PurgeHold(f'opencode_archive_id_mismatch:{mid}')
        if mid == root_id and (
            entry['archive_path'] != root_archive_path
            or (root_archive_sha256 is not None and entry['archive_sha256'] != root_archive_sha256)
        ):
            raise PurgeHold(f'opencode_root_binding_mismatch:{mid}')
        verified_originals[mid] = orig

    recorded_ids = {entry['id'] for entry in bindings}

    # 1. Active check across all recorded members before any DELETE.
    try:
        ok, active = client.oc_status()
    except Exception as error:
        raise PurgeHold(f'opencode_active_unreadable:{error}') from None
    if not ok or not isinstance(active, dict):
        raise PurgeHold('opencode_active_malformed')
    for entry in bindings:
        mid = entry['id']
        if mid in active:
            raise PurgeHold(f'opencode_active:{mid}')

    # 2. Active jobs check for root and descendants before any DELETE.
    try:
        root_jobs = client.oc_get(f'/api/experimental/job?sessionID={root_id}&descendants=true')
    except Exception as error:
        raise PurgeHold(f'opencode_jobs_unreadable:{root_id}:{error}') from None
    if not isinstance(root_jobs, list):
        raise PurgeHold(f'opencode_jobs_malformed:{root_id}')
    if root_jobs:
        raise PurgeHold(f'opencode_job_active:{root_id}')

    # 3. Per-member live read & comparison against verified saved original BEFORE issuing any DELETE.
    already_absent = []
    present_leaves_first = []
    for entry in bindings:
        mid = entry['id']
        try:
            info = client.oc_session(mid)
        except oc_client.OpenCodeError as error:
            if error.status == 404:
                already_absent.append(mid)
                continue
            raise PurgeHold(f'opencode_session_unreadable:{mid}:HTTP_{error.status}') from None
        except Exception as error:
            raise PurgeHold(f'opencode_session_unreadable:{mid}:{error}') from None

        if mid != root_id:
            try:
                m_jobs = client.oc_get(f'/api/experimental/job?sessionID={mid}&descendants=true')
            except Exception as error:
                raise PurgeHold(f'opencode_jobs_unreadable:{mid}:{error}') from None
            if not isinstance(m_jobs, list):
                raise PurgeHold(f'opencode_jobs_malformed:{mid}')
            if m_jobs:
                raise PurgeHold(f'opencode_job_active:{mid}')

        try:
            inbox = client.oc_inbox(mid)
        except Exception as error:
            raise PurgeHold(f'opencode_inbox_unreadable:{mid}:{error}') from None
        if not isinstance(inbox, list):
            raise PurgeHold(f'opencode_inbox_malformed:{mid}')
        if inbox:
            raise PurgeHold(f'opencode_inbox_nonempty:{mid}')

        try:
            msgs = client.oc_messages(mid)
        except Exception as error:
            raise PurgeHold(f'opencode_messages_unreadable:{mid}:{error}') from None
        if not isinstance(info, dict) or info.get('id') != mid or not isinstance(msgs, list):
            raise PurgeHold(f'opencode_session_malformed:{mid}')
        times = info.get('time') or {}
        if times.get('suspended') is not None:
            raise PurgeHold(f'opencode_suspended:{mid}')
        for msg in msgs:
            if not isinstance(msg, dict) or not _original_message_settled(msg):
                raise PurgeHold(f'opencode_unsettled_message:{mid}')

        try:
            kids_raw = client.oc_children(mid)
        except Exception as error:
            raise PurgeHold(f'opencode_children_unreadable:{mid}:{error}') from None
        kid_ids = _validate_opencode_children(mid, kids_raw)
        for kid in kid_ids:
            if kid not in recorded_ids:
                raise PurgeHold(f'opencode_unrecorded_child:{mid}:{kid}')

        orig = verified_originals[mid]
        if (
            history.opencode_witness(info, msgs) != history.opencode_witness(orig['info'], orig['messages'])
            or info != orig['info']
            or msgs != orig['messages']
        ):
            raise PurgeHold(f'opencode_live_changed_since_archive:{mid}')

        present_leaves_first.append(mid)

    # 4. Delete ONLY verified-equal present members leaves-first, then positively verify 404 for every member.
    for mid in present_leaves_first:
        try:
            status, body = client.oc_delete(mid)
        except Exception as error:
            raise PurgeHold(f'opencode_delete_failed:{mid}:{error}') from None
        if status == 404:
            already_absent.append(mid)
            continue
        if status < 200 or status >= 300:
            raise PurgeHold(f'opencode_delete_http_{status}:{mid}:{body}')

    for entry in bindings:
        mid = entry['id']
        try:
            client.oc_session(mid)
        except oc_client.OpenCodeError as error:
            if error.status == 404:
                continue
            raise PurgeHold(f'opencode_verify_gone_failed:{mid}:HTTP_{error.status}') from None
        except Exception as error:
            raise PurgeHold(f'opencode_verify_gone_failed:{mid}:{error}') from None
        raise PurgeHold(f'opencode_still_present:{mid}')

    for entry in bindings:
        _verify_archive_file(entry['archive_path'], entry['archive_sha256'])
    return already_absent, [entry['id'] for entry in bindings]


# ------------------------------------------------------------------ Antigravity (Neon) purge-only helpers


def _neon_discover_closure(c0, *, antigravity_root, room, tx=None):
    """C0 plus unowned index descendants (conversation_summaries.parent_conversation_id, read-only)."""
    root = Path(antigravity_root) if antigravity_root is not None else ANTIGRAVITY_ROOT
    index_db = root / 'conversation_summaries.db'
    closure = [c0]
    visited = {c0}
    if not index_db.is_file():
        return closure
    try:
        con = sqlite3.connect(index_db.resolve().as_uri() + '?mode=ro', uri=True)
    except sqlite3.Error as error:
        raise PurgeHold(f'neon_index_unreadable:{error}') from None
    con.row_factory = sqlite3.Row
    try:
        queue = [c0]
        while queue:
            parent = queue.pop(0)
            try:
                rows = con.execute(
                    'SELECT conversation_id FROM conversation_summaries '
                    'WHERE parent_conversation_id = ? ORDER BY conversation_id ASC',
                    (parent,),
                ).fetchall()
            except sqlite3.Error as error:
                raise PurgeHold(f'neon_index_unreadable:{error}') from None
            for row in rows:
                cid = row['conversation_id']
                if not isinstance(cid, str) or not cid or cid in visited:
                    continue
                visited.add(cid)
                # Exclude any descendant owned by another sessions row (§3.9.3:20).
                if room is not None:
                    own_ans = (
                        room.sessions_by_engine_session_id(cid, tx=tx)
                        if tx is not None
                        else room.sessions_by_engine_session_id(cid)
                    )
                    if not isinstance(own_ans, dict) or own_ans.get('ok') is not True:
                        raise PurgeHold(f'room_unreadable:sessions_by_engine_session_id:{cid}')
                    if any(r.get('engine') == 'antigravity' for r in own_ans.get('items', ())):
                        continue
                closure.append(cid)
                queue.append(cid)
    finally:
        con.close()
    return closure


def _neon_closure_members(closure, *, antigravity_root, run_dir=None):
    """Return (db_paths, ordered_delete_paths) in exact §3.9.3:27 unlink order."""
    root = Path(antigravity_root) if antigravity_root is not None else ANTIGRAVITY_ROOT
    ordered = []
    if run_dir:
        rpath = Path(run_dir)
        if os.path.lexists(rpath):
            ordered.append(str(rpath))
    for cid in closure:
        bdir = root / 'brain' / cid
        if os.path.lexists(bdir):
            ordered.append(str(bdir))
    for cid in closure:
        ann = root / 'annotations' / (cid + '.pbtxt')
        if os.path.lexists(ann):
            ordered.append(str(ann))
    for cid in closure:
        wal = root / 'conversations' / (cid + '.db-wal')
        if os.path.lexists(wal):
            ordered.append(str(wal))
    for cid in closure:
        shm = root / 'conversations' / (cid + '.db-shm')
        if os.path.lexists(shm):
            ordered.append(str(shm))
    db_paths = []
    for cid in closure:
        db = root / 'conversations' / (cid + '.db')
        if os.path.lexists(db):
            db_paths.append(str(db))
            ordered.append(str(db))
    return sorted(db_paths), ordered


def _path_inside_brain_cid(path_str, *, antigravity_root, cid):
    """Confirm path_str is a non-symlink regular file strictly inside <root>/brain/<cid>/."""
    root = Path(antigravity_root) if antigravity_root is not None else ANTIGRAVITY_ROOT
    brain_dir = (root / 'brain' / cid).resolve()
    raw = Path(path_str)
    if not raw.is_absolute():
        return False
    # Check no symlink component from brain_dir down to raw.
    try:
        st = os.lstat(raw)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    try:
        resolved = raw.resolve(strict=True)
        resolved.relative_to(brain_dir)
    except (OSError, ValueError):
        return False
    # Ensure no ancestor inside brain_dir is a symlink.
    cur = raw.parent
    while cur != brain_dir and len(cur.parts) >= len(brain_dir.parts):
        try:
            if stat.S_ISLNK(os.lstat(cur).st_mode):
                return False
        except OSError:
            return False
        cur = cur.parent
    return True


def _upsert_operator_waived(
    store, *, session_id, engine_session_id, recorded_at, recorded_by, required_actions=None,
):
    """Record the explicit waiver on apply, or report that same required write on preview."""
    if required_actions is not None:
        required_actions.append({'action': 'record_operator_waiver', 'target': session_id})
        return
    with store.write('purge') as tx:
        tx.execute(
            'INSERT INTO history_captures ('
            'session_id, engine, engine_session_id, status, '
            'source_path, source_sha256, source_size, '
            'archive_key, body_sha256, recorded_at, recorded_by'
            ") VALUES (?, 'antigravity', ?, 'operator_waived', NULL, NULL, NULL, NULL, NULL, ?, ?) "
            'ON CONFLICT(session_id) DO UPDATE SET '
            'engine=excluded.engine, '
            'engine_session_id=excluded.engine_session_id, '
            'status=excluded.status, '
            'source_path=NULL, source_sha256=NULL, source_size=NULL, '
            'archive_key=NULL, body_sha256=NULL, '
            'recorded_at=excluded.recorded_at, recorded_by=excluded.recorded_by',
            (session_id, engine_session_id, recorded_at, recorded_by),
        )


# @beacon[
#   id=history-trim@_neon_reduced_history_gate,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Shared fact-9 source and cohort assessment for recorded, explicit and carried Neon paths. An action list reports capture/waiver work without writing facts; apply retains final capture under history_lock and OFD locks, source/hash readback and full NeonCaptureError code:detail holds.,
# ]
def _neon_reduced_history_gate(
    target,
    c0,
    owner_facts_list,
    *,
    con,
    settings,
    room,
    store,
    caller,
    antigravity_root,
    explicit_transcript_path=None,
    no_transcript=False,
    automatic=False,
    now_iso=None,
    required_actions=None,
):
    """Assess fact 9; apply prepares it under locks, while preview reports unperformed writes."""
    non_null_paths = sorted({
        f['transcript_path'] for f in owner_facts_list
        if isinstance(f.get('transcript_path'), str) and f['transcript_path']
    })
    if len(non_null_paths) > 1:
        raise PurgeHold('sibling_transcript_path_mismatch')

    # Case 1: Post-C7 recorded transcript_path across owners(C0)
    if len(non_null_paths) == 1:
        recorded_path = non_null_paths[0]
        if no_transcript:
            raise PurgeHold('sibling_has_transcript_path')
        source_path = explicit_transcript_path or recorded_path
        try:
            _, live_size, live_sha256, _ = history._read_and_hash_neon_source(source_path)
        except history.NeonCaptureError as error:
            raise _neon_capture_hold(error) from None

        hc_ans = room.history_capture(target)
        if isinstance(hc_ans, dict) and hc_ans.get('ok') is True:
            hc = hc_ans['data']
            if (
                hc.get('status') == 'captured'
                and hc.get('source_path') == str(source_path)
                and hc.get('source_size') == live_size
                and hc.get('source_sha256') == live_sha256
            ):
                try:
                    stored_row, _ = history.stored_turns(con, hc['archive_key'])
                    if stored_row['body_sha256'] == hc['body_sha256']:
                        return hc
                except (history.BodyUnreadable, sqlite3.Error):
                    pass

        try:
            return history.capture_neon(
                target,
                source_path=source_path,
                engine_session_id=c0,
                con=con,
                settings=settings,
                room=room,
                store=store,
                caller=caller,
                under_purge_lock=True,
                _session_locked=True,
                now=now_iso,
                required_actions=required_actions,
            )
        except history.NeonCaptureError as error:
            raise _neon_capture_hold(error) from None

    # Case 2: Zero owners carry a recorded transcript_path
    if explicit_transcript_path:
        try:
            return history.capture_neon(
                target,
                source_path=explicit_transcript_path,
                engine_session_id=c0,
                con=con,
                settings=settings,
                room=room,
                store=store,
                caller=caller,
                under_purge_lock=True,
                _session_locked=True,
                now=now_iso,
                required_actions=required_actions,
            )
        except history.NeonCaptureError as error:
            raise _neon_capture_hold(error) from None

    if no_transcript and not automatic:
        _upsert_operator_waived(
            store,
            session_id=target,
            engine_session_id=c0,
            recorded_at=now_iso or _utc_iso(),
            recorded_by=caller,
            required_actions=required_actions,
        )
        return {
            'session_id': target,
            'status': 'operator_waived' if required_actions is None else 'operator_waiver_required',
        }

    # Case 3: Carried pre-C7 closed Neon session (boot_id IS NULL) — T2 single-file files[0] witness
    is_carried = any(f.get('boot_id') is None for f in owner_facts_list)
    if is_carried and c0 and con is not None:
        witnesses = []
        for owner_f in owner_facts_list:
            oid = owner_f['id']
            akey = 'antigravity:' + oid
            arow = con.execute('SELECT * FROM sessions WHERE key=?', (akey,)).fetchone()
            if arow is None:
                continue
            arow = dict(arow)
            try:
                w = json.loads(arow['witness'] or '{}')
            except (ValueError, TypeError):
                continue
            files = w.get('files') if isinstance(w, dict) else None
            if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
                continue
            f0 = files[0]
            w_path = f0.get('path')
            w_offset = f0.get('offset')
            w_prefix_sha = f0.get('prefix_sha256')
            if (
                isinstance(w_path, str) and w_path
                and type(w_offset) is int and w_offset >= 0
                and isinstance(w_prefix_sha, str) and w_prefix_sha
            ):
                witnesses.append((w_path, w_offset, w_prefix_sha, arow))

        distinct_wpaths = sorted({item[0] for item in witnesses})
        if len(distinct_wpaths) > 1:
            raise PurgeHold('sibling_transcript_path_mismatch')
        if not witnesses:
            raise PurgeHold('reduced_history_source_not_recorded')

        w_path, w_offset, w_prefix_sha, arow = witnesses[0]
        if not os.path.lexists(w_path):
            raise PurgeHold('capture_source_missing')
        if not _path_inside_brain_cid(w_path, antigravity_root=antigravity_root, cid=c0):
            raise PurgeHold('reduced_history_source_not_recorded')

        try:
            _, live_size, live_sha256, _ = history._read_and_hash_neon_source(w_path)
        except history.NeonCaptureError as error:
            raise _neon_capture_hold(error) from None

        if (live_size, live_sha256) == (w_offset, w_prefix_sha):
            try:
                stored_row, _ = history.stored_turns(con, arow['key'])
                if stored_row['body_sha256'] == arow['body_sha256']:
                    if required_actions is None:
                        history._upsert_history_capture(
                            store,
                            session_id=target,
                            engine='antigravity',
                            engine_session_id=c0,
                            source_path=w_path,
                            source_sha256=live_sha256,
                            source_size=live_size,
                            archive_key=arow['key'],
                            body_sha256=arow['body_sha256'],
                            recorded_at=now_iso or _utc_iso(),
                            recorded_by=caller,
                        )
                    else:
                        required_actions.append({'action': 'record_history_capture', 'target': target})
                    return {
                        'session_id': target, 'source_path': w_path,
                        'status': 'captured' if required_actions is None else 'history_capture_required',
                    }
            except (history.BodyUnreadable, sqlite3.Error):
                pass

        # T2 turns appended or archive readback mismatch -> re-capture under F_OFD_SETLK right here!
        try:
            return history.capture_neon(
                target,
                source_path=w_path,
                engine_session_id=c0,
                con=con,
                settings=settings,
                room=room,
                store=store,
                caller=caller,
                under_purge_lock=True,
                _session_locked=True,
                now=now_iso,
                required_actions=required_actions,
            )
        except history.NeonCaptureError as error:
            raise _neon_capture_hold(error) from None

    raise PurgeHold('transcript_path_not_recorded')


def _neon_unlink_ordered(ordered_paths):
    """Unlink recorded Neon members in exact stored order and positively verify zero remain."""
    already_absent = []
    for raw in ordered_paths:
        outcome = _safe_unlink_path(raw)
        if outcome == 'already_absent':
            already_absent.append(raw)
    for raw in ordered_paths:
        if os.path.lexists(raw):
            raise PurgeHold(f'neon_member_still_present:{raw}')
    return already_absent


# ------------------------------------------------------------------ Rowed purge execution & recovery


def _sync_neon_purge_native_id(tx, prow, engine, esid):
    """Once-from-NULL copy of late Neon sessions.engine_session_id into purges (§3.9.1)."""
    if engine != 'antigravity':
        return
    existing = prow.get('engine_session_id')
    if existing is not None:
        if existing != esid:
            raise PurgeHold(f"purge_engine_session_id_mismatch:{prow['target']}:{existing}!={esid}")
        return
    if not esid:
        return
    cur = tx.execute(
        "UPDATE purges SET engine_session_id=? "
        "WHERE target=? AND engine='antigravity' AND engine_session_id IS NULL",
        (esid, prow['target']),
    )
    if cur.rowcount != 1:
        raise PurgeHold(f"purge_engine_session_id_cas_lost:{prow['target']}")


def _blocking_purge_use(items, *, current_boot_id, required_actions=None):
    """Keep active uses authoritative; preview names the existing prior-boot reconciliation act."""
    for use in items:
        if (required_actions is not None and current_boot_id
                and use.get('boot_id') is not None and use['boot_id'] != current_boot_id):
            required_actions.append({'action': 'reconcile_purge_use', 'use_id': use['use_id']})
        else:
            return use
    return None


def _assess_rowed_facts(
    room,
    target,
    *,
    tx,
    automatic,
    expected_states,
    current_boot_id,
    boot_id_path,
    cgroup_root,
    native_already_purged=False,
    require_history_capture=False,
    con=None,
    opencode_descendants=(),
    verified_descendants=None,
    retention_days=None,
    now=None,
    required_actions=None,
):
    """One F2 fact predicate: preview names preparation; apply requires the actual recorded facts."""
    purge_ans = room.purge(target, tx=tx)
    if not isinstance(purge_ans, dict) or purge_ans.get('ok') is not True:
        if required_actions is not None and not automatic and _room_error_code(purge_ans) == 'not_found':
            required_actions.append({'action': 'insert_pending', 'target': target})
            prow = None
        else:
            raise PurgeHold('purge_row_missing')
    else:
        prow = purge_ans['data']
    if prow is not None and prow['state'] not in expected_states:
        raise PurgeHold(f"state_changed:{prow['state']}")

    # Fact 6 (automatic step 2 only)
    if automatic:
        pkey = prow.get('plan_notice_key')
        if not pkey:
            raise PurgeHold('plan_notice_key_missing')
        msg_ans = room.message_by_key(pkey, tx=tx)
        if not isinstance(msg_ans, dict) or msg_ans.get('ok') is not True:
            raise PurgeHold('plan_notice_not_yet_delivered')
        mstate = msg_ans['data']['state']
        if mstate != 'passed':
            raise PurgeHold(f'plan_notice_state:{mstate}')

    facts = _read_trim_facts(room, target, tx=tx)
    hold_15 = _eval_facts_1_to_5(
        facts, allow_unrecorded_program=not automatic, automatic=automatic,
        retention_days=retention_days, now=now,
    )
    if hold_15 is not None:
        raise PurgeHold(hold_15)

    engine = facts['engine']
    esid = facts.get('engine_session_id')
    if engine == 'antigravity':
        prow_esid = prow.get('engine_session_id') if prow is not None else None
        if prow_esid is not None and prow_esid != esid:
            raise PurgeHold(f'purge_engine_session_id_mismatch:{target}:{prow_esid}!={esid}')
        if not esid and automatic:
            raise PurgeHold('engine_session_id_not_recorded')
    native_id = esid if engine == 'antigravity' else target
    cutover_boot = _cutover_boot_id(room, tx=tx)

    # Fact 7 (store + quiescence/drain across target and all sibling owners)
    owners = _cohort_owner_ids(room, engine, target, esid, tx=tx)
    for oid in owners:
        ofacts = facts if oid == target else _read_trim_facts(room, oid, tx=tx)
        if oid != target:
            shold = _eval_facts_1_to_5(
                ofacts, allow_unrecorded_program=False, automatic=automatic,
                retention_days=retention_days, now=now,
            )
            if shold is not None:
                raise PurgeHold(f'sibling_held:{oid}:{shold}')
        if engine in ('claude', 'antigravity'):
            qhold = _eval_row_quiescence_and_drain(
                ofacts,
                current_boot_id=current_boot_id,
                cutover_boot_id=cutover_boot,
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
            )
            if qhold is not None:
                raise PurgeHold(qhold if oid == target else f'sibling_{qhold}:{oid}')

    if native_id is not None:
        pn_ans = room.purges_by_native(engine, native_id, tx=tx)
        if not isinstance(pn_ans, dict) or pn_ans.get('ok') is not True:
            raise PurgeHold('room_unreadable:purges_by_native')
        for sib_p in pn_ans.get('items', ()):
            if sib_p['target'] != target and sib_p['state'] == 'deleting':
                raise PurgeHold(f"sibling_deleting:{sib_p['target']}")

        # Fact 8 (purge_uses)
        uses_ans = room.purge_uses_active(engine, native_id, tx=tx)
        if not isinstance(uses_ans, dict) or uses_ans.get('ok') is not True:
            raise PurgeHold('room_unreadable:purge_uses_active')
        blocking = _blocking_purge_use(
            uses_ans.get('items', ()), current_boot_id=current_boot_id, required_actions=required_actions)
        if blocking is not None:
            raise PurgeHold(f"active_purge_use:{blocking['use_id']}")

    # OpenCode rowed descendants must pass ALL §3.9.2 facts themselves.
    for desc_id in opencode_descendants:
        if desc_id == target:
            continue
        desc_sess = room.session(desc_id, tx=tx, live=False)
        if isinstance(desc_sess, dict) and desc_sess.get('ok') is True:
            dfacts = _read_trim_facts(room, desc_id, tx=tx)
            dhold = _eval_facts_1_to_5(
                dfacts, allow_unrecorded_program=not automatic, automatic=automatic,
                retention_days=retention_days, now=now,
            )
            if dhold is not None:
                raise PurgeHold(f'descendant_held:{desc_id}:{dhold}')
            du_ans = room.purge_uses_active('opencode', desc_id, tx=tx)
            if not isinstance(du_ans, dict) or du_ans.get('ok') is not True:
                raise PurgeHold(f'room_unreadable:purge_uses_active:{desc_id}')
            blocking = _blocking_purge_use(
                du_ans.get('items', ()), current_boot_id=current_boot_id, required_actions=required_actions)
            if blocking is not None:
                raise PurgeHold(f"descendant_active_purge_use:{desc_id}:{blocking['use_id']}")
            dpn_ans = room.purges_by_native('opencode', desc_id, tx=tx)
            if not isinstance(dpn_ans, dict) or dpn_ans.get('ok') is not True:
                raise PurgeHold(f'room_unreadable:purges_by_native:{desc_id}')
            for sib_p in dpn_ans.get('items', ()):
                if sib_p['target'] != target and sib_p['state'] == 'deleting':
                    raise PurgeHold(f"descendant_deleting:{sib_p['target']}")
            dp_ans = room.purge(desc_id, tx=tx)
            if not isinstance(dp_ans, dict) or dp_ans.get('ok') is not True:
                if _room_error_code(dp_ans) == 'not_found':
                    raise PurgeHold(f'descendant_purge_row_missing:{desc_id}')
                raise PurgeHold(f'room_unreadable:purge:{desc_id}')
            dprow = dp_ans['data']
            dstate = dprow['state']
            if dstate == 'deleting':
                raise PurgeHold(f'descendant_deleting:{desc_id}')
            if automatic:
                if dstate != 'planned':
                    raise PurgeHold(f'descendant_state:{desc_id}:{dstate}')
                dpkey = dprow.get('plan_notice_key')
                if not dpkey:
                    raise PurgeHold(f'descendant_plan_notice_key_missing:{desc_id}')
                dmsg_ans = room.message_by_key(dpkey, tx=tx)
                if not isinstance(dmsg_ans, dict) or dmsg_ans.get('ok') is not True:
                    raise PurgeHold(f'descendant_plan_notice_not_yet_delivered:{desc_id}')
                dmstate = dmsg_ans['data']['state']
                if dmstate != 'passed':
                    raise PurgeHold(f'descendant_plan_notice_state:{desc_id}:{dmstate}')
            else:
                if dstate == 'purged':
                    raise PurgeHold(f'descendant_already_purged:{desc_id}')
                if dstate not in ('pending', 'planned', 'withdrawn', 'plan_returned', 'restored'):
                    raise PurgeHold(f'descendant_state:{desc_id}:{dstate}')
            if verified_descendants is not None:
                verified_descendants[desc_id] = dstate
        elif _room_error_code(desc_sess) != 'not_found':
            raise PurgeHold(f'room_unreadable:session:{desc_id}')

    # Fact 9 (Antigravity reduced-History recorded fact)
    if engine == 'antigravity' and require_history_capture and not native_already_purged:
        if required_actions is not None and any(
            action.get('target') == target
            and action['action'] in ('capture_neon', 'record_operator_waiver', 'record_history_capture')
            for action in required_actions
        ):
            # These are not substituted capture facts. Apply must do the named
            # work and this same predicate must then read back the real records.
            return prow, facts
        hc_ans = room.history_capture(target, tx=tx)
        if not isinstance(hc_ans, dict) or hc_ans.get('ok') is not True:
            raise PurgeHold('history_capture_not_recorded')
        hc = hc_ans['data']
        if hc['status'] == 'operator_waived':
            if automatic:
                raise PurgeHold('operator_waived_forbidden_in_sweep')
        elif hc['status'] == 'captured':
            if con is not None:
                try:
                    srow, _ = history.stored_turns(con, hc['archive_key'])
                    if srow['body_sha256'] != hc['body_sha256']:
                        raise PurgeHold('archive_readback_mismatch')
                except (history.BodyUnreadable, sqlite3.Error):
                    raise PurgeHold('archive_readback_mismatch') from None
        else:
            raise PurgeHold(f"invalid_history_capture_status:{hc['status']}")

    return prow, facts


def _verify_all_9_facts_in_tx(room, target, *, tx, **kwargs):
    """Re-read the shared F2 predicate inside the real deleting transaction, with no preparation waiver."""
    return _assess_rowed_facts(room, target, tx=tx, **kwargs)


def _commit_withdrawn(store, target, expected_states, why, now_iso):
    placeholders = ','.join('?' for _ in expected_states)
    with store.write('purge') as tx:
        cur = tx.execute(
            f"UPDATE purges SET state='withdrawn', plan_notice_key=NULL, ended_at=?, why=? "
            f"WHERE target=? AND state IN ({placeholders})",
            (now_iso, str(why), target, *expected_states),
        )
        return cur.rowcount == 1


def _commit_purged(store, target, *, why=None, now_iso=None):
    with store.write('purge') as tx:
        tx.execute(
            "UPDATE purges SET state='purged', plan_notice_key=NULL, ended_at=?, why=? "
            "WHERE target=? AND state='deleting'",
            (now_iso or _utc_iso(), why, target),
        )


def _is_neon_run_dir_only_members(members, *, run_dir, antigravity_root=None):
    """True iff members has zero native .db/brain/annotations/conversations paths (only run_dir or empty)."""
    if not isinstance(members, list):
        return False
    root = Path(antigravity_root) if antigravity_root is not None else ANTIGRAVITY_ROOT
    native_roots = (root / 'brain', root / 'annotations', root / 'conversations')
    expected_run_dir = os.path.normpath(str(run_dir)) if isinstance(run_dir, str) and run_dir else None
    for item in members:
        if not isinstance(item, str) or not item:
            return False
        if item.endswith(('.db', '.db-wal', '.db-shm', '.pbtxt')):
            return False
        p = Path(item)
        if any(part in ('brain', 'annotations') for part in p.parts):
            return False
        for nr in native_roots:
            try:
                p.relative_to(nr)
                return False
            except ValueError:
                pass
        if expected_run_dir is None or os.path.normpath(item) != expected_run_dir:
            return False
    return True


# @beacon[
#   id=history-trim@_recover_deleting_rowed,
#   slice_labels=opc-trim,
#   kind=ast,
#   comment=Step 1 crash-in-deleting recovery for one rowed target: for Claude reconstructs regular files and typed FIFO runtime_channels from the verified original manifest and delegates to _unlink_claude_verified (preserving exact FIFO type/dev/ino checks and honest deleting state on mismatch); retains OpenCode and Neon OFD-locked deleting recovery.,
# ]
def _recover_deleting_rowed(
    prow,
    *,
    con,
    settings,
    sources,
    room,
    store,
    opencode,
    antigravity_root,
    proc_root,
    claude_sessions_dir,
    tmp_root,
    boot_id_path,
    cgroup_root,
    now_iso,
):
    """Step 1 crash-in-deleting recovery for one rowed target (§3.9.6)."""
    target = prow['target']
    engine = prow['engine']
    members = json.loads(prow['members_json'] or '[]')
    current_boot = _current_boot_id(boot_id_path)

    if engine == 'claude':
        if not prow.get('archive_path'):
            raise PurgeHold('deleting_missing_archive_path')
        parsed, _ = _verify_archive_file(prow['archive_path'], prow.get('archive_sha256'))
        facts = _read_trim_facts(room, target)
        live_hold, proc_unreadable = _claude_live_in_use(
            [target], [facts.get('run_dir')],
            current_boot_id=current_boot,
            proc_root=proc_root,
            claude_sessions_dir=claude_sessions_dir,
            tmp_root=tmp_root,
        )
        if live_hold:
            raise PurgeHold(live_hold)
        # Match manifest entries and typed runtime_channels from archive to disk paths recorded in members_json.
        by_path = {}
        for item in parsed['manifest']['files']:
            if isinstance(item, dict) and item.get('path'):
                by_path[item['path']] = item
        channels_by_path = {}
        for item in parsed.get('runtime_channels', ()):
            if isinstance(item, dict) and item.get('path'):
                channels_by_path[item['path']] = item
        disk_entries = []
        channel_entries = []
        dirs = []
        for p in members:
            if p in by_path:
                disk_entries.append(by_path[p])
            elif p in channels_by_path:
                channel_entries.append(channels_by_path[p])
            else:
                dirs.append(p)
        already_absent = _unlink_claude_verified(
            disk_entries, dirs, runtime_channels=channel_entries, require_dev_ino=False,
        )
        _verify_archive_file(prow['archive_path'], prow.get('archive_sha256'))
        why = ('already_absent:' + ','.join(already_absent)) if already_absent else None
        _commit_purged(store, target, why=why, now_iso=now_iso)
        return {
            'target': target, 'engine': engine, 'outcome': 'purged',
            'already_absent': already_absent, 'proc_unreadable': proc_unreadable,
        }

    if engine == 'opencode':
        client = _opencode_client(opencode, sources)
        already_absent, _ = _opencode_recover_deleting(
            target,
            prow.get('archive_path'),
            prow.get('archive_sha256'),
            prow.get('members_json'),
            client=client,
        )
        why = ('already_absent:' + ','.join(already_absent)) if already_absent else None
        _commit_purged(store, target, why=why, now_iso=now_iso)
        return {'target': target, 'engine': engine, 'outcome': 'purged', 'already_absent': already_absent}

    if engine == 'antigravity':
        facts = _read_trim_facts(room, target)
        cutover_boot = _cutover_boot_id(room)
        qhold = _eval_row_quiescence_and_drain(
            facts,
            current_boot_id=current_boot,
            cutover_boot_id=cutover_boot,
            boot_id_path=boot_id_path,
            cgroup_root=cgroup_root,
        )
        if qhold:
            raise PurgeHold(qhold)
        prow_esid = prow.get('engine_session_id')
        sess_esid = facts.get('engine_session_id')
        if prow_esid is not None and sess_esid is not None and prow_esid != sess_esid:
            raise PurgeHold(f'purge_engine_session_id_mismatch:{target}:{prow_esid}!={sess_esid}')
        esid = prow_esid or sess_esid
        if esid and _is_neon_run_dir_only_members(
            members, run_dir=facts.get('run_dir'), antigravity_root=antigravity_root,
        ):
            pn_ans = room.purges_by_native('antigravity', esid)
            if not isinstance(pn_ans, dict) or pn_ans.get('ok') is not True:
                raise PurgeHold('room_unreadable:purges_by_native')
            prior_purged = next(
                (p['target'] for p in pn_ans.get('items', ()) if p['target'] != target and p['state'] == 'purged'),
                None,
            )
            if prior_purged is not None:
                already_absent = _neon_unlink_ordered(members)
                why_parts = [f'native_already_purged_by:{prior_purged}']
                if already_absent:
                    why_parts.append('already_absent:' + str(len(already_absent)))
                _commit_purged(store, target, why=';'.join(why_parts), now_iso=now_iso)
                return {'target': target, 'engine': engine, 'outcome': 'purged', 'already_absent': already_absent}
        db_paths = [p for p in members if isinstance(p, str) and p.endswith('.db')]
        with _neon_ofd_locks(db_paths):
            # Re-verify history_captures + archive.sqlite3 readback on rowed Neon target (§3.9.6:7)
            hc_ans = room.history_capture(target)
            if not isinstance(hc_ans, dict) or hc_ans.get('ok') is not True:
                raise PurgeHold('history_capture_not_recorded')
            hc = hc_ans['data']
            if hc['status'] == 'captured' and con is not None:
                try:
                    srow, _ = history.stored_turns(con, hc['archive_key'])
                    if srow['body_sha256'] != hc['body_sha256']:
                        raise PurgeHold('archive_readback_mismatch')
                except (history.BodyUnreadable, sqlite3.Error):
                    raise PurgeHold('archive_readback_mismatch') from None
            already_absent = _neon_unlink_ordered(members)
            why_parts = []
            if already_absent:
                why_parts.append('already_absent:' + str(len(already_absent)))
            _commit_purged(store, target, why=';'.join(why_parts) if why_parts else None, now_iso=now_iso)
        return {'target': target, 'engine': engine, 'outcome': 'purged', 'already_absent': already_absent}

    raise PurgeHold(f'unsupported_engine:{engine}')


# @beacon[
#   id=history-trim@_execute_rowed_purge,
#   slice_labels=opc-trim,
#   kind=ast,
#   comment=Execute or read-only assess one rowed F2 purge across Claude, OpenCode and Neon: for Claude collects regular files plus typed FIFO runtime_channels (validating on preview and archiving into the verified original on apply), includes all regular/channel/dir paths in members_json before the deleting CAS, unlinks via _unlink_claude_verified, and commits purged only after positive absence verification.,
# ]
def _execute_rowed_purge(
    target,
    *,
    expected_states,
    automatic,
    caller,
    con,
    settings,
    sources,
    exports,
    room,
    store,
    opencode=None,
    antigravity_root=None,
    proc_root=None,
    claude_sessions_dir=None,
    tmp_root=None,
    boot_id_path=None,
    cgroup_root=None,
    explicit_paths=None,
    explicit_transcript_path=None,
    no_transcript=False,
    now_iso=None,
    required_actions=None,
):
    """Share F2 observation and clauses; an action list returns before every publication or delete."""
    now_iso = now_iso or _utc_iso()
    current_boot = _current_boot_id(boot_id_path)
    if required_actions is None:
        _reconcile_boot_uses(store, current_boot_id=current_boot, now_iso=now_iso)

    facts = _read_trim_facts(room, target)
    engine = facts['engine']
    esid = facts.get('engine_session_id')
    cutover_boot = _cutover_boot_id(room)

    def assessed(members, **checks):
        _assess_rowed_facts(
            room, target, tx=None, automatic=automatic, expected_states=expected_states,
            current_boot_id=current_boot, boot_id_path=boot_id_path, cgroup_root=cgroup_root,
            retention_days=settings.retention_days,
            now=datetime.fromisoformat(now_iso.replace('Z', '+00:00')).timestamp(),
            con=con, required_actions=required_actions, **checks,
        )
        required_actions.append({'action': 'delete_members', 'target': target})
        return {'target': target, 'engine': engine, 'members': members}

    # Pre-archive / pre-lock checks
    hold_15 = _eval_facts_1_to_5(
        facts, allow_unrecorded_program=not automatic, automatic=automatic,
        retention_days=settings.retention_days,
        now=datetime.fromisoformat(now_iso.replace('Z', '+00:00')).timestamp(),
    )
    if hold_15 is not None:
        raise PurgeHold(hold_15)

    if engine == 'claude':
        qhold = _eval_row_quiescence_and_drain(
            facts, current_boot_id=current_boot, cutover_boot_id=cutover_boot,
            boot_id_path=boot_id_path, cgroup_root=cgroup_root,
        )
        if qhold:
            raise PurgeHold(qhold)

        tpath, run_dir = _resolve_claude_rowed_paths(
            target, facts, explicit_paths, con=con, sources=sources,
        )
        live_hold, proc_unreadable = _claude_live_in_use(
            [target], [run_dir],
            current_boot_id=current_boot,
            proc_root=proc_root,
            claude_sessions_dir=claude_sessions_dir,
            tmp_root=tmp_root,
        )
        if live_hold:
            raise PurgeHold(live_hold)

        native = target.removeprefix('cc-')
        file_specs, channel_specs, dirs = _collect_claude_files(tpath, run_dir, native_uuid=native, sources=sources)
        archive_path, archive_sha256, disk_entries, channel_entries = _build_claude_original(
            target, facts, file_specs, runtime_channels=channel_specs,
            con=con, settings=settings, required_actions=required_actions,
        )
        members_list = [e['path'] for e in disk_entries] + [e['path'] for e in channel_entries] + list(dirs)
        if required_actions is not None:
            return {
                **assessed(members_list),
                'proc_unreadable': proc_unreadable,
            }
        won_cas = False
        try:
            with store.write('purge') as tx:
                prow, _ = _verify_all_9_facts_in_tx(
                    room, target, tx=tx, automatic=automatic, expected_states=expected_states,
                    current_boot_id=current_boot, boot_id_path=boot_id_path, cgroup_root=cgroup_root,
                    retention_days=settings.retention_days,
                    now=datetime.fromisoformat(now_iso.replace('Z', '+00:00')).timestamp(),
                )
                cur = tx.execute(
                    "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, "
                    "members_json=?, started_at=?, started_by=?, ended_at=NULL, why=NULL "
                    "WHERE target=? AND state=?",
                    (str(archive_path), archive_sha256, _canonical_json(members_list),
                     now_iso, caller, target, prow['state']),
                )
                won_cas = cur.rowcount == 1
        except PurgeHold:
            _remove_unreferenced_archive(archive_path)
            raise
        except BaseException:
            _remove_unreferenced_archive(archive_path)
            raise
        if not won_cas:
            _remove_unreferenced_archive(archive_path)
            raise PurgeHold('cas_lost')

        already_absent = _unlink_claude_verified(
            disk_entries, dirs, runtime_channels=channel_entries, require_dev_ino=True,
        )
        _verify_archive_file(archive_path, archive_sha256)
        why_parts = []
        if already_absent:
            why_parts.append('already_absent:' + ','.join(already_absent))
        if facts.get('boot_id') is None and cutover_boot and current_boot:
            why_parts.append(f'carried_boot:{cutover_boot}->{current_boot}')
        _commit_purged(store, target, why=';'.join(why_parts) if why_parts else None, now_iso=now_iso)
        return {
            'target': target, 'engine': engine, 'outcome': 'purged',
            'archive_path': str(archive_path), 'archive_sha256': archive_sha256,
            'proc_unreadable': proc_unreadable,
        }

    if engine == 'opencode':
        client = _opencode_client(opencode, sources)
        parent_first, leaves_first, children_by_id = _opencode_collect_tree(target, client)
        infos, msgs_by_id, updated_by_id = _opencode_live_in_use_and_snapshot(
            target, parent_first, children_by_id,
            client=client, con=con, settings=settings, sources=sources, exports=exports,
            require_history_verified=True,
        )
        archives = {}
        try:
            for sid in parent_first:
                apath, asha, _ = _build_opencode_original(
                    sid, infos[sid], msgs_by_id[sid], con=con, settings=settings,
                    required_actions=required_actions,
                )
                archives[sid] = (apath, asha)
        except BaseException:
            if required_actions is None:
                for apath, _ in archives.values():
                    _remove_unreferenced_archive(apath)
            raise

        if required_actions is not None:
            return assessed(leaves_first, opencode_descendants=parent_first)
        root_apath, root_asha = archives[target]
        root_bindings = _opencode_member_bindings(leaves_first, archives)
        descendant_purges = []
        descendant_states = {}
        try:
            with store.write('purge') as tx:
                prow, _ = _verify_all_9_facts_in_tx(
                    room, target, tx=tx, automatic=automatic, expected_states=expected_states,
                    current_boot_id=current_boot, boot_id_path=boot_id_path, cgroup_root=cgroup_root,
                    opencode_descendants=parent_first,
                    verified_descendants=descendant_states,
                    retention_days=settings.retention_days,
                    now=datetime.fromisoformat(now_iso.replace('Z', '+00:00')).timestamp(),
                )
                cur = tx.execute(
                    "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, "
                    "members_json=?, started_at=?, started_by=?, ended_at=NULL, why=NULL "
                    "WHERE target=? AND state=?",
                    (str(root_apath), root_asha, _canonical_json(root_bindings),
                     now_iso, caller, target, prow['state']),
                )
                if cur.rowcount != 1:
                    raise PurgeHold('cas_lost')
                for desc_id, desc_expected_state in descendant_states.items():
                    d_apath, d_asha = archives[desc_id]
                    d_bindings = _opencode_member_bindings([desc_id], archives)
                    dcur = tx.execute(
                        "UPDATE purges SET state='deleting', archive_path=?, archive_sha256=?, "
                        "members_json=?, started_at=?, started_by=?, ended_at=NULL, why=NULL "
                        "WHERE target=? AND state=?",
                        (str(d_apath), d_asha, _canonical_json(d_bindings),
                         now_iso, caller, desc_id, desc_expected_state),
                    )
                    if dcur.rowcount != 1:
                        raise PurgeHold('cas_lost')
                    descendant_purges.append(desc_id)
        except BaseException:
            for apath, _ in archives.values():
                _remove_unreferenced_archive(apath)
            raise

        # Last read before first OpenCode DELETE (§3.9.3:13)
        changed_reason = _opencode_recheck_before_delete(parent_first, updated_by_id, client=client)
        if changed_reason is not None:
            _commit_withdrawn(store, target, ('deleting',), changed_reason, now_iso)
            for desc_id in descendant_purges:
                _commit_withdrawn(store, desc_id, ('deleting',), changed_reason, now_iso)
            raise PurgeHold(changed_reason)

        _opencode_delete_leaves_first(leaves_first, client=client)
        _verify_archive_file(root_apath, root_asha)
        _commit_purged(store, target, why=None, now_iso=now_iso)
        for desc_id in descendant_purges:
            _commit_purged(store, desc_id, why=f'purged_with_parent:{target}', now_iso=now_iso)
        return {
            'target': target, 'engine': engine, 'outcome': 'purged',
            'archive_path': str(root_apath), 'archive_sha256': root_asha,
            'members': leaves_first,
        }

    if engine == 'antigravity':
        # ZERO new antigravity .tar.gz originals (Dan [ap:TNKX15], [ap:QV4ABA]).
        if not esid:
            if automatic:
                raise PurgeHold('engine_session_id_not_recorded')
            qhold = _eval_row_quiescence_and_drain(
                facts, current_boot_id=current_boot, cutover_boot_id=cutover_boot,
                boot_id_path=boot_id_path, cgroup_root=cgroup_root,
            )
            if qhold:
                raise PurgeHold(qhold)
            # Explicit --apply with NULL engine_session_id: requires --transcript-path or --no-transcript
            if explicit_transcript_path:
                try:
                    history.capture_neon(
                        target,
                        source_path=explicit_transcript_path,
                        engine_session_id=None,
                        con=con,
                        settings=settings,
                        room=room,
                        store=store,
                        caller=caller,
                        under_purge_lock=True,
                        _session_locked=True,
                        now=now_iso,
                        required_actions=required_actions,
                    )
                except history.NeonCaptureError as error:
                    raise _neon_capture_hold(error) from None
            elif no_transcript:
                _upsert_operator_waived(
                    store, session_id=target, engine_session_id=None,
                    recorded_at=now_iso, recorded_by=caller,
                    required_actions=required_actions,
                )
            else:
                raise PurgeHold('engine_session_id_not_recorded')

            ordered = [str(facts['run_dir'])] if facts.get('run_dir') and os.path.lexists(facts['run_dir']) else []
            if required_actions is not None:
                return assessed(ordered, require_history_capture=True)
            with store.write('purge') as tx:
                prow, tx_facts = _verify_all_9_facts_in_tx(
                    room, target, tx=tx, automatic=False, expected_states=expected_states,
                    current_boot_id=current_boot, boot_id_path=boot_id_path, cgroup_root=cgroup_root,
                    require_history_capture=True, con=con,
                )
                if tx_facts.get('engine_session_id') is not None:
                    raise PurgeHold('engine_session_id_changed')
                _sync_neon_purge_native_id(tx, prow, 'antigravity', tx_facts.get('engine_session_id'))
                cur = tx.execute(
                    "UPDATE purges SET state='deleting', archive_path=NULL, archive_sha256=NULL, "
                    "members_json=?, started_at=?, started_by=?, ended_at=NULL, why=NULL "
                    "WHERE target=? AND state=?",
                    (_canonical_json(ordered), now_iso, caller, target, prow['state']),
                )
                if cur.rowcount != 1:
                    raise PurgeHold('cas_lost')
            already_absent = _neon_unlink_ordered(ordered)
            why = 'run_dir_only' + (f';already_absent:{len(already_absent)}' if already_absent else '')
            _commit_purged(store, target, why=why, now_iso=now_iso)
            return {'target': target, 'engine': engine, 'outcome': 'purged', 'members': ordered}

        # Non-null engine_session_id C0: check if a sibling already purged C0
        pn_ans = room.purges_by_native('antigravity', esid)
        if not isinstance(pn_ans, dict) or pn_ans.get('ok') is not True:
            raise PurgeHold('room_unreadable:purges_by_native')
        prior_purged = next(
            (p['target'] for p in pn_ans.get('items', ()) if p['target'] != target and p['state'] == 'purged'),
            None,
        )
        owners = _cohort_owner_ids(room, 'antigravity', target, esid)
        owner_facts_list = [facts if oid == target else _read_trim_facts(room, oid) for oid in owners]
        for ofacts in owner_facts_list:
            qhold = _eval_row_quiescence_and_drain(
                ofacts, current_boot_id=current_boot, cutover_boot_id=cutover_boot,
                boot_id_path=boot_id_path, cgroup_root=cgroup_root,
            )
            if qhold:
                raise PurgeHold(qhold if ofacts['id'] == target else f"sibling_{qhold}:{ofacts['id']}")

        if prior_purged is not None:
            ordered = [str(facts['run_dir'])] if facts.get('run_dir') and os.path.lexists(facts['run_dir']) else []
            if required_actions is not None:
                return assessed(ordered, native_already_purged=True)
            with store.write('purge') as tx:
                prow, tx_facts = _verify_all_9_facts_in_tx(
                    room, target, tx=tx, automatic=automatic, expected_states=expected_states,
                    current_boot_id=current_boot, boot_id_path=boot_id_path, cgroup_root=cgroup_root,
                    native_already_purged=True,
                    retention_days=settings.retention_days,
                    now=datetime.fromisoformat(now_iso.replace('Z', '+00:00')).timestamp(),
                )
                tx_esid = tx_facts.get('engine_session_id')
                if tx_esid != esid:
                    raise PurgeHold('engine_session_id_changed')
                _sync_neon_purge_native_id(tx, prow, 'antigravity', tx_esid)
                cur = tx.execute(
                    "UPDATE purges SET state='deleting', archive_path=NULL, archive_sha256=NULL, "
                    "members_json=?, started_at=?, started_by=?, ended_at=NULL, why=NULL "
                    "WHERE target=? AND state=?",
                    (_canonical_json(ordered), now_iso, caller, target, prow['state']),
                )
                if cur.rowcount != 1:
                    raise PurgeHold('cas_lost')
            _neon_unlink_ordered(ordered)
            _commit_purged(store, target, why=f'native_already_purged_by:{prior_purged}', now_iso=now_iso)
            return {'target': target, 'engine': engine, 'outcome': 'purged', 'members': ordered}

        # Native-deleting purge: discover closure, acquire F_OFD_SETLK BEFORE reduced-History gate,
        # keep F_OFD_SETLK open through delete and purged commit!
        closure = _neon_discover_closure(esid, antigravity_root=antigravity_root, room=room)
        db_paths, ordered = _neon_closure_members(
            closure, antigravity_root=antigravity_root, run_dir=facts.get('run_dir'),
        )
        with _neon_ofd_locks(db_paths, probe_only=required_actions is not None):
            if required_actions is not None:
                required_actions.append({'action': 'acquire_native_locks', 'target': target})
            _neon_reduced_history_gate(
                target,
                esid,
                owner_facts_list,
                con=con,
                settings=settings,
                room=room,
                store=store,
                caller=caller,
                antigravity_root=antigravity_root,
                explicit_transcript_path=explicit_transcript_path,
                no_transcript=no_transcript,
                automatic=automatic,
                now_iso=now_iso,
                required_actions=required_actions,
            )
            if required_actions is not None:
                return assessed(ordered, require_history_capture=True)
            with store.write('purge') as tx:
                prow, tx_facts = _verify_all_9_facts_in_tx(
                    room, target, tx=tx, automatic=automatic, expected_states=expected_states,
                    current_boot_id=current_boot, boot_id_path=boot_id_path, cgroup_root=cgroup_root,
                    require_history_capture=True, con=con,
                    retention_days=settings.retention_days,
                    now=datetime.fromisoformat(now_iso.replace('Z', '+00:00')).timestamp(),
                )
                tx_esid = tx_facts.get('engine_session_id')
                if tx_esid != esid:
                    raise PurgeHold('engine_session_id_changed')
                _sync_neon_purge_native_id(tx, prow, 'antigravity', tx_esid)
                cur = tx.execute(
                    "UPDATE purges SET state='deleting', archive_path=NULL, archive_sha256=NULL, "
                    "members_json=?, started_at=?, started_by=?, ended_at=NULL, why=NULL "
                    "WHERE target=? AND state=?",
                    (_canonical_json(ordered), now_iso, caller, target, prow['state']),
                )
                if cur.rowcount != 1:
                    raise PurgeHold('cas_lost')
            already_absent = _neon_unlink_ordered(ordered)
            why_parts = []
            if already_absent:
                why_parts.append('already_absent:' + str(len(already_absent)))
            if facts.get('boot_id') is None and cutover_boot and current_boot:
                why_parts.append(f'carried_boot:{cutover_boot}->{current_boot}')
            _commit_purged(store, target, why=';'.join(why_parts) if why_parts else None, now_iso=now_iso)
        return {'target': target, 'engine': engine, 'outcome': 'purged', 'members': ordered}

    raise PurgeHold(f'unsupported_engine:{engine}')


# ------------------------------------------------------------------ Foreign purge (§3.9.5)


def _check_foreign_unowned_and_unmarked(
    room, engine, native_id, target, *, tx=None, current_boot_id=None, required_actions=None,
):
    """Check foreign ownership, marks and uses; preview keeps prior-boot reconciliation outstanding."""
    check_sid = ('cc-' + native_id) if engine == 'claude' else native_id
    if engine in ('claude', 'opencode'):
        s_ans = room.session(check_sid, tx=tx, live=False) if tx is not None else room.session(check_sid, live=False)
        if isinstance(s_ans, dict) and s_ans.get('ok') is True:
            raise PurgeHold(f'target_is_owned:{check_sid}')
        if _room_error_code(s_ans) != 'not_found':
            raise PurgeHold(f'room_unreadable:session:{check_sid}')
    else:
        own_ans = (
            room.sessions_by_engine_session_id(native_id, tx=tx)
            if tx is not None
            else room.sessions_by_engine_session_id(native_id)
        )
        if not isinstance(own_ans, dict) or own_ans.get('ok') is not True:
            raise PurgeHold('room_unreadable:sessions_by_engine_session_id')
        if any(r.get('engine') == 'antigravity' for r in own_ans.get('items', ())):
            raise PurgeHold(f'target_is_owned:{native_id}')

    # Check marks on session:<target> and session:<check_sid>
    for subj in dict.fromkeys((f'session:{target}', f'session:{check_sid}', f'session:{native_id}')):
        for kind in ('star', 'keep'):
            m_ans = (
                room.marks(kind=kind, subject=subj, limit=10, tx=tx)
                if tx is not None
                else room.marks(kind=kind, subject=subj, limit=10)
            )
            if not isinstance(m_ans, dict) or m_ans.get('ok') is not True:
                raise PurgeHold(f'room_unreadable:marks:{subj}')
            if m_ans.get('items'):
                raise PurgeHold(f'marked:{kind}:{subj}')

    # Check no active purge_uses and no sibling deleting
    uses_ans = (
        room.purge_uses_active(engine, native_id, tx=tx)
        if tx is not None
        else room.purge_uses_active(engine, native_id)
    )
    if not isinstance(uses_ans, dict) or uses_ans.get('ok') is not True:
        raise PurgeHold('room_unreadable:purge_uses_active')
    blocking = _blocking_purge_use(
        uses_ans.get('items', ()), current_boot_id=current_boot_id, required_actions=required_actions)
    if blocking is not None:
        raise PurgeHold(f"active_purge_use:{blocking['use_id']}")


def _neon_is_descendant_of_owned(cid, *, antigravity_root, room):
    """Walk conversation_summaries.parent_conversation_id upward to confirm cid is not an owned descendant."""
    root = Path(antigravity_root) if antigravity_root is not None else ANTIGRAVITY_ROOT
    index_db = root / 'conversation_summaries.db'
    if not index_db.is_file():
        return False
    try:
        con = sqlite3.connect(index_db.resolve().as_uri() + '?mode=ro', uri=True)
    except sqlite3.Error as error:
        raise PurgeHold(f'neon_index_unreadable:{error}') from None
    con.row_factory = sqlite3.Row
    try:
        cur = cid
        seen = {cid}
        while True:
            try:
                row = con.execute(
                    'SELECT parent_conversation_id FROM conversation_summaries WHERE conversation_id = ?',
                    (cur,),
                ).fetchone()
            except sqlite3.Error as error:
                raise PurgeHold(f'neon_index_unreadable:{error}') from None
            if row is None or not row['parent_conversation_id']:
                return False
            parent = row['parent_conversation_id']
            if parent in seen:
                return False
            seen.add(parent)
            own_ans = room.sessions_by_engine_session_id(parent)
            if not isinstance(own_ans, dict) or own_ans.get('ok') is not True:
                raise PurgeHold(f'room_unreadable:sessions_by_engine_session_id:{parent}')
            if any(r.get('engine') == 'antigravity' for r in own_ans.get('items', ())):
                return True
            cur = parent
    finally:
        con.close()


def _execute_foreign_purge(
    target,
    engine,
    native_id,
    *,
    caller,
    con,
    settings,
    sources,
    exports,
    room,
    store,
    opencode=None,
    antigravity_root=None,
    proc_root=None,
    claude_sessions_dir=None,
    tmp_root=None,
    boot_id_path=None,
    explicit_paths=None,
    explicit_transcript_path=None,
    now_iso=None,
    required_actions=None,
):
    """Share foreign observations and checks; an action list stops before publication and deletion."""
    now_iso = now_iso or _utc_iso()
    current_boot = _current_boot_id(boot_id_path)
    if required_actions is None:
        _reconcile_boot_uses(store, current_boot_id=current_boot, now_iso=now_iso)
    _check_foreign_unowned_and_unmarked(
        room, engine, native_id, target, current_boot_id=current_boot, required_actions=required_actions)

    # Check if already in 'deleting' (crash retry)
    existing_ans = room.purge(target)
    existing = existing_ans['data'] if (isinstance(existing_ans, dict) and existing_ans.get('ok') is True) else None

    if engine == 'claude':
        # Plain delete per §3.9.5 & Dan [ap:HAOAN5]: zero quarantine, archive_path=NULL
        if existing is not None and existing['state'] == 'deleting':
            members = json.loads(existing['members_json'] or '[]')
            live_hold, proc_unreadable = _claude_live_in_use(
                [native_id], [],
                current_boot_id=current_boot,
                proc_root=proc_root,
                claude_sessions_dir=claude_sessions_dir,
                tmp_root=tmp_root,
            )
            if live_hold:
                raise PurgeHold(live_hold)
            already_absent = []
            for p in members:
                if _safe_unlink_path(p) == 'already_absent':
                    already_absent.append(p)
            for p in members:
                if os.path.lexists(p):
                    raise PurgeHold(f'foreign_claude_still_present:{p}')
            _commit_purged(store, target, why=('already_absent:' + str(len(already_absent))) if already_absent else None, now_iso=now_iso)
            return {
                'target': target, 'engine': engine, 'outcome': 'purged',
                'members': members, 'proc_unreadable': proc_unreadable,
            }

        if not explicit_paths:
            raise PurgeHold('foreign_claude_requires_path')
        resolved_paths = []
        for raw in explicit_paths:
            p = Path(raw)
            if not os.path.lexists(p):
                raise PurgeHold(f'foreign_path_missing:{p}')
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                raise PurgeHold(f'foreign_path_symlink:{p}')
            if stat.S_ISREG(st.st_mode):
                if p.name != native_id + '.jsonl':
                    raise PurgeHold(f'foreign_path_uuid_mismatch:{p}')
                resolved_paths.append(str(p))
                sib = p.with_suffix('')
                if os.path.lexists(sib):
                    if stat.S_ISLNK(os.lstat(sib).st_mode) or not sib.is_dir():
                        raise PurgeHold(f'foreign_sibling_not_dir:{sib}')
                    resolved_paths.append(str(sib))
            elif stat.S_ISDIR(st.st_mode):
                if p.name != native_id:
                    raise PurgeHold(f'foreign_dir_uuid_mismatch:{p}')
                resolved_paths.append(str(p))
            else:
                raise PurgeHold(f'foreign_path_not_regular:{p}')
        resolved_paths = list(dict.fromkeys(resolved_paths))

        live_hold, proc_unreadable = _claude_live_in_use(
            [native_id], [],
            current_boot_id=current_boot,
            proc_root=proc_root,
            claude_sessions_dir=claude_sessions_dir,
            tmp_root=tmp_root,
        )
        if live_hold:
            raise PurgeHold(live_hold)

        if required_actions is not None:
            required_actions.append({'action': 'delete_members', 'target': target})
            return {'target': target, 'engine': engine, 'members': resolved_paths,
                    'proc_unreadable': proc_unreadable}
        with store.write('purge') as tx:
            _check_foreign_unowned_and_unmarked(room, engine, native_id, target, tx=tx)
            tx.execute(
                'INSERT INTO purges ('
                'target, engine, engine_session_id, state, plan_count, '
                'archive_path, archive_sha256, members_json, started_at, started_by, ended_at, why'
                ") VALUES (?, 'claude', ?, 'deleting', 0, NULL, NULL, ?, ?, ?, NULL, NULL) "
                'ON CONFLICT(target) DO UPDATE SET '
                "state='deleting', archive_path=NULL, archive_sha256=NULL, "
                'members_json=excluded.members_json, started_at=excluded.started_at, '
                'started_by=excluded.started_by, ended_at=NULL, why=NULL '
                "WHERE purges.state IN ('withdrawn', 'purged', 'restored')",
                (target, native_id, _canonical_json(resolved_paths), now_iso, caller),
            )
            row_after = tx.execute('SELECT state FROM purges WHERE target=?', (target,)).fetchone()
            if row_after is None or row_after['state'] != 'deleting':
                raise PurgeHold('cas_lost')

        already_absent = []
        for p in resolved_paths:
            if _safe_unlink_path(p) == 'already_absent':
                already_absent.append(p)
        for p in resolved_paths:
            if os.path.lexists(p):
                raise PurgeHold(f'foreign_claude_still_present:{p}')
        _commit_purged(store, target, why=('already_absent:' + str(len(already_absent))) if already_absent else None, now_iso=now_iso)
        return {
            'target': target, 'engine': engine, 'outcome': 'purged',
            'members': resolved_paths, 'proc_unreadable': proc_unreadable,
        }

    if engine == 'antigravity':
        # Plain delete per §3.9.5 & Dan [ap:HAOAN5]: zero quarantine, archive_path=NULL
        if _neon_is_descendant_of_owned(native_id, antigravity_root=antigravity_root, room=room):
            raise PurgeHold(f'target_is_descendant_of_owned:{native_id}')

        if existing is not None and existing['state'] == 'deleting':
            ordered = json.loads(existing['members_json'] or '[]')
            db_paths = [p for p in ordered if isinstance(p, str) and p.endswith('.db')]
            with _neon_ofd_locks(db_paths):
                already_absent = _neon_unlink_ordered(ordered)
                _commit_purged(store, target, why=('already_absent:' + str(len(already_absent))) if already_absent else None, now_iso=now_iso)
            return {'target': target, 'engine': engine, 'outcome': 'purged', 'members': ordered}

        closure = _neon_discover_closure(native_id, antigravity_root=antigravity_root, room=room)
        db_paths, ordered = _neon_closure_members(closure, antigravity_root=antigravity_root, run_dir=None)
        with _neon_ofd_locks(db_paths, probe_only=required_actions is not None):
            if explicit_transcript_path:
                try:
                    history.capture_neon(
                        target,
                        source_path=explicit_transcript_path,
                        engine_session_id=native_id,
                        con=con,
                        settings=settings,
                        room=room,
                        store=store,
                        caller=caller,
                        under_purge_lock=True,
                        _session_locked=True,
                        now=now_iso,
                        required_actions=required_actions,
                    )
                except history.NeonCaptureError as error:
                    raise _neon_capture_hold(error) from None
            if required_actions is not None:
                required_actions.extend([
                    {'action': 'acquire_native_locks', 'target': target},
                    {'action': 'delete_members', 'target': target},
                ])
                return {'target': target, 'engine': engine, 'members': ordered}
            with store.write('purge') as tx:
                _check_foreign_unowned_and_unmarked(room, engine, native_id, target, tx=tx)
                tx.execute(
                    'INSERT INTO purges ('
                    'target, engine, engine_session_id, state, plan_count, '
                    'archive_path, archive_sha256, members_json, started_at, started_by, ended_at, why'
                    ") VALUES (?, 'antigravity', ?, 'deleting', 0, NULL, NULL, ?, ?, ?, NULL, NULL) "
                    'ON CONFLICT(target) DO UPDATE SET '
                    "state='deleting', archive_path=NULL, archive_sha256=NULL, "
                    'members_json=excluded.members_json, started_at=excluded.started_at, '
                    'started_by=excluded.started_by, ended_at=NULL, why=NULL '
                    "WHERE purges.state IN ('withdrawn', 'purged')",
                    (target, native_id, _canonical_json(ordered), now_iso, caller),
                )
                row_after = tx.execute('SELECT state FROM purges WHERE target=?', (target,)).fetchone()
                if row_after is None or row_after['state'] != 'deleting':
                    raise PurgeHold('cas_lost')
            already_absent = _neon_unlink_ordered(ordered)
            _commit_purged(store, target, why=('already_absent:' + str(len(already_absent))) if already_absent else None, now_iso=now_iso)
        return {'target': target, 'engine': engine, 'outcome': 'purged', 'members': ordered}

    if engine == 'opencode':
        client = _opencode_client(opencode, sources)
        if existing is not None and existing['state'] == 'deleting':
            already_absent, member_ids = _opencode_recover_deleting(
                native_id,
                existing.get('archive_path'),
                existing.get('archive_sha256'),
                existing.get('members_json'),
                client=client,
            )
            _commit_purged(store, target, why=('already_absent:' + ','.join(already_absent)) if already_absent else None, now_iso=now_iso)
            return {'target': target, 'engine': engine, 'outcome': 'purged', 'members': member_ids}

        # Verify not a descendant of an owned OpenCode session
        try:
            root_info = client.oc_session(native_id)
        except Exception as error:
            raise PurgeHold(f'opencode_session_unreadable:{native_id}:{error}') from None
        cur_parent = root_info.get('parentID') if isinstance(root_info, dict) else None
        seen_anc = {native_id}
        while isinstance(cur_parent, str) and cur_parent and cur_parent not in seen_anc:
            seen_anc.add(cur_parent)
            p_ans = room.session(cur_parent, live=False)
            if isinstance(p_ans, dict) and p_ans.get('ok') is True:
                raise PurgeHold(f'target_is_descendant_of_owned:{cur_parent}')
            if _room_error_code(p_ans) != 'not_found':
                raise PurgeHold(f'room_unreadable:session:{cur_parent}')
            try:
                pinfo = client.oc_session(cur_parent)
            except Exception as error:
                raise PurgeHold(f'opencode_ancestor_unreadable:{cur_parent}:{error}') from None
            if not isinstance(pinfo, dict):
                raise PurgeHold(f'opencode_ancestor_malformed:{cur_parent}')
            cur_parent = pinfo.get('parentID')

        parent_first, leaves_first, children_by_id = _opencode_collect_tree(native_id, client)
        for desc_id in parent_first:
            s_ans = room.session(desc_id, live=False)
            if isinstance(s_ans, dict) and s_ans.get('ok') is True:
                raise PurgeHold(f'descendant_is_owned:{desc_id}')
            if _room_error_code(s_ans) != 'not_found':
                raise PurgeHold(f'room_unreadable:session:{desc_id}')

        infos, msgs_by_id, updated_by_id = _opencode_live_in_use_and_snapshot(
            native_id, parent_first, children_by_id,
            client=client, con=con, settings=settings, sources=sources, exports=exports,
            require_history_verified=False,
        )
        archives = {}
        try:
            for sid in parent_first:
                apath, asha, _ = _build_opencode_original(
                    sid, infos[sid], msgs_by_id[sid], con=con, settings=settings,
                    required_actions=required_actions,
                )
                archives[sid] = (apath, asha)
        except BaseException:
            if required_actions is None:
                for apath, _ in archives.values():
                    _remove_unreferenced_archive(apath)
            raise

        if required_actions is not None:
            required_actions.append({'action': 'delete_members', 'target': target})
            return {'target': target, 'engine': engine, 'members': leaves_first}
        root_apath, root_asha = archives[native_id]
        foreign_bindings = _opencode_member_bindings(leaves_first, archives)
        try:
            with store.write('purge') as tx:
                _check_foreign_unowned_and_unmarked(room, engine, native_id, target, tx=tx)
                tx.execute(
                    'INSERT INTO purges ('
                    'target, engine, engine_session_id, state, plan_count, '
                    'archive_path, archive_sha256, members_json, started_at, started_by, ended_at, why'
                    ") VALUES (?, 'opencode', ?, 'deleting', 0, ?, ?, ?, ?, ?, NULL, NULL) "
                    'ON CONFLICT(target) DO UPDATE SET '
                    "state='deleting', archive_path=excluded.archive_path, "
                    'archive_sha256=excluded.archive_sha256, members_json=excluded.members_json, '
                    'started_at=excluded.started_at, started_by=excluded.started_by, ended_at=NULL, why=NULL '
                    "WHERE purges.state IN ('withdrawn', 'purged', 'restored')",
                    (target, native_id, str(root_apath), root_asha, _canonical_json(foreign_bindings), now_iso, caller),
                )
                row_after = tx.execute('SELECT state FROM purges WHERE target=?', (target,)).fetchone()
                if row_after is None or row_after['state'] != 'deleting':
                    raise PurgeHold('cas_lost')
        except BaseException:
            for apath, _ in archives.values():
                _remove_unreferenced_archive(apath)
            raise

        changed_reason = _opencode_recheck_before_delete(parent_first, updated_by_id, client=client)
        if changed_reason is not None:
            _commit_withdrawn(store, target, ('deleting',), changed_reason, now_iso)
            raise PurgeHold(changed_reason)

        _opencode_delete_leaves_first(leaves_first, client=client)
        _verify_archive_file(root_apath, root_asha)
        _commit_purged(store, target, why=None, now_iso=now_iso)
        return {
            'target': target, 'engine': engine, 'outcome': 'purged',
            'archive_path': str(root_apath), 'archive_sha256': root_asha,
            'members': leaves_first,
        }

    raise PurgeHold(f'unsupported_engine:{engine}')


# ------------------------------------------------------------------ 3-step sweep (§3.9.4)


def _page_active_rowed_purges(room, *, tx=None):
    """Page Room.purges_active strictly skipping foreign:* entries."""
    items = []
    cursor = None
    while True:
        page = (
            room.purges_active(limit=200, cursor=cursor, tx=tx)
            if tx is not None
            else room.purges_active(limit=200, cursor=cursor)
        )
        if not isinstance(page, dict) or page.get('ok') is not True or not isinstance(page.get('items'), list):
            raise RuntimeError('Room.purges_active refused: ' + history.compact(page))
        for row in page['items']:
            target = row.get('target')
            if isinstance(target, str) and not target.startswith('foreign:'):
                items.append(row)
        if not page['has_more']:
            break
        next_cursor = page['next_cursor']
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
            raise RuntimeError('Room.purges_active returned has_more without an advancing next_cursor')
        cursor = next_cursor
    return items


HELD_INLINE_LIMIT = 25
HELD_SUMMARY_GROUP_LIMIT = 25
HELD_TARGET_MAX_BYTES = 48
HELD_ENGINE_MAX_BYTES = 16
HELD_REASON_MAX_BYTES = 80
HELD_CODE_MAX_BYTES = 64


def _clean_notice_token(value, max_bytes):
    """Collapse all Unicode whitespace to single ASCII spaces and clip safely by UTF-8 bytes."""
    text = ' '.join(str(value or '').split())
    if not text:
        return 'unknown'
    encoded = text.encode('utf-8')
    if len(encoded) <= max_bytes:
        return text
    clipped = encoded[:max(0, max_bytes - 3)].decode('utf-8', errors='ignore').rstrip()
    return clipped + '...'


# @beacon[
#   id=history-trim@_format_plan_notice_body,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Format the purge-plan: Mail notice body for sweep_purges Step 3: lists all planned rows completely while bounding the held section under 4 KiB via single-line whitespace-collapsed UTF-8 caps (<=25 inline rows or >25 top-25 grouped by committed engine and canonical reason prefix plus overflow) and always appending the --list footer when held rows exist.,
# ]
def _format_plan_notice_body(planned_entries, held_entries, *, actor='job:oc-history-sweep'):
    lines = [f'History sweep purge plan ({actor}):', '']
    lines.append(f'Planned for purge on next sweep ({len(planned_entries)}):')
    for target, program, engine, plan_count in planned_entries:
        prog_label = program or 'freestanding'
        lines.append(f'- {target} | program={prog_label} | engine={engine} | plan_count={plan_count}')
    if held_entries:
        lines.append('')
        lines.append(f'Held active purges ({len(held_entries)}):')
        if len(held_entries) <= HELD_INLINE_LIMIT:
            for target, engine, reason in held_entries:
                t_disp = _clean_notice_token(target, HELD_TARGET_MAX_BYTES)
                e_disp = _clean_notice_token(engine, HELD_ENGINE_MAX_BYTES)
                r_disp = _clean_notice_token(reason, HELD_REASON_MAX_BYTES)
                lines.append(f'- {t_disp} ({e_disp}): {r_disp}')
        else:
            grouped = {}
            for _, engine, reason in held_entries:
                e_disp = _clean_notice_token(engine, HELD_ENGINE_MAX_BYTES)
                code_disp = _clean_notice_token(str(reason or '').partition(':')[0], HELD_CODE_MAX_BYTES)
                key = (e_disp, code_disp)
                grouped[key] = grouped.get(key, 0) + 1
            ranked = sorted(grouped.items(), key=lambda item: (-item[1], item[0][0], item[0][1]))
            for (e_disp, code_disp), count in ranked[:HELD_SUMMARY_GROUP_LIMIT]:
                lines.append(f'- {e_disp} | {code_disp}: {count}')
            overflow = ranked[HELD_SUMMARY_GROUP_LIMIT:]
            if overflow:
                rem_rows = sum(count for _, count in overflow)
                lines.append(
                    f'- ... and {len(overflow)} more (engine, reason) group(s) '
                    f'covering {rem_rows} held purge(s)'
                )
        lines.append('Full held list: oc.sh history purge --list')
    return '\n'.join(lines)


# @beacon[
#   id=history-trim@_page_retention_candidates,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Page stopped sessions whose recorded activity has reached Dan's retention age, before the empty-purge return. This selects pending candidates without stopping sessions or interpreting retired park and close facts.,
# ]
def _page_retention_candidates(reading, inactive_before):
    """Read every bounded stopped-session page at the retention cutoff."""
    found, cursor = [], None
    while True:
        page = reading.stopped_sessions(inactive_before=inactive_before, limit=200, cursor=cursor, live=False)
        if not isinstance(page, dict) or page.get('ok') is not True or not isinstance(page.get('items'), list):
            raise RuntimeError('Room.stopped_sessions refused: ' + history.compact(page))
        found.extend(page['items'])
        if not page['has_more']:
            return found
        next_cursor = page['next_cursor']
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
            raise RuntimeError('Room.stopped_sessions returned has_more without an advancing next_cursor')
        cursor = next_cursor


# @beacon[
#   id=history-trim@sweep_purges,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=F2 sweep selects stopped sessions at the configured retention age into pending rows without any stop act; unset retention plans nothing. Preserve deleting recovery, prior-plan execution and withdrawal, all nine purge facts, and atomic planning plus the existing keyed Mail notice. No new wake or deletion fence.,
# ]
def sweep_purges(
    *,
    con=None,
    settings=None,
    sources=None,
    exports=None,
    room=None,
    store=None,
    opencode=None,
    antigravity_root=None,
    proc_root=None,
    claude_sessions_dir=None,
    tmp_root=None,
    boot_id_path=None,
    cgroup_root=None,
    caller=None,
    env=None,
    require_caller=False,
    now=None,
    _lock_held=False,
    blocking=None,
):
    """Run F2 §3.9.4's 3-step automatic purge sweep over rowed purges (never foreign:*)."""
    settings = oc_history_settings.load() if settings is None else settings
    sources = sources or history.Sources(opencode=opencode)
    exports = exports or history.ExportIndex(settings)
    now_iso = _utc_iso(now)
    result = {
        'retention': 'retention_days_not_set' if settings.retention_days is None else 'configured',
        'recovered': [],
        'purged': [],
        'withdrawn': [],
        'plan_returned': [],
        'planned': [],
        'held': [],
        'notice_key': None,
        'failures': [],
    }

    with ExitStack() as stack:
        caller_id = caller
        if require_caller:
            caller_id = history.attest_history_caller(
                'oc-history-sweep',
                'purge_sweep',
                store=store,
                room=room,
                env=env,
                caller=caller_id,
            )

        if not _lock_held:
            if blocking is None:
                eff_blocking = (
                    caller_id == 'job:oc-history-sweep'
                    if caller_id is not None
                    else is_attested_sweep_unit(env=env)
                )
            else:
                eff_blocking = bool(blocking)
            stack.enter_context(history.history_lock(settings, 'sweep', blocking=eff_blocking))

        engine_store, reading = _open_store_and_room(stack, room=room, store=store)

        # Step 0 selects by recorded stopped activity, never by a stop's cause.
        now_epoch = datetime.fromisoformat(now_iso.replace('Z', '+00:00')).timestamp()
        if settings.retention_days is not None:
            candidates = _page_retention_candidates(reading, now_epoch - settings.retention_days * 86400)
            if candidates:
                engine_store = _ensure_store(stack, engine_store, room=reading)
                if caller_id is None:
                    caller_id = history.attest_history_caller(
                        'oc-history-sweep', 'purge_sweep', store=engine_store, room=reading, env=env,
                    )
                with engine_store.write('purge') as tx:
                    for row in candidates:
                        tx.execute(
                            "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                            "VALUES (?, ?, ?, 'pending', 0) ON CONFLICT(target) DO NOTHING",
                            (row['id'], row['engine'], row.get('engine_session_id')),
                        )

        initial_active = _page_active_rowed_purges(reading)
        if not initial_active:
            return result

        engine_store = _ensure_store(stack, engine_store, room=reading)
        if caller_id is None:
            caller_id = history.attest_history_caller(
                'oc-history-sweep',
                'purge_sweep',
                store=engine_store,
                room=reading,
                env=env,
            )
        if con is None:
            history.seed_missing(settings)
            con = history.open_archive(settings.archive_path)
            stack.callback(con.close)

        current_boot = _current_boot_id(boot_id_path)
        _reconcile_boot_uses(engine_store, current_boot_id=current_boot, now_iso=now_iso)

        # ---- Step 1: Finish every rowed 'deleting' row (§3.9.6)
        deleting_rows = [row for row in initial_active if row['state'] == 'deleting']
        for prow in deleting_rows:
            try:
                rec = _recover_deleting_rowed(
                    prow,
                    con=con,
                    settings=settings,
                    sources=sources,
                    room=reading,
                    store=engine_store,
                    opencode=opencode,
                    antigravity_root=antigravity_root,
                    proc_root=proc_root,
                    claude_sessions_dir=claude_sessions_dir,
                    tmp_root=tmp_root,
                    boot_id_path=boot_id_path,
                    cgroup_root=cgroup_root,
                    now_iso=now_iso,
                )
                result['recovered'].append(rec)
            except PurgeHold as hold:
                result['held'].append((prow['target'], hold.reason))
            except Exception as error:
                result['failures'].append({'target': prow['target'], 'step': 'deleting', 'reason': str(error)})

        # ---- Step 2: Act ONLY on rowed targets already 'planned' before this run began
        w_this_run = set()
        notice_waiting_map = {}
        planned_before = [row for row in initial_active if row['state'] == 'planned']
        for prow in planned_before:
            target = prow['target']
            action = None
            with engine_store.write('purge') as tx:
                cur_ans = reading.purge(target, tx=tx)
                if not isinstance(cur_ans, dict) or cur_ans.get('ok') is not True:
                    continue
                cur_row = cur_ans['data']
                if cur_row['state'] != 'planned':
                    continue
                pkey = cur_row.get('plan_notice_key')
                if not pkey:
                    notice_waiting_map[target] = 'plan_notice_not_yet_delivered'
                    continue
                msg_ans = reading.message_by_key(pkey, tx=tx)
                if not isinstance(msg_ans, dict) or msg_ans.get('ok') is not True:
                    notice_waiting_map[target] = 'plan_notice_not_yet_delivered'
                    continue
                mdata = msg_ans['data']
                mstate = mdata['state']
                if mstate in ('waiting', 'passing', 'not known'):
                    notice_waiting_map[target] = 'plan_notice_not_yet_delivered'
                    continue
                if mstate == 'returned':
                    ret_why = 'plan_notice_returned:' + str(mdata.get('returned_why') or 'unknown')
                    tx.execute(
                        "UPDATE purges SET state='plan_returned', ended_at=?, why=? "
                        "WHERE target=? AND state='planned'",
                        (now_iso, ret_why, target),
                    )
                    result['plan_returned'].append({'target': target, 'why': ret_why})
                    continue
                if mstate == 'passed':
                    action = 'purge'
                else:
                    notice_waiting_map[target] = f'plan_notice_state:{mstate}'
                    continue

            if action == 'purge':
                try:
                    purged = _execute_rowed_purge(
                        target,
                        expected_states=('planned',),
                        automatic=True,
                        caller=caller_id,
                        con=con,
                        settings=settings,
                        sources=sources,
                        exports=exports,
                        room=reading,
                        store=engine_store,
                        opencode=opencode,
                        antigravity_root=antigravity_root,
                        proc_root=proc_root,
                        claude_sessions_dir=claude_sessions_dir,
                        tmp_root=tmp_root,
                        boot_id_path=boot_id_path,
                        cgroup_root=cgroup_root,
                        now_iso=now_iso,
                    )
                    result['purged'].append(purged)
                except PurgeHold as hold:
                    withdrew = _commit_withdrawn(engine_store, target, ('planned',), hold.reason, now_iso)
                    if withdrew:
                        w_this_run.add(target)
                        result['withdrawn'].append({'target': target, 'why': hold.reason})
                    else:
                        post_ans = reading.purge(target)
                        post_state = (
                            post_ans['data']['state']
                            if (isinstance(post_ans, dict) and post_ans.get('ok') is True)
                            else None
                        )
                        if post_state == 'withdrawn':
                            w_this_run.add(target)
                            result['withdrawn'].append({'target': target, 'why': hold.reason})
                        else:
                            result['held'].append((target, hold.reason))
                except Exception as error:
                    result['failures'].append({'target': target, 'step': 'planned', 'reason': str(error)})

        # ---- Step 3: Plan and announce over pending/withdrawn excluding W_this_run, plan_returned, deleting, planned
        fresh_active = _page_active_rowed_purges(reading)
        candidates = []
        held_map = {}
        held_engine = {}
        for row in fresh_active:
            target = row['target']
            state = row['state']
            if state in ('pending', 'withdrawn') and target not in w_this_run:
                hold_reason, facts = _eval_planning_predicate(
                    reading, target, retention_days=settings.retention_days, now=now_epoch,
                )
                if hold_reason is None:
                    if row['engine'] == 'antigravity':
                        existing_esid = row.get('engine_session_id')
                        sess_esid = facts.get('engine_session_id') if isinstance(facts, dict) else None
                        if existing_esid is not None and existing_esid != sess_esid:
                            held_map[target] = f'purge_engine_session_id_mismatch:{target}:{existing_esid}!={sess_esid}'
                            held_engine[target] = row['engine']
                            continue
                    candidates.append(target)
                else:
                    held_map[target] = hold_reason
                    held_engine[target] = row['engine']
            elif target in w_this_run:
                held_map[target] = row.get('why') or 'withdrawn_this_run'
                held_engine[target] = row['engine']
            elif state == 'plan_returned':
                held_map[target] = row.get('why') or 'plan_returned'
                held_engine[target] = row['engine']
            elif state == 'planned':
                held_map[target] = notice_waiting_map.get(target, 'plan_notice_not_yet_delivered')
                held_engine[target] = row['engine']
            elif state == 'deleting':
                held_map[target] = row.get('why') or 'deleting_incomplete'
                held_engine[target] = row['engine']

        candidates.sort()
        if candidates:
            from engine.msg.store import Mail
            clock = (lambda: float(now)) if isinstance(now, (int, float)) else None
            mail = Mail(engine_store, clock=clock) if clock is not None else Mail(engine_store)

            with engine_store.write(('purge', 'state')) as tx:
                committed = []
                for target in candidates:
                    p_ans = reading.purge(target, tx=tx)
                    if not isinstance(p_ans, dict) or p_ans.get('ok') is not True:
                        continue
                    prow = p_ans['data']
                    if prow['state'] not in ('pending', 'withdrawn'):
                        continue
                    hold_reason, facts = _eval_planning_predicate(
                        reading, target, tx=tx, retention_days=settings.retention_days, now=now_epoch,
                    )
                    if hold_reason is not None:
                        held_map[target] = hold_reason
                        held_engine[target] = prow['engine']
                        continue
                    sess_esid = facts.get('engine_session_id') if isinstance(facts, dict) else None
                    if prow['engine'] == 'antigravity':
                        existing_esid = prow.get('engine_session_id')
                        if existing_esid is not None and existing_esid != sess_esid:
                            held_map[target] = f'purge_engine_session_id_mismatch:{target}:{existing_esid}!={sess_esid}'
                            held_engine[target] = prow['engine']
                            continue
                    scope = facts.get('program_scope') if isinstance(facts, dict) else None
                    prog = scope[1] if (isinstance(scope, (tuple, list)) and len(scope) == 2 and scope[0] == 'program') else None
                    committed.append((target, int(prow['plan_count']), prog, prow['engine'], prow, sess_esid))

                if committed:
                    committed.sort(key=lambda item: item[0])
                    notice_key = _plan_notice_key([(t, pc) for t, pc, _, _, _, _ in committed])
                    planned_entries = [(t, prog, eng, pc + 1) for t, pc, prog, eng, _, _ in committed]
                    held_entries = [(t, held_engine.get(t, 'unknown'), held_map[t]) for t in sorted(held_map)]
                    for t, pc, _, eng, prow_snap, sess_esid in committed:
                        _sync_neon_purge_native_id(tx, prow_snap, eng, sess_esid)
                        tx.execute(
                            "UPDATE purges SET state='planned', planned_at=?, "
                            "plan_count=plan_count+1, plan_notice_key=?, ended_at=NULL, why=NULL "
                            "WHERE target=? AND state IN ('pending', 'withdrawn')",
                            (now_iso, notice_key, t),
                        )
                    body = _format_plan_notice_body(planned_entries, held_entries, actor=caller_id)
                    if caller_id == 'job:oc-history-sweep':
                        mail.send(
                            kind='notice',
                            to='role:inbox',
                            key=notice_key,
                            body=body,
                            delivery='steer',
                            wake='now',
                            attested_actor=True,
                            act='notice',
                            env=env,
                            tx=tx,
                        )
                    else:
                        mail.send(
                            kind='notice',
                            to='role:inbox',
                            key=notice_key,
                            body=body,
                            delivery='steer',
                            wake='now',
                            attested_actor=False,
                            env=env,
                            tx=tx,
                        )
                    result['notice_key'] = notice_key
                    result['planned'] = [
                        {'target': t, 'program': prog, 'engine': eng, 'plan_count': pc + 1}
                        for t, pc, prog, eng, _, _ in committed
                    ]

        result['held'] = sorted(held_map.items())
        return result


# ------------------------------------------------------------------ Explicit CLI purge acts (§3.9.4, §3.9.5)


def _explicit_purge_states(engine):
    states = ('pending', 'planned', 'withdrawn', 'plan_returned')
    return states if engine == 'antigravity' else (*states, 'restored')


# @beacon[
#   id=history-trim@assess_purge,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Read-only keyed purge assessment through the F2 owner's native observations and shared nine-fact clauses. Resolve identity from Room, forward explicit source/waiver options, and report unperformed stop/capture/publication/reconciliation work without writes; apply keeps its real lock-time transactional recheck.,
# ]
def assess_purge(
    target, *, con=None, settings=None, sources=None, exports=None, room=None, store=None,
    opencode=None, antigravity_root=None, proc_root=None, claude_sessions_dir=None,
    tmp_root=None, boot_id_path=None, cgroup_root=None, paths=None, transcript_path=None,
    no_transcript=False, now=None,
):
    """Observe the existing explicit-purge request without performing any of its effects."""
    settings = oc_history_settings.load() if settings is None else settings
    norm_target = _normalize_target(target)
    foreign = _parse_foreign_target(norm_target)
    actions = []
    result = {
        'ok': True, 'dry_run': True, 'target': norm_target, 'engine': None,
        'outcome': 'assessed', 'required_actions': actions, 'failures': [],
    }
    try:
        with ExitStack() as stack:
            reading = room
            if reading is None:
                from engine.room import Room
                reading = Room.over(store) if store is not None else Room.open()
                if store is None:
                    stack.callback(reading.store.close)
            if con is None:
                con = history.open_archive(settings.archive_path, readonly=True)
                if con is not None:
                    stack.callback(con.close)
            sources = sources or history.Sources(opencode=opencode, room=reading)
            exports = exports or history.ExportIndex(settings)
            p_ans = reading.purge(norm_target)
            if isinstance(p_ans, dict) and p_ans.get('ok') is True:
                prow = p_ans['data']
                result['engine'] = prow['engine']
                if prow['state'] == 'deleting':
                    # Recovery is its existing owner act, never a pretend new
                    # nine-fact approval and never executed by this reader.
                    actions.append({'action': 'recover_deleting', 'target': norm_target})
                    return result
                if foreign is None and prow['state'] == 'purged':
                    raise PurgeHold('already_purged')
            elif _room_error_code(p_ans) != 'not_found':
                raise PurgeHold('room_unreadable:purge')
            if foreign is not None:
                engine, native_id = foreign
                result['engine'] = engine
                observed = _execute_foreign_purge(
                    norm_target, engine, native_id, caller=None, con=con, settings=settings,
                    sources=sources, exports=exports, room=reading, store=None,
                    opencode=opencode, antigravity_root=antigravity_root, proc_root=proc_root,
                    claude_sessions_dir=claude_sessions_dir, tmp_root=tmp_root,
                    boot_id_path=boot_id_path, explicit_paths=paths,
                    explicit_transcript_path=transcript_path, now_iso=_utc_iso(now),
                    required_actions=actions,
                )
            else:
                session_ans = reading.session(norm_target, live=False)
                if _room_error_code(session_ans) == 'not_found' and _room_error_code(p_ans) == 'not_found':
                    raise PurgeHold('purge_row_not_found')
                facts = _read_trim_facts(reading, norm_target)
                result['engine'] = facts['engine']
                if facts.get('live_state') == 'running':
                    actions.append({'action': 'stop_session', 'target': norm_target})
                    if _room_error_code(p_ans) == 'not_found':
                        actions.append({'action': 'insert_pending', 'target': norm_target})
                    # Stop outcomes are not observed yet. Do not synthesize
                    # stopped, seat, drain or Mail facts in order to predict them.
                    actions.append({'action': 'reassess_after_stop', 'target': norm_target})
                    return result
                observed = _execute_rowed_purge(
                    norm_target, expected_states=_explicit_purge_states(facts['engine']),
                    automatic=False, caller=None, con=con, settings=settings, sources=sources,
                    exports=exports, room=reading, store=None, opencode=opencode,
                    antigravity_root=antigravity_root, proc_root=proc_root,
                    claude_sessions_dir=claude_sessions_dir, tmp_root=tmp_root,
                    boot_id_path=boot_id_path, cgroup_root=cgroup_root, explicit_paths=paths,
                    explicit_transcript_path=transcript_path, no_transcript=no_transcript,
                    now_iso=_utc_iso(now), required_actions=actions,
                )
            result.update(observed)
    except PurgeHold as hold:
        result.update(ok=False, outcome='held', reason=hold.reason)
        if hold.reason.startswith(('room_unreadable:', 'trim_facts_unavailable:')):
            result['failures'].append({'source': 'room', 'reason': hold.reason})
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        reason = f'{type(error).__name__}: {error}'
        result.update(ok=False, outcome='held', reason=reason)
        result['failures'].append({'source': 'assessment', 'reason': reason})
    return result


# @beacon[
#   id=history-trim@purge_one,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=Explicit purge retains caller attestation, the stop door carrying history_trim.purge_one provenance and pending insertion before execution. Native observation and F2 clauses are shared with assess_purge; apply alone prepares real capture/original facts and rechecks the shared predicate in the deleting transaction under its existing locks.,
# ]
def purge_one(
    target,
    *,
    con=None,
    settings=None,
    sources=None,
    exports=None,
    room=None,
    store=None,
    opencode=None,
    antigravity_root=None,
    proc_root=None,
    claude_sessions_dir=None,
    tmp_root=None,
    boot_id_path=None,
    cgroup_root=None,
    paths=None,
    transcript_path=None,
    no_transcript=False,
    caller=None,
    env=None,
    require_caller=False,
    now=None,
    _lock_held=False,
):
    """Explicitly purge one rowed or foreign:* target under non-blocking history_lock."""
    settings = oc_history_settings.load() if settings is None else settings
    sources = sources or history.Sources(opencode=opencode)
    exports = exports or history.ExportIndex(settings)
    norm_target = _normalize_target(target)
    foreign = _parse_foreign_target(norm_target)
    now_iso = _utc_iso(now)

    with ExitStack() as stack:
        engine_store, reading = _open_store_and_room(stack, room=room, store=store)
        engine_store = _ensure_store(stack, engine_store, room=reading)
        if require_caller:
            caller_id = _attested_session_caller(engine_store, caller=caller, env=env)
        else:
            caller_id = caller or 'operator'

        if not _lock_held:
            stack.enter_context(history.history_lock(settings, 'purge', blocking=False))
        if con is None:
            history.seed_missing(settings)
            con = history.open_archive(settings.archive_path)
            stack.callback(con.close)

        try:
            if foreign is not None:
                f_engine, f_native_id = foreign
                res = _execute_foreign_purge(
                    norm_target,
                    f_engine,
                    f_native_id,
                    caller=caller_id,
                    con=con,
                    settings=settings,
                    sources=sources,
                    exports=exports,
                    room=reading,
                    store=engine_store,
                    opencode=opencode,
                    antigravity_root=antigravity_root,
                    proc_root=proc_root,
                    claude_sessions_dir=claude_sessions_dir,
                    tmp_root=tmp_root,
                    boot_id_path=boot_id_path,
                    explicit_paths=paths,
                    explicit_transcript_path=transcript_path,
                    now_iso=now_iso,
                )
                return {'ok': True, **res}

            # Explicit deletion is the person's act, not a retention-age decision.
            session_ans = reading.session(norm_target, live=False)
            if session_ans.get('ok'):
                row = session_ans['data']
                if row['live_state'] == 'running':
                    import oc_backend
                    import oc_seat
                    try:
                        oc_seat.stop_session(norm_target, store=engine_store, room=reading, env=env,
                                             attested_actor=False, entry_point="history_trim.purge_one")
                    except oc_backend.SeatError as error:
                        return {'ok': False, 'target': norm_target, 'outcome': 'held',
                                'reason': f'stop_refused:{error.code}'}
                with engine_store.write('purge') as tx:
                    tx.execute(
                        "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                        "VALUES (?, ?, ?, 'pending', 0) ON CONFLICT(target) DO NOTHING",
                        (norm_target, row['engine'], row.get('engine_session_id')),
                    )
            p_ans = reading.purge(norm_target)
            if not isinstance(p_ans, dict) or p_ans.get('ok') is not True:
                if _room_error_code(p_ans) == 'not_found':
                    return {'ok': False, 'target': norm_target, 'outcome': 'held', 'reason': 'purge_row_not_found'}
                return {'ok': False, 'target': norm_target, 'outcome': 'held', 'reason': _room_error_text(p_ans)}
            prow = p_ans['data']
            if prow['state'] == 'purged':
                return {'ok': False, 'target': norm_target, 'outcome': 'held', 'reason': 'already_purged'}
            if prow['state'] == 'deleting':
                rec = _recover_deleting_rowed(
                    prow,
                    con=con,
                    settings=settings,
                    sources=sources,
                    room=reading,
                    store=engine_store,
                    opencode=opencode,
                    antigravity_root=antigravity_root,
                    proc_root=proc_root,
                    claude_sessions_dir=claude_sessions_dir,
                    tmp_root=tmp_root,
                    boot_id_path=boot_id_path,
                    cgroup_root=cgroup_root,
                    now_iso=now_iso,
                )
                return {'ok': True, **rec}

            allowed = _explicit_purge_states(prow['engine'])
            res = _execute_rowed_purge(
                norm_target,
                expected_states=allowed,
                automatic=False,
                caller=caller_id,
                con=con,
                settings=settings,
                sources=sources,
                exports=exports,
                room=reading,
                store=engine_store,
                opencode=opencode,
                antigravity_root=antigravity_root,
                proc_root=proc_root,
                claude_sessions_dir=claude_sessions_dir,
                tmp_root=tmp_root,
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
                explicit_paths=paths,
                explicit_transcript_path=transcript_path,
                no_transcript=no_transcript,
                now_iso=now_iso,
            )
            return {'ok': True, **res}
        except PurgeHold as hold:
            return {'ok': False, 'target': norm_target, 'outcome': 'held', 'reason': hold.reason}


def purge_batch(targets_or_file, **kwargs):
    """Run explicit purge_one on each target independently under the unified history_lock (§3.9.4)."""
    settings = oc_history_settings.load() if kwargs.get('settings') is None else kwargs['settings']
    if isinstance(targets_or_file, (str, Path)):
        raw_lines = Path(targets_or_file).read_text(encoding='utf-8').splitlines()
        targets = [line.strip() for line in raw_lines if line.strip() and not line.strip().startswith('#')]
    else:
        targets = [str(item).strip() for item in targets_or_file if str(item).strip()]
    results = []
    with history.history_lock(settings, 'purge', blocking=False):
        for item in targets:
            # Support optional "<target> <path>" or plain "<target>" lines in batch files.
            parts = item.split(None, 1)
            tgt = parts[0]
            call_kwargs = dict(kwargs)
            call_kwargs['settings'] = settings
            call_kwargs['_lock_held'] = True
            if len(parts) == 2 and not call_kwargs.get('paths'):
                call_kwargs['paths'] = [parts[1].strip()]
            results.append(purge_one(tgt, **call_kwargs))
    return {
        'ok': all(r.get('ok') for r in results),
        'results': results,
        'purged': [r['target'] for r in results if r.get('ok')],
        'held': [{'target': r['target'], 'reason': r.get('reason')} for r in results if not r.get('ok')],
    }


def replan_purge(target, *, settings=None, room=None, store=None, caller=None, env=None,
                 require_caller=False, _lock_held=False):
    """Reset one sticky plan_returned row back to pending under history_lock (§3.9.4)."""
    settings = oc_history_settings.load() if settings is None else settings
    norm_target = _normalize_target(target)
    with ExitStack() as stack:
        engine_store, reading = _open_store_and_room(stack, room=room, store=store)
        engine_store = _ensure_store(stack, engine_store, room=reading)
        if require_caller:
            _attested_session_caller(engine_store, caller=caller, env=env)
        if not _lock_held:
            stack.enter_context(history.history_lock(settings, 'replan', blocking=False))
        with engine_store.write('purge') as tx:
            p_ans = reading.purge(norm_target, tx=tx)
            if not isinstance(p_ans, dict) or p_ans.get('ok') is not True:
                return {'ok': False, 'target': norm_target, 'reason': 'purge_row_not_found'}
            state = p_ans['data']['state']
            if state != 'plan_returned':
                return {'ok': False, 'target': norm_target, 'reason': f'not_plan_returned:{state}'}
            tx.execute(
                "UPDATE purges SET state='pending', plan_notice_key=NULL, ended_at=NULL, why=NULL "
                "WHERE target=? AND state='plan_returned'",
                (norm_target,),
            )
    return {'ok': True, 'target': norm_target, 'state': 'pending'}


def list_purges(*, room=None, store=None):
    """Read-only display over Room.purges_active (zero folder scan, §3.9.4)."""
    with ExitStack() as stack:
        _, reading = _open_store_and_room(stack, room=room, store=store)
        rows = _page_active_rowed_purges(reading)
        items = []
        for row in rows:
            target = row['target']
            state = row['state']
            hold_reason = row.get('why')
            if state in ('pending', 'withdrawn'):
                hold_reason, _ = _eval_planning_predicate(reading, target)
            elif state == 'planned':
                pkey = row.get('plan_notice_key')
                if pkey:
                    m_ans = reading.message_by_key(pkey)
                    mstate = m_ans['data']['state'] if (isinstance(m_ans, dict) and m_ans.get('ok') is True) else 'not_found'
                    hold_reason = None if mstate == 'passed' else f'plan_notice:{mstate}'
            items.append({
                'target': target,
                'engine': row['engine'],
                'engine_session_id': row.get('engine_session_id'),
                'state': state,
                'plan_count': row['plan_count'],
                'plan_notice_key': row.get('plan_notice_key'),
                'holding_fact': hold_reason,
            })
        return {'ok': True, 'items': items}


def list_foreign(engine, *, sources=None, room=None, store=None, opencode=None, antigravity_root=None):
    """Pure read-only display of unowned engine items against Room; writes NOTHING to purges (§3.9.5)."""
    if engine not in ('claude', 'opencode', 'antigravity'):
        raise ValueError(f'engine must be claude, opencode, or antigravity, got {engine!r}')
    with ExitStack() as stack:
        _, reading = _open_store_and_room(stack, room=room, store=store)
        items = []
        if engine == 'claude':
            src = sources or history.Sources()
            for key, tr in sorted(src.transcripts().items()):
                if tr.parent_key is not None:
                    continue
                sid = 'cc-' + tr.native_uuid
                s_ans = reading.session(sid, live=False)
                if isinstance(s_ans, dict) and s_ans.get('ok') is True:
                    continue
                if _room_error_code(s_ans) != 'not_found':
                    raise RuntimeError('Room.session refused: ' + _room_error_text(s_ans))
                items.append({
                    'target': f'foreign:claude:{tr.native_uuid}',
                    'engine': 'claude',
                    'native_id': tr.native_uuid,
                    'path': str(tr.path),
                })
        elif engine == 'opencode':
            client = _opencode_client(opencode, sources)
            for info in client.oc_sessions():
                sid = info.get('id')
                if not isinstance(sid, str) or not sid:
                    continue
                s_ans = reading.session(sid, live=False)
                if isinstance(s_ans, dict) and s_ans.get('ok') is True:
                    continue
                if _room_error_code(s_ans) != 'not_found':
                    raise RuntimeError('Room.session refused: ' + _room_error_text(s_ans))
                items.append({
                    'target': f'foreign:opencode:{sid}',
                    'engine': 'opencode',
                    'native_id': sid,
                    'parent_id': info.get('parentID'),
                })
        elif engine == 'antigravity':
            root = Path(antigravity_root) if antigravity_root is not None else ANTIGRAVITY_ROOT
            cids = set()
            index_db = root / 'conversation_summaries.db'
            if index_db.is_file():
                idx_con = sqlite3.connect(index_db.resolve().as_uri() + '?mode=ro', uri=True)
                idx_con.row_factory = sqlite3.Row
                try:
                    for row in idx_con.execute('SELECT conversation_id FROM conversation_summaries'):
                        if isinstance(row['conversation_id'], str) and row['conversation_id']:
                            cids.add(row['conversation_id'])
                except sqlite3.OperationalError:
                    pass
                finally:
                    idx_con.close()
            for folder, strip_ext in (('conversations', '.db'), ('brain', None)):
                d = root / folder
                if d.is_dir():
                    for entry in d.iterdir():
                        name = entry.name[:-len(strip_ext)] if (strip_ext and entry.name.endswith(strip_ext)) else (
                            None if strip_ext else entry.name
                        )
                        if not name:
                            continue
                        try:
                            if str(uuid.UUID(name)) == name:
                                cids.add(name)
                        except ValueError:
                            continue
            for cid in sorted(cids):
                own_ans = reading.sessions_by_engine_session_id(cid)
                if not isinstance(own_ans, dict) or own_ans.get('ok') is not True:
                    raise RuntimeError('Room.sessions_by_engine_session_id refused: ' + _room_error_text(own_ans))
                if any(r.get('engine') == 'antigravity' for r in own_ans.get('items', ())):
                    continue
                # Hide already-purged Antigravity entries whose native files are absent (§3.9.5).
                _, present_members = _neon_closure_members([cid], antigravity_root=root, run_dir=None)
                if not present_members:
                    p_ans = reading.purge(f'foreign:antigravity:{cid}')
                    pn_ans = reading.purges_by_native('antigravity', cid)
                    is_purged = (
                        (isinstance(p_ans, dict) and p_ans.get('ok') is True and p_ans['data']['state'] == 'purged')
                        or (isinstance(pn_ans, dict) and pn_ans.get('ok') is True
                            and any(r['state'] == 'purged' for r in pn_ans.get('items', ())))
                    )
                    if is_purged:
                        continue
                items.append({
                    'target': f'foreign:antigravity:{cid}',
                    'engine': 'antigravity',
                    'native_id': cid,
                    'present_members': present_members,
                })
        return {'ok': True, 'engine': engine, 'items': items}


# ------------------------------------------------------------------ run / trim_one doors


# @beacon[
#   id=history-trim@run,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=Keyed trim previews the shared F2 assessment or applies purge_one. Unkeyed dry-run inventory remains on plan; the unkeyed live run remains on sweep_purges.,
# ]
def run(con=None, settings=None, *, sources=None, host=None, dry_run=False, print_report=True,
        programs=None, automatic=False, key=None, room=None, store=None, exports=None, verified=None,
        opencode_sessions=None, opencode=None, antigravity_root=None, proc_root=None,
        claude_sessions_dir=None, tmp_root=None, boot_id_path=None, cgroup_root=None,
        caller=None, env=None, require_caller=False):
    """Use the keyed F2 assessment; preserve unkeyed legacy inventory and live F2 sweep."""
    if dry_run and key is not None:
        return trim_one(
            key, con=con, settings=settings, sources=sources, dry_run=True, print_report=print_report,
            room=room, store=store, exports=exports, opencode=opencode,
            antigravity_root=antigravity_root, proc_root=proc_root,
            claude_sessions_dir=claude_sessions_dir, tmp_root=tmp_root,
            boot_id_path=boot_id_path, cgroup_root=cgroup_root,
        )
    if not dry_run:
        if key is not None:
            res = purge_one(
                key, con=con, settings=settings, sources=sources, exports=exports,
                room=room, store=store, opencode=opencode, antigravity_root=antigravity_root,
                proc_root=proc_root, claude_sessions_dir=claude_sessions_dir, tmp_root=tmp_root,
                boot_id_path=boot_id_path, cgroup_root=cgroup_root,
                caller=caller, env=env, require_caller=require_caller,
            )
            return {
                'plan': None, 'dry_run': False,
                'deleted': [res['target']] if res.get('ok') else [],
                'skipped': [] if res.get('ok') else [{'target': res['target'], 'reason': res.get('reason')}],
                'pending': [], 'waiting': [], 'failures': [],
                'originals': [res['archive_path']] if res.get('archive_path') else [],
                'exports': {'exported': [], 'failures': []},
                'purge': res,
            }
        sweep_res = sweep_purges(
            con=con, settings=settings, sources=sources, exports=exports,
            room=room, store=store, opencode=opencode, antigravity_root=antigravity_root,
            proc_root=proc_root, claude_sessions_dir=claude_sessions_dir, tmp_root=tmp_root,
            boot_id_path=boot_id_path, cgroup_root=cgroup_root,
            caller=caller, env=env, require_caller=require_caller,
        )
        return {
            'plan': None, 'dry_run': False,
            'deleted': [p['target'] for p in sweep_res['purged']] + [r['target'] for r in sweep_res['recovered']],
            'skipped': sweep_res['withdrawn'] + sweep_res['plan_returned'],
            'pending': sweep_res['planned'],
            'waiting': sweep_res['held'],
            'failures': sweep_res['failures'],
            'originals': [p['archive_path'] for p in sweep_res['purged'] if p.get('archive_path')],
            'exports': {'exported': [], 'failures': []},
            'purge': sweep_res,
        }
    settings = settings or oc_history_settings.load()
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
#   comment=One-key compatibility door keeps its report envelope while dry runs use assess_purge with the same path/transcript/waiver options as purge_one; it never delegates a key to the legacy archive planner.,
# ]
def trim_one(key, *, con=None, settings=None, sources=None, host=None, dry_run=False,
             print_report=True, room=None, store=None, exports=None, verified=None,
             opencode_sessions=None, opencode=None, antigravity_root=None, proc_root=None,
             claude_sessions_dir=None, tmp_root=None, boot_id_path=None, cgroup_root=None,
             paths=None, transcript_path=None, no_transcript=False, caller=None, env=None,
             require_caller=False):
    """Preview or apply one F2 request, retaining the one-key trim report envelope."""
    if not dry_run:
        res = purge_one(
            key, con=con, settings=settings, sources=sources, exports=exports,
            room=room, store=store, opencode=opencode, antigravity_root=antigravity_root,
            proc_root=proc_root, claude_sessions_dir=claude_sessions_dir, tmp_root=tmp_root,
            boot_id_path=boot_id_path, cgroup_root=cgroup_root,
            paths=paths, transcript_path=transcript_path, no_transcript=no_transcript,
            caller=caller, env=env, require_caller=require_caller,
        )
        return {
            'key': key, 'plan': None, 'dry_run': False,
            'deleted': [res['target']] if res.get('ok') else [],
            'skipped': [] if res.get('ok') else [{'target': res['target'], 'reason': res.get('reason')}],
            'pending': [], 'waiting': [], 'failures': [],
            'originals': [res['archive_path']] if res.get('archive_path') else [],
            'exports': {'exported': [], 'failures': []},
            'purge': res,
        }
    assessment = assess_purge(
        key, con=con, settings=settings, sources=sources, exports=exports, room=room, store=store,
        opencode=opencode, antigravity_root=antigravity_root, proc_root=proc_root,
        claude_sessions_dir=claude_sessions_dir, tmp_root=tmp_root, boot_id_path=boot_id_path,
        cgroup_root=cgroup_root, paths=paths, transcript_path=transcript_path,
        no_transcript=no_transcript,
    )
    if print_report:
        print(history.compact(assessment))
    return {
        'key': key, 'plan': None, 'dry_run': True, 'deleted': [], 'skipped': [], 'pending': [],
        'waiting': [], 'failures': assessment['failures'], 'originals': [],
        'exports': {'exported': [], 'failures': []}, 'purge': assessment,
    }


# ------------------------------------------------------------------ Restore primitives & post-C7 wiring (§3.9.6)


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
    if not verified_keys or con is None:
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


def _commit_purge_restored(store, targets, *, caller, now_iso):
    """Transition purged -> restored in engine.sqlite3 purges (Claude/OpenCode ONLY, §3.9.6)."""
    if store is None or not targets:
        return []
    updated = []
    with store.write('purge') as tx:
        for tgt in targets:
            cur = tx.execute(
                "UPDATE purges SET state='restored', restored_at=?, restored_by=? "
                "WHERE target=? AND state='purged' AND engine IN ('claude', 'opencode')",
                (now_iso, caller, tgt),
            )
            if cur.rowcount == 1:
                updated.append(tgt)
    return updated


def _lookup_purge_row_for_restore(room, target_id):
    if room is None or not hasattr(room, 'purge'):
        return None
    try:
        ans = room.purge(target_id)
    except Exception:
        return None
    if isinstance(ans, dict) and ans.get('ok') is True and isinstance(ans.get('data'), dict):
        return ans['data']
    return None


# @beacon[
#   id=history-trim@restore_purged,
#   slice_labels=opc-history,opc-stores,opc-trim,
#   kind=ast,
#   comment=Post-C7 F2 and pre-cutover restore entry point (§3.9.6): attests I-3 caller when required, takes non-blocking history_lock, refuses purge_not_purged on non-purged rows for every engine, commits purges(state='restored', restored_at, restored_by) for post-C7 Claude/OpenCode rows, dispatches purged Neon rows with an existing pre-cutover Neon original archive to files-only _restore_antigravity_flow while leaving purges.state='purged', and otherwise refuses antigravity_not_archived with oc.sh search guidance for reduced History.,
# ]
def restore_purged(
    key,
    *,
    con=None,
    settings=None,
    sources=None,
    host=None,
    room=None,
    store=None,
    import_session=None,
    antigravity_root=None,
    caller=None,
    env=None,
    require_caller=False,
    now=None,
):
    """Restore archived originals; direct purge-only Neon callers to search reduced History."""
    settings = settings or oc_history_settings.load()
    sources = sources or history.Sources()
    result = {'key': key, 'conversations': [], 'history_cleared': [],
              'purges_restored': [], 'exports': {'exported': [], 'failures': []}}
    now_iso = _utc_iso(now)

    if isinstance(key, str) and key.startswith('antigravity-native:'):
        result['conversations'].append({
            'key': key, 'backend': 'antigravity-native', 'outcome': 'refused', 'original': None,
            'code': 'antigravity_native_restore_removed',
            'detail': ('antigravity_native_restore_removed: host-assisted antigravity-native restore '
                       'was removed with the host native tombstone; old antigravity-native archives '
                       'remain readable offline through oc_history.read_original'),
            'differences': [], 'not_imported': []})
        return _log_restore(result, settings)

    with ExitStack() as stack:
        engine_store = store if _writable_store(store) else None
        if engine_store is None and room is not None:
            candidate = getattr(room, 'store', None)
            if _writable_store(candidate):
                engine_store = candidate
        reading = room
        if reading is None and engine_store is not None:
            from engine.room import Room
            reading = Room.over(engine_store)

        if require_caller:
            engine_store = _ensure_store(stack, engine_store, room=reading)
            if reading is None:
                from engine.room import Room
                reading = Room.over(engine_store)
            caller_id = _attested_session_caller(engine_store, caller=caller, env=env)
        else:
            caller_id = caller or 'operator'

        stack.enter_context(history.history_lock(settings, 'restore', blocking=False))

        owned = con is None
        if owned:
            history.seed_missing(settings)
            con = history.open_archive(settings.archive_path)
            stack.callback(con.close)

        # Check F2 purges row first if target resolves to one in Room.
        norm_target = _normalize_target(key)
        purge_row = _lookup_purge_row_for_restore(reading, norm_target)
        if purge_row is not None:
            eng = purge_row['engine']
            if purge_row['state'] != 'purged':
                result['conversations'].append({
                    'key': f'{eng}:{norm_target}',
                    'backend': eng,
                    'outcome': 'refused',
                    'original': purge_row.get('archive_path'),
                    'code': f"purge_not_purged:{purge_row['state']}",
                    'detail': f"purge row {norm_target} is in state {purge_row['state']!r}, not 'purged'",
                    'differences': [],
                    'not_imported': [],
                })
                return _log_restore(result, settings)
            if eng == 'antigravity':
                hist_key = f"antigravity:{purge_row['target']}"
                hist_row = con.execute('SELECT * FROM sessions WHERE key=?', (hist_key,)).fetchone()
                if hist_row is not None:
                    hist_row = dict(hist_row)
                    orig_path = history.original_path(settings, hist_row)
                    if orig_path.exists():
                        return _restore_antigravity_flow(
                            con, settings, sources, host, result, hist_row, reading, antigravity_root, _lock_held=True,
                        )
                result['conversations'].append({
                    'key': hist_key,
                    'backend': 'antigravity',
                    'outcome': 'refused',
                    'original': None,
                    'code': 'antigravity_not_archived',
                    'detail': ('antigravity_not_archived: Antigravity is purge-only and post-cutover '
                               'sessions are not archived as raw bytes; read the reduced History with '
                               'oc.sh search'),
                    'differences': [],
                    'not_imported': [],
                })
                return _log_restore(result, settings)
            if not purge_row.get('archive_path'):
                result['conversations'].append({
                    'key': f'{eng}:{norm_target}',
                    'backend': eng,
                    'outcome': 'refused',
                    'original': None,
                    'code': 'archive_not_recorded',
                    'detail': f'purge row {norm_target} has no recorded archive_path',
                    'differences': [],
                    'not_imported': [],
                })
                return _log_restore(result, settings)
            engine_store = _ensure_store(stack, engine_store, room=reading)
            return _restore_from_f2_purge(
                purge_row,
                con=con,
                settings=settings,
                sources=sources,
                host=host,
                room=reading,
                store=engine_store,
                import_session=import_session,
                caller_id=caller_id,
                now_iso=now_iso,
                result=result,
            )

        # Pre-cutover original restore path (no F2 purges row)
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
            return _restore_claude_flow(con, settings, sources, host, result, row, _lock_held=True)
        if backend == 'opencode':
            return _restore_opencode_flow(con, settings, sources, result, row, import_session, _lock_held=True)
        if backend == 'antigravity':
            return _restore_antigravity_flow(con, settings, sources, host, result, row, room, antigravity_root, _lock_held=True)
        result['conversations'].append(_failed_item(key, backend, 'unsupported archived backend: ' + str(backend)))
        return _log_restore(result, settings)


def _restore_from_f2_purge(
    purge_row,
    *,
    con,
    settings,
    sources,
    host,
    room,
    store,
    import_session,
    caller_id,
    now_iso,
    result,
):
    """Restore an archived F2 Claude or OpenCode purge row and commit purges.state='restored'."""
    target = purge_row['target']
    eng = purge_row['engine']
    apath = Path(purge_row['archive_path'])
    try:
        original, _ = _verify_archive_file(apath, purge_row.get('archive_sha256'))
    except PurgeHold as hold:
        item = _restore_item({'key': f'{eng}:{target}', 'backend': eng}, apath)
        item['detail'] = hold.reason
        result['conversations'].append(item)
        return _log_restore(result, settings)

    if eng == 'claude':
        item = _restore_item({'key': f'claude:{target}', 'backend': 'claude'}, apath)
        result['conversations'].append(item)
        keys = list(original['manifest']['witnesses'])
        with history.history_session_locks(settings, keys, 'restore', blocking=False):
            try:
                verified_keys = _restore_claude_original(original, sources, host, item)
            except Exception as error:
                item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
                verified_keys = []
            if item['outcome'] in ('restored', 'already-restored'):
                result['purges_restored'] = _commit_purge_restored(
                    store, [target], caller=caller_id, now_iso=now_iso,
                )
                if con is not None and con.execute('SELECT 1 FROM sessions WHERE key=?', (f'claude:{target}',)).fetchone():
                    _commit_restored(con, settings, result, verified_keys, owns_children=True)
        return _log_restore(result, settings)

    if eng == 'opencode':
        # Resolve every member strictly from its durably recorded (archive_path, archive_sha256) binding in members_json.
        try:
            bindings = _parse_opencode_member_bindings(purge_row.get('members_json'))
        except PurgeHold as hold:
            item = _restore_item({'key': f'opencode:{target}', 'backend': 'opencode'}, apath)
            item['detail'] = hold.reason
            result['conversations'].append(item)
            return _log_restore(result, settings)
        prepared = []
        root_native = purge_row.get('engine_session_id') or target
        for entry in reversed(bindings):
            mid = entry['id']
            m_path = Path(entry['archive_path'])
            m_sha = entry['archive_sha256']
            try:
                m_orig, _ = _verify_archive_file(m_path, m_sha)
            except PurgeHold as hold:
                item = _restore_item({'key': f'opencode:{mid}', 'backend': 'opencode'}, m_path)
                item['detail'] = hold.reason
                result['conversations'].append(item)
                return _log_restore(result, settings)
            if mid == target or mid == root_native:
                m_prow = purge_row
            else:
                m_prow = _lookup_purge_row_for_restore(room, mid)
            purge_target = (
                m_prow['target']
                if (m_prow is not None and m_prow.get('state') == 'purged')
                else None
            )
            prepared.append((mid, m_path, m_orig, purge_target))

        # Re-sort parents-first using parentID inside session.json so parents ALWAYS import before children.
        by_mid = {mid: item for mid, *item in prepared}
        ordered_mids = []
        visiting = set()

        def place(mid):
            if mid in ordered_mids or mid in visiting:
                return
            visiting.add(mid)
            parent_id = by_mid[mid][1]['info'].get('parentID')
            if isinstance(parent_id, str) and parent_id in by_mid:
                place(parent_id)
            visiting.remove(mid)
            ordered_mids.append(mid)

        for mid in [m for m, _, _, _ in prepared]:
            place(mid)

        keys = [f'opencode:{mid}' for mid in ordered_mids]
        with history.history_session_locks(settings, keys, 'restore', blocking=False):
            verified_keys = []
            restored_targets = []
            all_ok = True
            for mid in ordered_mids:
                m_path, m_orig, purge_target = by_mid[mid]
                item = _restore_item({'key': f'opencode:{mid}', 'backend': 'opencode'}, m_path)
                result['conversations'].append(item)
                try:
                    verified_keys.extend(_restore_opencode_original(
                        m_orig, sources, item, import_session=import_session,
                    ))
                except Exception as error:
                    item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
                if item['outcome'] not in ('restored', 'already-restored'):
                    all_ok = False
                    break
                if purge_target is not None:
                    restored_targets.append(purge_target)
            if all_ok:
                result['purges_restored'] = _commit_purge_restored(
                    store, restored_targets, caller=caller_id, now_iso=now_iso,
                )
            existing_hist_keys = [
                k for k in verified_keys
                if con is not None and con.execute('SELECT 1 FROM sessions WHERE key=?', (k,)).fetchone()
            ]
            if existing_hist_keys:
                _commit_restored(con, settings, result, existing_hist_keys, owns_children=False)
        return _log_restore(result, settings)

    result['conversations'].append(_failed_item(f'{eng}:{target}', eng, 'unsupported engine: ' + str(eng)))
    return _log_restore(result, settings)


# @beacon[
#   id=history-trim@restore,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Restore door delegating to restore_purged: handles post-C7 F2 purges (purged->restored on Claude/OpenCode, antigravity_not_archived on Neon) and pre-cutover concrete originals (Claude, OpenCode, and files-only pre-cutover Antigravity) under non-blocking history_lock.,
# ]
def restore(key, *, con=None, settings=None, sources=None, host=None, room=None, store=None,
            import_session=None, antigravity_root=None, caller=None, env=None,
            require_caller=False, now=None):
    """Restore one conversation by archive key or session target."""
    return restore_purged(
        key,
        con=con,
        settings=settings,
        sources=sources,
        host=host,
        room=room,
        store=store,
        import_session=import_session,
        antigravity_root=antigravity_root,
        caller=caller,
        env=env,
        require_caller=require_caller,
        now=now,
    )


def _restore_claude_flow(con, settings, sources, host, result, row, *, _lock_held=False):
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
    with (nullcontext() if _lock_held else history.history_lock(settings, 'restore', blocking=False)):
        with history.history_session_locks(settings, keys, 'restore', blocking=False):
            try:
                verified_keys = _restore_claude_original(original, sources, host, item)
            except Exception as error:
                item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
                verified_keys = []
            _commit_restored(con, settings, result, verified_keys, owns_children=True)
    return _log_restore(result, settings)


def _restore_opencode_flow(con, settings, sources, result, row, import_session, *, _lock_held=False):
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
    with (nullcontext() if _lock_held else history.history_lock(settings, 'restore', blocking=False)):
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


def _restore_antigravity_flow(con, settings, sources, host, result, row, room, antigravity_root, *, _lock_held=False):
    key = row['key']
    path = history.original_path(settings, row)
    item = _restore_item(row, path)
    result['conversations'].append(item)
    if not path.exists():
        item.update(outcome='refused', code='antigravity_not_archived',
                    detail=('antigravity_not_archived: no original exists at ' + str(path)
                            + '; Antigravity is purge-only and post-cutover sessions are not '
                            'archived as raw bytes; read the reduced History with oc.sh search'))
        return _log_restore(result, settings)
    try:
        original = history.read_original(path)
    except Exception as error:
        item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
        if isinstance(error, history.OriginalUnusable):
            item['original_verdict'] = error.kind
        return _log_restore(result, settings)
    with (nullcontext() if _lock_held else history.history_lock(settings, 'restore', blocking=False)):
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
#   comment=Restore one Claude original files-only by no-replace links after prechecking every target; exact SHA-256 or transcript prefix growth is equal, Host.health is read only for run members, and the historical manual resume hint never claims an observed resumption or reinstates a host row,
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
    hint = (
        f"claude --resume {record['native_uuid']} from {record['cwd']}"
        if record['cwd']
        else f"claude --resume {record['native_uuid']}"
    )
    if original['run_folder']:
        item.update(outcome='restored' if written else 'already-restored',
                    detail='files are back; native resume hint from the historical record: ' + hint)
    else:
        item.update(outcome='restored' if written else 'already-restored', run_folder=False,
                    detail=('restored without its run folder (gone before it was trimmed): the transcript is back '
                            'with the historical manual resume hint ' + hint
                            + '; the launch prompt went with the run folder'))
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
#   comment=Restore a pre-cutover Antigravity original files-only when Room records the execution stopped. Preserve no-replace links, conditional host-path lookup and readable-not-resumable reporting; the purge state and legacy archive metadata stay unchanged.,
# ]
def _restore_antigravity_original(original, sources, host, item, *, room=None, antigravity_root=None):
    """Restore a pre-cutover Neon execution original's run and native files without replacing."""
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
        live_state = answer['data'].get('live_state')
    finally:
        if owned_room and room is not None:
            room.store.close()
    if live_state != 'stopped':
        item.update(outcome='held', code='session_open',
                    detail='Room.session does not show stopped; nothing written')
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
