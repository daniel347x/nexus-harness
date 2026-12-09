"""The pane's one background card projection and immutable, revisioned pages."""
import asyncio
from copy import deepcopy
from dataclasses import dataclass, replace
import logging
import os
from pathlib import Path
import re
import threading
import time
from types import MappingProxyType
import uuid

import oc_history_settings
import oc_seal_ledger
import pane_room
from engine.store import Store
from program_cards import GROUPS, QUIET_GRACE, core_of, group

PAUSE_FIELDS = ('since', 'by', 'via', 'why', 'underlying')   # the cards answer's pauses block (U03 2UPBBM §6.8)
_CARD_FILE = re.compile(r'[A-Z0-9]{6}\.json')
_UNMARKED = object()
_REMOTE_FS = frozenset({'9p', 'drvfs', 'cifs', 'fuse.drvfs'})
_fs_type_lock = threading.Lock()
_fs_type_cache: dict[int, str] = {}
_builder_ctx = threading.local()


def _file_stamp(path):
    """Cheap file change witness (mtime_ns, size, ino), or None when absent/unreadable."""
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def _is_remote_fs(path):
    """True when `path` lives on a slow network/9p mount (DrvFs /mnt/e) where per-file stat is costly."""
    try:
        dev = os.stat(path).st_dev
    except OSError:
        return False
    with _fs_type_lock:
        kind = _fs_type_cache.get(dev)
    if kind is None:
        kind = 'local'
        needle = f'{os.major(dev)}:{os.minor(dev)}'
        try:
            with open('/proc/self/mountinfo', encoding='utf-8') as f:
                for line in f:
                    parts = line.split(' - ', 1)
                    if len(parts) == 2 and parts[0].split()[2] == needle:
                        kind = parts[1].split()[0]
                        break
        except OSError:
            pass
        with _fs_type_lock:
            _fs_type_cache[dev] = kind
    return kind in _REMOTE_FS


def _cards_mark(cards):
    """Cheap change mark for a ProgramCards folder, or _UNMARKED for an in-memory stub."""
    folder = getattr(cards, 'folder', None)
    if folder is None:
        return _UNMARKED
    try:
        st = os.stat(folder)
    except FileNotFoundError:
        return ('missing', str(folder))
    except OSError:
        return _UNMARKED
    dir_stamp = (str(folder), st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
    # ProgramCards._save publishes via temp-file + os.replace, which updates dir_stamp on every write.
    # On 9p/DrvFs (/mnt/e), statting hundreds of card files costs ~2.8 s; dir_stamp alone costs ~4 ms.
    # On fast local filesystems (ext4/tmpfs, including tests that overwrite files in-place), include file stamps.
    if _is_remote_fs(folder):
        return dir_stamp
    files = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if _CARD_FILE.fullmatch(entry.name):
                    try:
                        est = entry.stat()
                        files.append((entry.name, est.st_mtime_ns, est.st_size, est.st_ino))
                    except OSError:
                        continue
    except OSError:
        return _UNMARKED
    files.sort()
    return (dir_stamp, tuple(files))


def _pins_mark(pins):
    """Cheap change mark for a SessionPins store, or _UNMARKED for an in-memory stub."""
    path = getattr(pins, 'path', None)
    if path is None:
        return _UNMARKED
    return (id(pins), str(path), _file_stamp(path))


def _evidence_rows_mark(evidence):
    """O(1) tuple-identity mark for UniverseEvidence's in-memory row snapshots, or _UNMARKED."""
    lock = getattr(evidence, 'lock', None)
    rows = getattr(evidence, '_rows', None)
    idle = getattr(evidence, '_idle', None)
    if lock is None or not isinstance(rows, dict) or not isinstance(idle, dict):
        return _UNMARKED
    if 'claude' not in rows or 'opencode' not in rows or 'claude' not in idle or 'opencode' not in idle:
        return _UNMARKED
    with lock:
        return (rows['claude'], rows['opencode'], idle['claude'], idle['opencode'])


def _same_rows_mark(a, b):
    if a is _UNMARKED or b is _UNMARKED or a is None or b is None:
        return False
    return all(x is y for x, y in zip(a, b))


def _is_default_fn(fn, module, qualname):
    return getattr(fn, '__module__', None) == module and getattr(fn, '__qualname__', None) == qualname


def _seals_ledger_stamp():
    try:
        path = Path(oc_history_settings.load().mark_path('seals'))
    except Exception:  # noqa: BLE001
        return _UNMARKED
    return (str(path), _file_stamp(path))


def _ledger_mark(evidence):
    ledger_fn = getattr(evidence, 'ledger', None)
    if _is_default_fn(ledger_fn, 'oc_seal_ledger', 'read'):
        return _seals_ledger_stamp()
    return _UNMARKED


def _queue_mark(queue):
    if queue is None:
        return None
    path = getattr(queue, 'path', None)
    if path is None or not _is_default_fn(getattr(type(queue), 'status', None), 'seal_queue', 'SealQueue.status'):
        return _UNMARKED
    return (id(queue), str(path), _file_stamp(path))


def _scan_as_of(scan):
    if scan is None:
        return None
    mutex = getattr(scan, '_mutex', None)
    last = getattr(scan, '_last', None)
    if (mutex is not None and isinstance(last, dict)
            and _is_default_fn(getattr(type(scan), 'status', None), 'seal_queue', 'SealScan.status')):
        with mutex:
            return last.get('as_of')
    return scan.status()['as_of']


def _scan_cores_ref(scan):
    """Cheap check of SealScan's current program list without deepcopying hundreds of rows."""
    if scan is None:
        return ()
    mutex = getattr(scan, '_mutex', None)
    last = getattr(scan, '_last', None)
    if (mutex is not None and isinstance(last, dict)
            and _is_default_fn(getattr(type(scan), 'status', None), 'seal_queue', 'SealScan.status')):
        with mutex:
            return last.get('programs') or ()
    return scan.status()['programs']


_seal_cache_lock = threading.Lock()
_seal_cache = {'mark': _UNMARKED, 'token': 0, 'sealed': None, 'reopened': None, 'queue': None, 'scan_as_of': None}


def seal_block(owner, *, default_queue=None, default_scan=None):
    """The ten-second answer's seal facts: every sealed program (the index), the reopened ones (Seal again),
    and the queue. Never a Workflowy read. Reuses cached projections when ledger, queue and scan marks stand."""
    queue = getattr(owner, 'seal_queue', None) or default_queue
    scan = getattr(owner, 'seal_scan', None) or default_scan
    ledger_mark = _seals_ledger_stamp() if _is_default_fn(oc_seal_ledger.latest, 'oc_seal_ledger', 'latest') else _UNMARKED
    q_mark = _queue_mark(queue)
    scan_as_of = _scan_as_of(scan)
    mark = (ledger_mark, q_mark, scan_as_of) if ledger_mark is not _UNMARKED and q_mark is not _UNMARKED else _UNMARKED
    if mark is not _UNMARKED:
        with _seal_cache_lock:
            if _seal_cache['mark'] == mark:
                if getattr(_builder_ctx, 'active', False):
                    return {'_cached_seals': True, 'token': _seal_cache['token'],
                            'sealed': _seal_cache['sealed'], 'reopened': _seal_cache['reopened'],
                            'queue': _seal_cache['queue'], 'scan_as_of': _seal_cache['scan_as_of']}
                q_copy = _plain(_seal_cache['queue'])
                if q_copy is not None and queue is not None:
                    q_copy['as_of'] = queue.clock()
                return {'sealed': _plain(_seal_cache['sealed']), 'reopened': list(_seal_cache['reopened']),
                        'queue': q_copy, 'scan_as_of': _seal_cache['scan_as_of']}
    latest = oc_seal_ledger.latest()
    sealed = {core: {key: entry.get(key) for key in ('sealed_at', 'seal', 'via')}
              | {'outcome': oc_seal_ledger.outcome(entry)}
              for core, entry in latest.items() if entry.get('state') != 'reopened'}
    reopened = sorted(core for core, entry in latest.items() if entry.get('state') == 'reopened')
    q_status = queue.status() if queue else None
    if mark is not _UNMARKED:
        q_base = dict(q_status) if q_status is not None else None
        if q_base is not None:
            q_base.pop('as_of', None)
        frozen_sealed = _freeze(sealed)
        frozen_reopened = tuple(reopened)
        frozen_queue = _freeze(q_base)
        with _seal_cache_lock:
            _seal_cache['mark'] = mark
            _seal_cache['token'] += 1
            _seal_cache['sealed'] = frozen_sealed
            _seal_cache['reopened'] = frozen_reopened
            _seal_cache['queue'] = frozen_queue
            _seal_cache['scan_as_of'] = scan_as_of
            token = _seal_cache['token']
        if getattr(_builder_ctx, 'active', False):
            return {'_cached_seals': True, 'token': token, 'sealed': frozen_sealed,
                    'reopened': frozen_reopened, 'queue': frozen_queue, 'scan_as_of': scan_as_of}
    return {'sealed': sealed, 'reopened': reopened, 'queue': q_status, 'scan_as_of': scan_as_of}


class _EnginePauseCache:
    """Cheap read-only Room cache over Program Core's index for pauses in force.

    Checks PRAGMA data_version first; when the store moved, reads pause candidates and
    their legs, sessions and tenures through engine.meta.index. Reuses the cached Room's
    Meta program reader only when a pause witness changed, never on unrelated writes.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._conn = None
        self._room = None
        self._conn_id = None
        self._data_mark = None
        self._pause_witness = None
        self._all_paused = MappingProxyType({})
        self._token = 0

    def _close_conn(self):
        if self._room is not None:
            pane_room.close_room(self._room)
        elif self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
        self._room = None
        self._conn = None
        self._conn_id = None

    def _connection(self, db_path: Path) -> tuple[Store | None, tuple | None]:
        cid = pane_room.store_identity(db_path)
        if cid is None:
            self._close_conn()
            return None, None
        if self._conn is None or self._conn_id != cid:
            self._close_conn()
            room = pane_room.open_room(db_path)
            if room is None:
                return None, None
            self._room = room
            self._conn = room.store
            self._conn_id = cid
        return self._conn, cid

    def all_paused(self, db_path: Path, seals_stamp):
        """Return (token, MappingProxyType({core: frozen_pause})) for every paused program in Program Core."""
        with self._lock:
            try:
                store, cid = self._connection(db_path)
                if store is None:
                    if self._all_paused:
                        self._token += 1
                    self._all_paused = MappingProxyType({})
                    self._pause_witness = None
                    self._data_mark = None
                    return self._token, self._all_paused
                dv = store.read('PRAGMA data_version')[0][0]
                data_mark = (cid, dv, seals_stamp)
                if data_mark == self._data_mark:
                    return self._token, self._all_paused
                from engine.meta import index
                if not index.present(store):
                    witness = ('no_table', seals_stamp)
                    candidates = ()
                else:
                    rows = index.programs(store)
                    selected = [r for r in rows if r.get('records') is not None
                                and (not isinstance(r.get('records'), dict) or r['records'].get('pause') is not None)]
                    details = []
                    for r in selected:
                        handle, core_val, ver, upd = r['handle'], r.get('core'), r.get('version'), r.get('updated_at')
                        records = r.get('records')
                        pause_rec = records.get('pause') if isinstance(records, dict) else records
                        legs = index.legs(store, handle)
                        leg_m = (
                            len(legs),
                            max((l.get('dispatched_at') for l in legs if l.get('dispatched_at') is not None), default=None),
                            max((l.get('started_at') for l in legs if l.get('started_at') is not None), default=None),
                            max((l.get('landed_at') for l in legs if l.get('landed_at') is not None), default=None),
                            max((l.get('read_at') for l in legs if l.get('read_at') is not None), default=None),
                        )
                        sess = index.sessions(store, program=handle)
                        ses_m = (
                            len(sess),
                            max((s.get('version') for s in sess if s.get('version') is not None), default=None),
                            max((s.get('updated_at') for s in sess if s.get('updated_at') is not None), default=None),
                            sum(int(bool(s.get('busy'))) for s in sess) if sess else None,
                        )
                        tens = index.tenures(store, handle)
                        ten_m = (len(tens), max((t.get('number') for t in tens if t.get('number') is not None), default=None))
                        details.append((handle, core_val, ver, upd, _freeze(pause_rec), leg_m, ses_m, ten_m))
                    witness = (tuple(details), seals_stamp)
                    candidates = tuple((r['handle'], r.get('core')) for r in selected)
                self._data_mark = data_mark
                if witness == self._pause_witness:
                    return self._token, self._all_paused
                found = {}
                for handle, _core_val in candidates:
                    try:
                        view = self._room.meta.program(handle)
                    except Exception:  # noqa: BLE001
                        continue
                    if view.status == 'paused' and (view.pause or {}).get('in_force'):
                        try:
                            found[core_of(handle)] = view.pause
                        except ValueError:
                            continue
                frozen = _freeze(found)
                self._pause_witness = witness
                if frozen != self._all_paused:
                    self._all_paused = frozen
                    self._token += 1
                return self._token, self._all_paused
            except Exception:  # noqa: BLE001 — Program Core unreadable: no pause shown, never one guessed
                self._close_conn()
                self._data_mark = None
                self._pause_witness = None
                if self._all_paused:
                    self._all_paused = MappingProxyType({})
                    self._token += 1
                return self._token, self._all_paused


_engine_pause_cache = _EnginePauseCache()


def _core_in_universe(identity, cards, pins, evidence, scan):
    """Check whether one paused core belongs to the cards answer's universe without full store scans."""
    folder = getattr(cards, 'folder', None)
    if folder is not None:
        try:
            if (Path(folder) / f'{identity}.json').exists():
                return True
        except OSError:
            pass
    elif hasattr(cards, 'all') and identity in cards.all():
        return True
    pin_key = 'program:' + identity
    if hasattr(pins, 'get') and _is_default_fn(getattr(type(pins), 'get', None), 'oc_pins', 'SessionPins.get'):
        if pins.get(pin_key) is not None:
            return True
    elif pin_key in pins.all():
        return True
    for side in evidence.snapshot():
        for row in side:
            if row.get('program') == identity:
                return True
    if scan is not None:
        for row in _scan_cores_ref(scan):
            if isinstance(row, dict) and row.get('core') == identity:
                return True
    return False


def pauses(owner, cards, pins, evidence, core=None, *, default_reader=None, default_scan=None):
    """Program Core's pauses in force (U03 [ap:2UPBBM] §5.4: program_cards.pauses, one read of Meta's index, never
    a root note) for one program, or for every program the cards answer and the rows can show: the local cards'
    (their file names only, no card read), the starred programs, the session universe's and the status scan's (an
    unsealed program outside the live list). {} when no reader is wired or Program Core cannot answer: no pause is
    shown, never one guessed (§7).

    When the reader is production program_cards.pauses, uses cheap SQLite PRAGMA data_version and pause-candidate
    marks on Program Core's store instead of scanning meta.overview() every lap.
    """
    reader = getattr(owner, 'pause_reader', None) or default_reader
    if reader is None:
        return {}
    if _is_default_fn(reader, 'program_cards', 'pauses'):
        db_override = getattr(owner, 'meta_db_path', None)
        if db_override is not None:
            db_path = Path(db_override)
        else:
            from engine.store import default_path
            db_path = default_path()
        seals_stamp = _seals_ledger_stamp()
        _token, all_paused = _engine_pause_cache.all_paused(db_path, seals_stamp)
        if not all_paused:
            return {}
        if core:
            found = {core: all_paused[core]} if core in all_paused else {}
        else:
            scan = getattr(owner, 'seal_scan', None) or default_scan
            found = {c: pause for c, pause in all_paused.items()
                     if _core_in_universe(c, cards, pins, evidence, scan)}
        return found if getattr(_builder_ctx, 'active', False) else _plain(found)
    cores = {core} if core else set()
    if not core:
        try:
            with os.scandir(cards.folder) as names:
                cores.update(entry.name[:-5] for entry in names if _CARD_FILE.fullmatch(entry.name))
        except (AttributeError, OSError):
            pass  # no local cards folder: the other sources still name every program the rows can show
        cores.update(key[len('program:'):] for key in pins.all() if key.startswith('program:'))
        cores.update(row['program'] for side in evidence.snapshot() for row in side
                     if isinstance(row.get('program'), str))
        scan = getattr(owner, 'seal_scan', None) or default_scan
        cores.update(row['core'] for row in _scan_cores_ref(scan)
                     if isinstance(row, dict) and isinstance(row.get('core'), str))
    try:
        return reader(sorted(cores)) or {}
    except Exception:  # noqa: BLE001 — Program Core unreadable: the cards answer still comes, without pauses
        return {}


def _freeze(value):
    if isinstance(value, MappingProxyType):
        return value
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze(item) for item in value)
    return value


def _plain(value):
    if isinstance(value, (dict, MappingProxyType)):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


def _safe_core(handle):
    """Ignore an index handle that cannot identify a program card core."""
    try:
        return core_of(handle)
    except ValueError:
        return None


def _normalize_seals(seals):
    """Normalize a seals dict (or cached builder seal bundle) into (frozen_seals, frozen_queue_entries)."""
    if isinstance(seals, dict) and seals.get('_cached_seals'):
        queue = seals.get('queue')
        queue_entries = {}
        if queue is not None:
            q_copy = {k: v for k, v in queue.items() if k != 'entries'}
            for n, entry in enumerate(queue.get('entries', ())):
                queue_entries.setdefault(entry['core'], []).append((n, entry))
            queue = MappingProxyType(q_copy)
        seals_frozen = MappingProxyType({
            'sealed': seals['sealed'],
            'reopened': frozenset(seals['reopened']),
            'queue': queue,
            'scan_as_of': seals['scan_as_of'],
        })
        return seals_frozen, _freeze(queue_entries)
    seals = deepcopy(seals or {'sealed': {}, 'reopened': [], 'queue': None, 'scan_as_of': None})
    seals['reopened'] = frozenset(seals.get('reopened', ()))
    # Queue.status's observation clock is not a change in the queue.
    queue = seals.get('queue')
    queue_entries = {}
    if queue is not None:
        queue.pop('as_of', None)
        for n, entry in enumerate(queue.pop('entries', ())):
            queue_entries.setdefault(entry['core'], []).append((n, entry))
    return _freeze(seals), _freeze(queue_entries)


def _index_evidence(evidence_snapshot):
    live_by_core, clocks = {}, {}
    for side in evidence_snapshot:
        for row in side:
            identity = row.get('program')
            if not identity or type(row.get('live')) is not bool:
                continue
            live_by_core[identity] = live_by_core.get(identity, False) or row['live']
            if row.get('last_at'):
                clocks[identity] = max(clocks.get(identity, row['last_at']), row['last_at'])
    return live_by_core, clocks


@dataclass(frozen=True)
class Snapshot:
    """Private publication: every nested projection is frozen before the pointer swap."""
    as_of: float
    cores: tuple
    positions: object
    programs: object
    card_cores: frozenset
    reports: object
    pauses: object
    seals: object
    queue_entries: object
    witnesses: object
    next_quiet_crossing: float | None = None


# @beacon[
#   id=opc-pane@pane_program_cards.snapshot,
#   slice_labels=opc-programs,opc-host-callers,opc-room-api,
#   kind=ast,
#   comment=The builder's immutable evidence join reuses cached local inputs and Room program name/kind fallbacks only, preserving authored card sections and the public schema. Tracks quiet-grace crossings and unchanged core witnesses; never called by an HTTP request.,
# ]
def snapshot(cards, pins, evidence, *, pauses=None, seals=None, previous=None,
             _stored=None, _stars=None, _ledger=None, _live=None, _seals_norm=None, _room_facts=None):
    """Build one immutable projection on the builder thread; project changed cores only.

    The input witness contains exactly the facts the existing card rule reads. The quiet
    grace is also a fact: crossing it changes a group without a new file or evidence row.
    Cached Room facts supply only missing titles and kinds; authored card state stays local.
    No published object is mutated, including when the next lap reuses its projections.
    """
    from engine.meta import rules
    stored = cards.all() if _stored is None else _stored
    stars = pins.all() if _stars is None else _stars
    ledger = evidence.ledger() if _ledger is None else _ledger
    if _live is None:
        live_by_core, clocks = _index_evidence(evidence.snapshot())
    else:
        live_by_core, clocks = _live
    if _seals_norm is None:
        seals_frozen, queue_entries_frozen = _normalize_seals(seals)
    else:
        seals_frozen, queue_entries_frozen = _seals_norm
    cores = set(stored) | set(live_by_core) | set(ledger) | set(seals_frozen.get('sealed', ()))
    cores.update(seals_frozen.get('reopened', ()))
    cores.update(queue_entries_frozen)
    cores.update(key[len('program:'):] for key in stars if key.startswith('program:'))
    pauses = pauses(cores) if callable(pauses) else pauses or {}
    cores.update(pauses)
    shown = {identity: {key: pause.get(key) for key in PAUSE_FIELDS}
             for identity, pause in pauses.items() if isinstance(pause, (dict, MappingProxyType)) and pause.get('in_force')}
    now = time.time()
    next_quiet = None
    programs, witnesses = {}, {}
    for identity in cores:
        card = stored.get(identity)
        entry = stars.get('program:' + identity)
        live = live_by_core.get(identity)
        quiet_since = clocks.get(identity, 0) / 1000 if identity in clocks and live is False else None
        crossed = quiet_since is not None and now - quiet_since >= QUIET_GRACE
        if quiet_since is not None and not crossed:
            crossing = quiet_since + QUIET_GRACE
            next_quiet = crossing if next_quiet is None else min(next_quiet, crossing)
        seal = ledger.get(identity)
        room_fact = (_room_facts or {}).get(identity)
        room_fallback = (room_fact.get('name'), room_fact.get('kind')) if isinstance(
            room_fact, (dict, MappingProxyType)) else None
        witness = _freeze((card, entry, live, quiet_since, seal, pauses.get(identity), crossed, room_fallback))
        witnesses[identity] = witness
        if previous is not None and previous.witnesses.get(identity) == witness:
            programs[identity] = previous.programs[identity]
            continue
        card_plain = _plain(card) if card is not None else {}
        seal_plain = _plain(seal) if seal is not None else None
        pause_plain = _plain(pauses.get(identity)) if pauses.get(identity) is not None else None
        life = rules.lifecycle(seal_plain, request=card_plain.get('seal_request'))
        outcome = life['sealed']
        mark = (entry or {}).get('mark')
        key, reason = group(card_plain or None, live=live, quiet_since=quiet_since, sealed=life, mark=mark,
                            pause=pause_plain)
        programs[identity] = _freeze({
            'core': identity, 'title': card_plain.get('title') or (room_fallback[0] if room_fallback else None) or identity,
            'kind': card_plain.get('kind') or (room_fallback[1] if room_fallback else None),
            'group': key, 'reason': reason, 'live': live,
            'sealed': outcome is not None, 'seal_outcome': outcome,
            'sealed_at': (seal or {}).get('sealed_at') if outcome else None,
            'mark': mark, 'starred': entry is not None,
            **{part: card_plain.get(part) for part in ('purpose', 'progress', 'result', 'reports', 'owed', 'card')},
            'root': card_plain.get('root') or f'[ap:{identity}]',
            'from_workflowy_at': card_plain.get('workflowy_modified'),
        })
    grouped = {key: [] for key in GROUPS}
    for key in sorted(stars, key=lambda key: (stars[key]['pinned_at'], key)):
        if key.startswith('program:'):
            identity = key[len('program:'):]
            grouped[programs[identity]['group']].append(identity)
    ordered = [identity for key in GROUPS for identity in grouped[key]]
    ordered.extend(sorted(cores - set(ordered)))
    reports = {identity: program['reports']['items'] for identity, program in programs.items() if program.get('reports')}
    return Snapshot(now, tuple(ordered), MappingProxyType({core: n for n, core in enumerate(ordered)}),
                    MappingProxyType(programs), frozenset(stored), MappingProxyType(reports),
                    _freeze(shown), seals_frozen, queue_entries_frozen, MappingProxyType(witnesses),
                    next_quiet)


# @beacon[
#   id=opc-pane@SnapshotBuilder,
#   slice_labels=opc-programs,opc-host-callers,opc-room-api,
#   kind=ast,
#   comment=One builder thread caches read-only pane_room readers and Room.program index-only facts, with title/kind fallbacks only. Cheap input and program witnesses plus the engine.meta.index pause scan skip Room/Meta program reads and reprojection on idle or unrelated writes; publishes one immutable revision for every tab.,
# ]
class SnapshotBuilder:
    """The sole snapshot writer, caching read-only Room facts for title/kind fallbacks.

    Other Room facts stay private; HTTP readers take a pointer and copy at most 100 cores.
    """
    def __init__(self, cards, pins, evidence, *, pauses=None, seals=None, interval=1):
        self.cards, self.pins, self.evidence = cards, pins, evidence
        self.pauses, self.seals, self.interval = pauses, seals, interval
        self._condition = threading.Condition()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._asked = self._finished = 0
        self._current = Snapshot(time.time(), (), MappingProxyType({}), MappingProxyType({}), frozenset(),
                                 MappingProxyType({}), MappingProxyType({}),
                                 _freeze({'sealed': {}, 'reopened': frozenset(), 'queue': None, 'scan_as_of': None}),
                                 MappingProxyType({}), MappingProxyType({}), None)
        self._instance, self._seq = uuid.uuid4().hex, 0
        self.thread = None
        # Per-input change marks & cached frozen reads (builder thread only).
        self._built_once = False
        self._cards_mark, self._cards_cache = _UNMARKED, None
        self._pins_mark, self._pins_cache = _UNMARKED, None
        self._rows_mark, self._live_cache = _UNMARKED, None
        self._ledger_mark, self._ledger_cache = _UNMARKED, None
        self._seals_token, self._seals_norm_cache = None, None
        self._pauses_cache = None
        self._pauses_cores = None
        self._room = None
        self._room_store_id = None
        self._room_data_mark = None
        self._room_prog_witness = None
        self._room_indexed_cores = frozenset()
        self._room_facts_cache = {}

    def _reset_room(self) -> bool:
        """Drop unavailable Room facts while keeping all authored local inputs."""
        had_facts = bool(self._room_facts_cache)
        pane_room.close_room(self._room)
        self._room = None
        self._room_store_id = None
        self._room_data_mark = None
        self._room_prog_witness = None
        self._room_indexed_cores = frozenset()
        self._room_facts_cache = {}
        return had_facts

    def start(self):
        with self._condition:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name='program-cards-builder', daemon=True)
                self.thread.start()
        return self

    def refresh(self, *, wait=False):
        """Wake the one writer; waiting is for explicit fresh reads and deterministic fixtures."""
        with self._condition:
            self._asked += 1
            asked = self._asked
            self._wake.set()
            if wait:
                self._condition.wait_for(lambda: self._finished >= asked or self._stop.is_set())

    def close(self):
        self._stop.set()
        self._wake.set()
        with self._condition:
            self._condition.notify_all()
        if self.thread is not None:
            self.thread.join(5)
        self._reset_room()

    def _lap(self):
        """Probe local and Room index marks; skip program reads and projection when unchanged."""
        previous = self._current
        cards_mark = _cards_mark(self.cards)
        pins_mark = _pins_mark(self.pins)
        rows_mark = _evidence_rows_mark(self.evidence)
        ledger_mark = _ledger_mark(self.evidence)

        cards_dirty = (not self._built_once or cards_mark is _UNMARKED or cards_mark != self._cards_mark)
        pins_dirty = (not self._built_once or pins_mark is _UNMARKED or pins_mark != self._pins_mark)
        rows_dirty = (not self._built_once or rows_mark is _UNMARKED or not _same_rows_mark(rows_mark, self._rows_mark))
        ledger_dirty = (not self._built_once or ledger_mark is _UNMARKED or ledger_mark != self._ledger_mark)

        cid = pane_room.store_identity()
        next_prog_witness = self._room_prog_witness
        next_indexed_cores = self._room_indexed_cores
        prog_refreshed = False
        room_dirty = False
        if cid is None:
            room_dirty = self._reset_room()
        else:
            try:
                if self._room is None or self._room_store_id != cid:
                    pane_room.close_room(self._room)
                    room = pane_room.open_room()
                    if room is None:
                        room_dirty = self._reset_room()
                    else:
                        self._room = room
                        self._room_store_id = cid
                        self._room_data_mark = None
                        self._room_prog_witness = None
                        self._room_indexed_cores = frozenset()
                        next_prog_witness = None
                        next_indexed_cores = frozenset()
                if self._room is not None:
                    dv = self._room.store.read('PRAGMA data_version')[0][0]
                    if (cid, dv) != self._room_data_mark or not self._built_once:
                        from engine.meta import index
                        progs = index.programs(self._room.store) if index.present(self._room.store) else []
                        next_prog_witness = tuple((r['handle'], r['version'], r['updated_at'],
                                                   r['status'], r['name'], r['kind']) for r in progs)
                        next_indexed_cores = frozenset(c for r in progs if (c := _safe_core(r['handle'])))
                        self._room_data_mark = (cid, dv)
                        prog_refreshed = True
                        room_dirty = (not self._built_once) or (next_prog_witness != self._room_prog_witness)
                    else:
                        room_dirty = False
            except pane_room.ROOM_READ_ERRORS:
                room_dirty = self._reset_room()

        _builder_ctx.active = True
        try:
            seals_raw = self.seals() if self.seals else None
            if isinstance(seals_raw, dict) and seals_raw.get('_cached_seals'):
                seals_token = seals_raw['token']
                seals_dirty = (not self._built_once or seals_token != self._seals_token)
                seals_norm = self._seals_norm_cache if not seals_dirty else _normalize_seals(seals_raw)
            else:
                seals_token = None
                seals_norm = _normalize_seals(seals_raw)
                seals_dirty = (not self._built_once or seals_norm != self._seals_norm_cache)

            quiet_crossed = (previous.next_quiet_crossing is not None
                             and time.time() >= previous.next_quiet_crossing)

            # Check pauses cleanly: on idle laps where no other input moved, probe with the prior core set.
            inputs_moved = cards_dirty or pins_dirty or rows_dirty or ledger_dirty or seals_dirty or room_dirty
            if not inputs_moved and not quiet_crossed:
                if callable(self.pauses):
                    pauses_val = self.pauses(self._pauses_cores or set()) or {}
                else:
                    pauses_val = self.pauses or {}
                pauses_frozen = pauses_val if isinstance(pauses_val, MappingProxyType) else _freeze(pauses_val)
                if pauses_frozen == self._pauses_cache:
                    return
                # Pauses changed alone; fall through to reproject with cached other inputs.
                self._pauses_cache = pauses_frozen
                pauses_arg = pauses_frozen
            else:
                pauses_arg = self.pauses

            if cards_dirty:
                raw_cards = self.cards.all()
                self._cards_cache = {k: _freeze(v) for k, v in raw_cards.items()}
                self._cards_mark = cards_mark
            if pins_dirty:
                raw_pins = self.pins.all()
                self._pins_cache = {k: _freeze(v) for k, v in raw_pins.items()}
                self._pins_mark = pins_mark
            if rows_dirty:
                self._live_cache = _index_evidence(self.evidence.snapshot())
                self._rows_mark = rows_mark
            if ledger_dirty:
                raw_ledger = self.evidence.ledger()
                self._ledger_cache = {k: _freeze(v) for k, v in raw_ledger.items()}
                self._ledger_mark = ledger_mark
            if seals_dirty:
                self._seals_token = seals_token
                self._seals_norm_cache = seals_norm

            if inputs_moved or quiet_crossed:
                cores = (set(self._cards_cache) | set(self._live_cache[0]) | set(self._ledger_cache)
                         | set(self._seals_norm_cache[0].get('sealed', ())))
                cores.update(self._seals_norm_cache[0].get('reopened', ()))
                cores.update(self._seals_norm_cache[1])
                cores.update(k[len('program:'):] for k in self._pins_cache if k.startswith('program:'))
                if self._room is not None:
                    try:
                        if prog_refreshed:
                            self._room_indexed_cores = next_indexed_cores
                            self._room_prog_witness = next_prog_witness
                        need_fallback = {
                            identity for identity in (cores & self._room_indexed_cores)
                            if not (
                                isinstance((card := self._cards_cache.get(identity)), (dict, MappingProxyType))
                                and card.get('title')
                                and card.get('kind')
                            )
                        }
                        for identity in set(self._room_facts_cache) - need_fallback:
                            self._room_facts_cache.pop(identity, None)
                        refresh_cores = sorted(need_fallback) if room_dirty else sorted(
                            need_fallback - set(self._room_facts_cache))
                        for identity in refresh_cores:
                            ans = self._room.program(f'[ap:{identity}]', index_only=True)
                            if isinstance(ans, dict) and ans.get('ok') and isinstance(ans.get('data'), dict):
                                self._room_facts_cache[identity] = _freeze(ans['data'])
                            else:
                                self._room_facts_cache.pop(identity, None)
                    except pane_room.ROOM_READ_ERRORS:
                        self._reset_room()
                self._pauses_cores = cores
                pauses_val = self.pauses(cores) if callable(self.pauses) else (self.pauses or {})
                pauses_arg = pauses_val if isinstance(pauses_val, MappingProxyType) else _freeze(pauses_val)
                self._pauses_cache = pauses_arg

            built = snapshot(self.cards, self.pins, self.evidence, pauses=pauses_arg,
                             previous=previous, _stored=self._cards_cache, _stars=self._pins_cache,
                             _ledger=self._ledger_cache, _live=self._live_cache,
                             _seals_norm=self._seals_norm_cache, _room_facts=self._room_facts_cache)
        finally:
            _builder_ctx.active = False

        self._built_once = True
        changed = previous is None or any(
            getattr(previous, name) != getattr(built, name)
            for name in ('cores', 'programs', 'card_cores', 'reports', 'pauses', 'seals', 'queue_entries'))
        with self._condition:
            self._current = built if changed else replace(built, as_of=previous.as_of)
            if changed:
                self._seq += 1

    def _run(self):
        while not self._stop.is_set():
            with self._condition:
                asked = self._asked
                self._wake.clear()
            try:
                self._lap()
            except Exception:
                logging.exception('Program cards snapshot build failed; keeping the last publication')
            finally:
                with self._condition:
                    self._finished = asked
                    self._condition.notify_all()
            self._wake.wait(self.interval)

    def read(self, *, rev=None, after=None, limit=100, core=None):
        """Read a bounded page, restarting at the first page when its revision moved."""
        if isinstance(limit, bool):
            raise ValueError('limit must be a positive integer')
        try:
            size = min(100, int(limit))
        except (TypeError, ValueError):
            raise ValueError('limit must be a positive integer') from None
        if size < 1:
            raise ValueError('limit must be a positive integer')
        with self._condition:
            current, revision = self._current, f'{self._instance}.{self._seq}'
        if rev == revision and after is None and core is None:
            return {'schemaVersion': 1, 'revision': revision, 'unchanged': True}
        start = current.positions.get(after, -1) + 1 if after is not None and rev == revision else 0
        selected = (core_of(core),) if core is not None else current.cores[start:start + size]
        shown = [current.programs[identity] for identity in selected if identity in current.programs]
        seals = {'sealed': {identity: _plain(current.seals['sealed'][identity]) for identity in selected
                            if identity in current.seals.get('sealed', {})},
                 'reopened': [identity for identity in selected if identity in current.seals.get('reopened', ())],
                 'queue': _plain(current.seals.get('queue')), 'scan_as_of': current.seals.get('scan_as_of')}
        if seals['queue'] is not None:
            queued = sorted(entry for identity in selected for entry in current.queue_entries.get(identity, ()))
            seals['queue'].update(entries=[_plain(entry) for _, entry in queued], as_of=current.as_of)
        answer = {'schemaVersion': 1, 'revision': revision, 'as_of': current.as_of,
                  'card_cores': [identity for identity in selected if identity in current.card_cores],
                  'reports': {identity: _plain(current.reports[identity]) for identity in selected if identity in current.reports},
                  'pauses': {identity: _plain(current.pauses[identity]) for identity in selected if identity in current.pauses},
                  'seals': seals}
        if core is not None:
            # A missing local card has always been an honest unjudged program, not a failed route.
            answer['program'] = _plain(shown[0]) if shown else {
                'core': selected[0], 'title': selected[0], 'root': f'[ap:{selected[0]}]',
                'kind': None, 'group': 'unjudged', 'reason': 'not yet judged', 'live': None,
                'sealed': False, 'seal_outcome': None, 'sealed_at': None, 'mark': None, 'starred': False,
                **{part: None for part in ('purpose', 'progress', 'result', 'reports', 'owed', 'card', 'from_workflowy_at')}}
        else:
            answer['groups'] = [{'key': key, 'programs': [_plain(program) for program in shown
                                 if program['starred'] and program['group'] == key]} for key in GROUPS]
            answer['nextAfter'] = selected[-1] if selected and start + size < len(current.cores) else None
        return answer

    def forgettable(self):
        """The existing group Clear uses the published group, never a second evidence join."""
        with self._condition:
            current = self._current
        return [identity for identity in current.cores
                if current.programs[identity]['starred'] and current.programs[identity]['group'] == 'forgettable'] if current else []


def progress(cards, cores):
    """Read the listed programs' progress and report items together from the stat-keyed local store."""
    lines, reports = {}, {}
    for core in cores:
        card = cards.load(core)
        if card and card.get('progress'):
            lines[core] = card['progress']
        if card and card.get('reports'):
            reports[core] = card['reports']['items']
    return {'schemaVersion': 1, 'as_of': time.time(), 'progress': lines, 'reports': reports}


class FreshWorkflowy:
    """Thin async adapter for A's sync; a late transport read cannot heal a file.

    The request's two-second deadline covers initialization, transport and waiting
    for A's program lock. A synchronous MCP read runs in a daemon thread so an
    unresponsive observer cannot make asyncio.run wait for executor shutdown.
    Cancellation leaves that thread read-only; only the awaiting sync can save.
    """
    def __init__(self, factory, deadline):
        self.factory, self.deadline = factory, deadline

    async def call(self, family, verb, params):
        ready, result = threading.Event(), []

        def read():
            try:
                client = self.factory()
                client.timeout = max(.001, self.deadline - time.monotonic())
                result.append((True, client.call(family, verb, params)))
            except Exception as error:
                result.append((False, error))
            finally:
                ready.set()

        threading.Thread(target=read, daemon=True).start()
        while not ready.is_set():
            await asyncio.sleep(.01)
        success, value = result[0]
        if not success:
            raise value
        return value


def fresh(cards, core, factory, seconds=2):
    """Fail soft, using A's locked heal and never a second parser or save path."""
    async def read():
        try:
            await asyncio.wait_for(cards.sync(FreshWorkflowy(factory, time.monotonic() + seconds),
                                             f'[ap:{core}]', source='fresh'), timeout=seconds)
            return 'checked'
        except Exception:
            return 'unavailable'

    return asyncio.run(read())
