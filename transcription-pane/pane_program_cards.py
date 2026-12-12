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

import oc_seal_ledger
import pane_room
from engine.prog import ProgRecords
from engine.prog.cards import CardsStore
from engine.room import PROGRAM_CARD_EVENT_KINDS
from engine.store import ProgNotMigrated, Store
from program_cards import GROUPS, QUIET_GRACE, core_of, group, room_items, typed_card

PAUSE_FIELDS = ('since', 'by', 'via', 'why', 'underlying')   # the cards answer's pauses block (U03 2UPBBM §6.8)
_CARD_FILE = re.compile(r'[A-Z0-9]{6}\.json')
_UNMARKED = object()
# Room.programs rebuilds the canonical program views for every page it answers, so the drain asks for the whole
# listing in one page (2,000 programs; a store larger than that still pages, and correctness never depends on it).
_DRAIN_PAGE = 2000
# One explicit "every row" limit for the typed card/report batch: Room's 20-row default must never
# silently drop a requested core or its reports, and no arbitrary display ceiling is added here.
_ALL_ROWS = 2**63 - 1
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


def _pins_state(pins):
    """(witness, entries) for the star store: its typed mark revision and one read, or a file stamp.

    W5-A moved stars into the engine mark store, so the old JSON file no longer moves. A default
    SessionPins exposes snapshot()'s paired revision and entries (one read under its lock); an
    injected stub keeps the cheap path/stat witness and is read through all(). A star store that
    cannot be read is _UNMARKED: unknown, never a stale cache."""
    snapshot = getattr(pins, 'snapshot', None)
    if (callable(snapshot)
            and _is_default_fn(getattr(type(pins), 'snapshot', None), 'oc_pins', 'SessionPins.snapshot')):
        try:
            shot = snapshot()
        except Exception:  # noqa: BLE001 — unreadable stars: the mark is unknown
            return _UNMARKED, None
        if isinstance(shot, dict) and shot.get('revision') is not None:
            return (id(pins), shot.get('path'), str(shot['revision'])), shot.get('pins')
    path = getattr(pins, 'path', None)
    if path is None:
        return _UNMARKED, None
    return (id(pins), str(path), _file_stamp(path)), None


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


def require_prog_migrated(store=None):
    """Fail closed (ProgNotMigrated) until both typed gates are stamped: the program records and the cards.

    Strictly read-only. The card routes read authored cards, Owed and reports from the typed tables, so
    an unstamped ``prog_cards_meta['migrated_at']`` is the same fail-closed answer as an unstamped
    ``prog_meta['records_migrated_at']`` (HTTP 503 before any card is served)."""
    if store is not None:
        ProgRecords.require_migrated(store)
        CardsStore.require_migrated(store)
        return
    with pane_room.SQLITE_READ_LOCK:
        with Store.reader() as reader:
            ProgRecords.require_migrated(reader)
            CardsStore.require_migrated(reader)


def _ledger_mark(evidence):
    """No file witness for the seal ledger: it reads through the store, so a file mark cannot prove it unchanged."""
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
    room_seals = getattr(_builder_ctx, 'room_seals_witness', None)
    if room_seals is not None:
        ledger_mark = ('room', room_seals[0], room_seals[1])
        q_mark = ('room', room_seals[0], room_seals[2]) if (
            queue is None or getattr(type(queue), '__module__', None) == 'seal_queue'
        ) else _queue_mark(queue)
    else:
        ledger_mark = _UNMARKED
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
    with pane_room.SQLITE_READ_LOCK:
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


def _pause_answer(pause):
    """Whether a Room pause projection belongs in the cards answer: in force, or explicitly unreadable."""
    return (isinstance(pause, (dict, MappingProxyType))
            and (bool(pause.get('in_force')) or 'unknown' in pause))


def _raise_if_migration_pending(answer) -> None:
    """Propagate Room's encoded W4-B pre-cutover gate instead of collapsing it into an empty cache."""
    if not isinstance(answer, dict) or answer.get('ok'):
        return
    error = answer.get('error')
    if isinstance(error, dict) and error.get('code') == 'prog_migration_pending':
        raise ProgNotMigrated(error.get('message') or 'program records migration pending')


def _room_pauses(owner, cards, pins, evidence, core, default_scan):
    """Read pauses from one read-only Room: one program handle, or one full listing filtered to the cards universe."""
    room = None
    try:
        room = pane_room.open_room(getattr(owner, 'meta_db_path', None))
        if room is None:
            return {}
        if core:
            handle = f'[ap:{core}]'
            answer = room.programs(handles=[handle], include_sealed=True, limit=20)
            _raise_if_migration_pending(answer)
            if not isinstance(answer, dict) or not answer.get('ok'):
                return {}
            item = next((row for row in answer.get('items') or ()
                         if isinstance(row, dict) and row.get('program') == handle), None)
            pause = item.get('pause') if isinstance(item, dict) else None
            return {core: _plain(pause)} if _pause_answer(pause) else {}
        raw = _drain_room_programs(room)
        if raw is None:
            return {}
        scan = getattr(owner, 'seal_scan', None) or default_scan
        return {identity: _plain(value['pause']) for identity, value in raw.items()
                if _pause_answer(value.get('pause')) and _core_in_universe(identity, cards, pins, evidence, scan)}
    except ProgNotMigrated:
        raise
    except pane_room.ROOM_READ_ERRORS:
        return {}
    finally:
        pane_room.close_room(room)


# @beacon[
#   id=opc-pane@pane_program_cards.pauses,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=Program Core's pauses in force for one program or the cards universe: strictly the published SnapshotBuilder Room program snapshot when a builder is wired, else one read-only Room.programs page (or handle) over the cards universe — never a private pause cache or a direct index reach; a custom injected reader still answers sorted(cores), and Room's prog_migration_pending envelope raises ProgNotMigrated instead of answering an empty pause set.,
# ]
def pauses(owner, cards, pins, evidence, core=None, *, default_reader=None, default_scan=None):
    """Program Core's pauses in force (U03 [ap:2UPBBM] §5.4) for one program, or every program the cards answer and
    the rows can show: the local cards' file names, the starred programs, the session universe's and the status scan's.
    The production paths read Room's canonical pause projection through the published SnapshotBuilder, or read-only
    Room.programs when no builder is wired; {} when Program Core cannot answer: no pause is shown, never one guessed."""
    reader = getattr(owner, 'pause_reader', None) or default_reader
    builder = getattr(owner, 'program_card_snapshot', None) or getattr(owner, 'program_cards_builder', None)
    if reader is None or _is_default_fn(reader, 'program_cards', 'pauses'):
        found = (builder.pauses(cores={core} if core else None) if builder is not None else
                 _room_pauses(owner, cards, pins, evidence, core, default_scan))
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


_CARD_FOLLOWER_EVENT_KINDS = ('prog.card_changed', 'prog.owed_changed', 'prog.report_changed')


def _program_card_event_kinds() -> tuple[str, ...]:
    """The canonical program-card event kinds this store journals, including the typed card facts.

    ``engine.room.PROGRAM_CARD_EVENT_KINDS`` never defines them here; the App's follower adds the
    card, Owed and report facts ProgramCards.all reads (a typed card write must refresh the cards
    projection exactly as a prog_records write does), filtered to the kinds this store knows."""
    from engine import store as engine_store
    return tuple(kind for kind in dict.fromkeys((*PROGRAM_CARD_EVENT_KINDS, *_CARD_FOLLOWER_EVENT_KINDS))
                 if kind in engine_store.EVENT_KINDS)


def _room_program_item(item):
    """Normalize one Room.programs item into the facts the cards projection reads."""
    return {'turn_live': item.get('turn_live') if isinstance(item.get('turn_live'), bool) else None,
            'quiet_since': item.get('quiet_since') if type(item.get('quiet_since')) in (int, float) else None,
            'pause': item.get('pause') if isinstance(item.get('pause'), dict) else None,
            'lifecycle': item.get('lifecycle') if isinstance(item.get('lifecycle'), dict) else None,
            'name': item.get('name'), 'kind': item.get('kind'),
            'status': item.get('status') if isinstance(item.get('status'), str) else None}


def _core_of_handle(handle):
    return handle[4:-1] if isinstance(handle, str) and handle.startswith('[ap:') and handle.endswith(']') else handle


def _chunked(values, size):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _drain_room_programs(room) -> dict[str, dict] | None:
    """Every Room.programs page by core, or None when any page cannot be read.

    Pages the canonical program listing to the end in large internal pages (Room.programs rebuilds every
    program view per page, so the drain asks for the whole listing in one) and normalizes each item into the
    cards builder's fields; one failed or silent page discards the whole walk, so a partial program answer is
    never published. Room read errors propagate to the caller."""
    out, cursor = {}, None
    while True:
        page = room.programs(limit=100, cursor=cursor, include_sealed=True)
        _raise_if_migration_pending(page)
        if not pane_room.drain_ok(page):
            return None
        for item in page.get('items') or []:
            if not isinstance(item, dict):
                continue
            core = _core_of_handle(item.get('program'))
            if not isinstance(core, str):
                continue
            out[core] = _room_program_item(item)
        cursor = page.get('next_cursor')
        if not page.get('has_more') or not cursor:
            return out


def room_programs():
    """Room.programs' canonical answer by core, including sealed lifecycle, or {} unread.

    The production default for the builder: Room's own program read through ``pane_room``,
    paged to the end, no direct Meta/Store access and no fallback. An unreadable Room answers
    {} — every program unknown, never an evidence-row guess."""
    room = pane_room.open_room()
    if room is None:
        return {}
    try:
        raw = _drain_room_programs(room)
    except ProgNotMigrated:  # the W4-B pre-cutover gate is an answer, never an empty cache
        raise
    except pane_room.ROOM_READ_ERRORS:  # a page that fails mid-walk is unknown, never a partial answer
        return {}
    finally:
        pane_room.close_room(room)
    return {} if raw is None else raw


_DEFAULT_ROOM_PROGRAMS = room_programs


# @beacon[
#   id=opc-pane@evidence_cores,
#   slice_labels=opc-programs,
#   kind=ast,
#   comment=The program cores the live-universe evidence names, for core discovery only: liveness, quiet time, pause and lifecycle come from Room.programs, never from these rows.,
# ]
def evidence_cores(evidence_snapshot):
    """The program cores the live-universe evidence names, for membership and core discovery only.

    Liveness, quiet time, pause and lifecycle are NOT taken from these rows: Room.programs owns them
    (W1-F2 A2, Lead correction), so an evidence row can never become a second program verdict."""
    return {row['program'] for side in evidence_snapshot for row in side
            if isinstance(row.get('program'), str) and row['program']}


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
#   slice_labels=opc-programs,opc-host-callers,opc-room-api,opc-cards-reports,
#   kind=ast,
#   comment=The builder joins canonical Room program work pause and lifecycle with typed room cards pins seals and queue; Room names and kinds fill only missing authored display fields. Reuse cached inputs unchanged core witnesses and quiet-grace deadlines; resident process presence never proves work and HTTP requests never build snapshots.,
# ]
def snapshot(cards, pins, evidence, *, pauses=None, seals=None, previous=None, programs=None,
             _stored=None, _stars=None, _ledger=None, _programs=None, _seals_norm=None):
    """Build one immutable projection on the builder thread; project changed cores only.

    ``programs`` is Room.programs' canonical answer ({core: {turn_live, quiet_since, pause,
    lifecycle}}) and is the only source for those four facts; ``pauses`` is used only when the
    owner wired no Room reader. The input witness contains exactly the facts the card rule reads,
    and the quiet grace is also a fact. No published object is mutated."""
    from engine.meta import rules
    stored = cards.all() if _stored is None else _stored
    stars = pins.all() if _stars is None else _stars
    ledger = evidence.ledger() if _ledger is None else _ledger
    wired = programs is not None or _programs is not None
    room = programs if isinstance(programs, (dict, MappingProxyType)) else {}
    if _programs is not None:
        room = _programs
    if _seals_norm is None:
        seals_frozen, queue_entries_frozen = _normalize_seals(seals)
    else:
        seals_frozen, queue_entries_frozen = _seals_norm
    cores = set(stored) | set(room) | set(ledger) | set(seals_frozen.get('sealed', ()))
    cores.update(seals_frozen.get('reopened', ()))
    cores.update(queue_entries_frozen)
    cores.update(key[len('program:'):] for key in stars if key.startswith('program:'))
    cores.update(evidence_cores(evidence.snapshot()))
    pauses = {} if wired else (pauses(cores) if callable(pauses) else pauses or {})
    cores.update(pauses)
    shown = {identity: {key: pause.get(key) for key in PAUSE_FIELDS}
             for identity, pause in pauses.items() if isinstance(pause, (dict, MappingProxyType)) and pause.get('in_force')}
    for identity, answer in room.items():
        pause = answer.get('pause') if isinstance(answer, (dict, MappingProxyType)) else None
        if isinstance(pause, (dict, MappingProxyType)) and pause.get('in_force'):
            shown[identity] = {key: pause.get(key) for key in PAUSE_FIELDS}
    now = time.time()
    next_quiet = None
    programs, witnesses = {}, {}
    for identity in cores:
        card = stored.get(identity)
        entry = stars.get('program:' + identity)
        answer = room.get(identity)
        answer = answer if isinstance(answer, (dict, MappingProxyType)) else {}
        live = answer.get('turn_live') if isinstance(answer.get('turn_live'), bool) else None
        quiet_since = answer.get('quiet_since') if type(answer.get('quiet_since')) in (int, float) else None
        room_life = answer.get('lifecycle') if isinstance(answer.get('lifecycle'), (dict, MappingProxyType)) else None
        room_pause = answer.get('pause') if isinstance(answer.get('pause'), (dict, MappingProxyType)) else None
        card_plain = _plain(card) if card is not None else {}
        if room_life is not None:
            life = _plain(room_life)
            # The passive request is Card-typed truth. Room.programs' canonical lifecycle may still echo
            # the old Card mirror's request, so only the typed Card Seal part (with the typed ledger line)
            # decides `seal_requested`; the canonical sealed outcome, seal and clocks are preserved.
            # When the typed ledger has no line but Room's canonical pointer already proves the seal, that
            # outcome is the seal fact rules.lifecycle reads, so its fulfillment rule is reused, never
            # duplicated here.
            line = _plain(ledger.get(identity)) if ledger.get(identity) is not None else None
            if line is None and life.get('sealed'):
                sealed_at = life.get('sealed_at')
                line = {'sealed_at': sealed_at * 1000 if isinstance(sealed_at, (int, float)) else None,
                        'seal': life.get('seal'), 'state': 'sealed',
                        'outcome': 'stopped' if life.get('sealed') == 'stopped' else None}
            typed_life = rules.lifecycle(line, request=card_plain.get('seal_request'))
            life['seal_requested'] = typed_life.get('seal_requested')
        elif wired:
            life = None
        else:
            seal_plain = _plain(ledger.get(identity)) if ledger.get(identity) is not None else None
            life = rules.lifecycle(seal_plain, request=card_plain.get('seal_request'))
        sealed = life.get('sealed') if isinstance(life, dict) else life
        crossed = quiet_since is not None and now - quiet_since >= QUIET_GRACE
        if quiet_since is not None and not crossed:
            crossing = quiet_since + QUIET_GRACE
            next_quiet = crossing if next_quiet is None else min(next_quiet, crossing)
        seal = ledger.get(identity)
        pause_plain = _plain(room_pause) if room_pause is not None else (
            _plain(pauses.get(identity)) if not wired and pauses.get(identity) is not None else None)
        room_fallback = (answer.get('name'), answer.get('kind'))
        room_status = answer.get('status') if isinstance(answer.get('status'), str) else None
        # The whole lifecycle is an input: a seal followed by a reopen fulfills an unchanged Card
        # request while `sealed` stays None, so `seal_requested` must move the witness by itself.
        witness = _freeze((card, entry, live, quiet_since, life, pause_plain, crossed, room_fallback, room_status))
        witnesses[identity] = witness
        if previous is not None and previous.witnesses.get(identity) == witness:
            programs[identity] = previous.programs[identity]
            continue
        mark = (entry or {}).get('mark')
        group_card = card_plain
        if (card_plain and card_plain.get('kind') == 'quick' and card_plain.get('result') is None
                and not card_plain.get('state_seen') and room_status == 'done'):
            # A typed quick card no longer carries the mirror's observed quick_state. The canonical Room
            # program status is the one typed answer that this old grouping rule may read: a program
            # Program Core already reads done, with no Result, falls to unjudged instead of running/stuck.
            group_card = {**card_plain, 'state_seen': {'value': 'done', 'question': None, 'at': None}}
        key, reason = group(group_card or None, live=live, quiet_since=quiet_since, sealed=life, mark=mark,
                            pause=pause_plain)
        # A typed card's placeholder title is its core; the canonical Room program name is then the
        # display name, so a card-authored title still wins when one exists.
        title = card_plain.get('title')
        if title in (None, '', identity):
            title = room_fallback[0] or identity
        programs[identity] = _freeze({
            'core': identity, 'title': title,
            'kind': card_plain.get('kind') or room_fallback[1], 'group': key, 'reason': reason, 'live': live,
            'sealed': sealed is not None, 'seal_outcome': sealed,
            'sealed_at': (seal or {}).get('sealed_at') if sealed else None,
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
#   slice_labels=opc-programs,opc-host-callers,opc-room-api,opc-cards-reports,
#   kind=ast,
#   comment=Publish immutable Card snapshots from one read-only Room per lap shared with typed Card Owed and report batches; follow program and typed card events with quiet-grace memoization, preserve passive Seal and canonical pause policies, and close every reader. Store loss clears Card and program facts to unknown while retaining only previously published star membership, never JSON truth or an idle SQLite descriptor.,
# ]
class SnapshotBuilder:
    """The sole snapshot writer; HTTP readers take a pointer and copy at most 100 cores."""
    def __init__(self, cards, pins, evidence, *, pauses=None, seals=None, interval=1, programs=None):
        self.cards, self.pins, self.evidence = cards, pins, evidence
        self._pauses_fn, self.seals, self.interval = pauses, seals, interval
        # Room.programs' canonical answer (turn_live, quiet_since, pause, lifecycle). The default reads
        # Room itself, so the App needs no server wiring; a test may inject a focused answer.
        self.programs = programs if programs is not None else room_programs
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
        self._rows_mark, self._cores_cache = _UNMARKED, None
        self._ledger_mark, self._ledger_cache = _UNMARKED, None
        self._default_ledger = _is_default_fn(getattr(evidence, 'ledger', None), 'oc_seal_ledger', 'read')
        self._programs_cache = None
        self._seals_token, self._seals_norm_cache = None, None
        self._pauses_cache = None
        self._pauses_cores = None
        # The read-only Room follower behind the production program reader: its store identity,
        # event cursor and generation, plus the prog.* events it consumed (builder thread only).
        self._room, self._room_store_id = None, None
        self._room_cursor = None
        self._room_events_ready = False
        self._room_generation = 0
        self._room_generation_seen = 0
        self._seal_queue_events_seen = 0
        self._seal_ledger_events_seen = 0
        self._card_record_events_seen = 0
        self._card_record_events_built = 0

    def _reset_room(self):
        """Close any cached Room and forget its identity, event cursor and program answer."""
        pane_room.close_room(self._room)
        self._room = None
        self._room_store_id = None
        self._room_cursor = None
        self._room_events_ready = False
        self._programs_cache = None

    def _fail_room(self):
        """Fail closed: forget the cached Room and publish an empty program cache so nothing stale is served."""
        self._reset_room()
        self._programs_cache = {}
        self._room_generation += 1
        return MappingProxyType(self._programs_cache)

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

    def _programs(self, cid, room):
        """Room.programs' frozen answer for this lap; None when no reader is wired (not empty).

        The production reader is an incremental Room.changes follower on this builder thread: one
        anchored full drain on cold start, store_identity change or retention reset, and exactly
        the changed handles refreshed on program events. An empty event lap makes zero
        Room.programs calls; every failure answers an empty, fail-closed program cache. The lap's
        one read-only Room is opened and closed by ``_lap``: zero idle descriptors survive a lap."""
        if self.programs is None:
            return None
        if self.programs is not _DEFAULT_ROOM_PROGRAMS:
            raw = self.programs() if callable(self.programs) else self.programs
            return raw if isinstance(raw, MappingProxyType) else MappingProxyType(
                {core: _freeze(value) for core, value in (raw or {}).items()})
        if cid is None or room is None:
            # No store file: never serve a previously cached answer; publish the empty truth.
            lost = self._room_store_id is not None or bool(self._programs_cache)
            self._reset_room()
            if lost:
                self._room_generation += 1
            self._programs_cache = {}
            return MappingProxyType(self._programs_cache)
        try:
            if self._room_store_id != cid:
                self._reset_room()
            self._room_store_id = cid
            kinds = _program_card_event_kinds()
            if self._room_cursor is None or self._programs_cache is None:
                # Anchor the cursor BEFORE the drain: an event committed during the drain is already
                # reflected in the drained answer, and anything committed after the head is seen next lap.
                head_ans = room.changes(since=0, limit=1, kinds=kinds)
                if not isinstance(head_ans, dict) or not head_ans.get('ok'):
                    return self._fail_room()
                raw = _drain_room_programs(room)
                if raw is None:
                    return self._fail_room()
                self._programs_cache = {core: _freeze(value) for core, value in raw.items()}
                self._room_cursor = int(head_ans['data']['head'])
                self._room_events_ready = True
                self._room_generation += 1
                self._seal_queue_events_seen += 1
                self._seal_ledger_events_seen += 1
                self._card_record_events_seen += 1
                return MappingProxyType(self._programs_cache)
            changed_handles: set[str] = set()
            while True:
                ev_ans = room.changes(since=self._room_cursor, limit=200, kinds=kinds)
                if not isinstance(ev_ans, dict) or not ev_ans.get('ok'):
                    return self._fail_room()
                data = ev_ans.get('data') or {}
                if data.get('reset') or int(data['head']) < self._room_cursor:
                    raw = _drain_room_programs(room)
                    if raw is None:
                        return self._fail_room()
                    self._programs_cache = {core: _freeze(value) for core, value in raw.items()}
                    self._room_cursor = int(data['head'])
                    self._room_events_ready = True
                    self._room_generation += 1
                    self._seal_queue_events_seen += 1
                    self._seal_ledger_events_seen += 1
                    self._card_record_events_seen += 1
                    return MappingProxyType(self._programs_cache)
                events = ev_ans.get('items') or ()
                for event in events:
                    if not isinstance(event, dict):
                        continue
                    program = event.get('program')
                    if isinstance(program, str) and program:
                        changed_handles.add(program)
                    ev_kind = event.get('kind')
                    if ev_kind == 'prog.seal_request_changed':
                        self._seal_queue_events_seen += 1
                    elif ev_kind in ('prog.sealed', 'prog.reopened'):
                        self._seal_ledger_events_seen += 1
                    elif ev_kind in ('prog.record_changed', 'prog.wait_changed',
                                     'prog.card_changed', 'prog.owed_changed', 'prog.report_changed'):
                        self._card_record_events_seen += 1
                if ev_ans.get('has_more'):
                    nxt = ev_ans.get('next_cursor')
                    self._room_cursor = int(nxt if nxt is not None else events[-1]['id'])
                else:
                    self._room_cursor = int(data['head'])
                    break
            self._room_events_ready = True
            if not changed_handles:
                return MappingProxyType(self._programs_cache)
            updated = dict(self._programs_cache)
            for chunk in _chunked(sorted(changed_handles), 200):
                answer = room.programs(handles=chunk, include_sealed=True, limit=max(len(chunk), 20))
                _raise_if_migration_pending(answer)
                if not isinstance(answer, dict) or not answer.get('ok'):
                    return self._fail_room()
                found = {item.get('program'): item for item in answer.get('items') or ()
                         if isinstance(item, dict) and isinstance(item.get('program'), str)}
                for handle in chunk:
                    item = found.get(handle)
                    core = _core_of_handle(handle)
                    if item is not None:
                        updated[core] = _freeze(_room_program_item(item))
                    else:
                        updated.pop(core, None)
            if updated != self._programs_cache:
                self._programs_cache = updated
                self._room_generation += 1
            return MappingProxyType(self._programs_cache)
        except ProgNotMigrated:
            self._reset_room()
            raise
        except pane_room.ROOM_READ_ERRORS:
            return self._fail_room()

    def _lap(self):
        """Use one read-only Room per lap; store loss clears Card facts without losing cached star membership."""
        previous = self._current
        cards_mark = _cards_mark(self.cards)
        pins_mark, pins_now = _pins_state(self.pins)
        rows_mark = _evidence_rows_mark(self.evidence)
        ledger_mark = _ledger_mark(self.evidence)
        custom_programs = self.programs is not None and self.programs is not _DEFAULT_ROOM_PROGRAMS
        seal_events_before = (self._seal_queue_events_seen, self._seal_ledger_events_seen)
        # One read-only Room per lap, shared by the program follower and ProgramCards.all's typed
        # card/Owed/report batch, and closed in the outer finally: zero idle descriptors between laps.
        cid = pane_room.store_identity()
        room = pane_room.open_room() if cid is not None else None
        try:
            programs_now = self._programs(cid, room)
            if custom_programs:
                programs_dirty = (programs_now is not None
                                  and (not self._built_once or programs_now != self._programs_cache))
            else:
                programs_dirty = (programs_now is not None
                                  and (not self._built_once or self._room_generation != self._room_generation_seen))
            seals_forced = (self._seal_queue_events_seen, self._seal_ledger_events_seen) != seal_events_before
            if not custom_programs and self._room_events_ready and self._default_ledger:
                ledger_mark = ('room', self._room_store_id, self._seal_ledger_events_seen)

            cards_dirty = (not self._built_once
                           or (room is None and bool(self._cards_cache))
                           or self._card_record_events_seen != self._card_record_events_built
                           or cards_mark is _UNMARKED or cards_mark != self._cards_mark)
            pins_dirty = (not self._built_once or pins_mark is _UNMARKED or pins_mark != self._pins_mark)
            rows_dirty = (not self._built_once or rows_mark is _UNMARKED or not _same_rows_mark(rows_mark, self._rows_mark))
            ledger_dirty = (not self._built_once or ledger_mark is _UNMARKED or ledger_mark != self._ledger_mark)

            _builder_ctx.active = True
            _builder_ctx.room_seals_witness = (
                (self._room_store_id, self._seal_ledger_events_seen, self._seal_queue_events_seen)
                if (not custom_programs and self._room_events_ready) else None
            )
            try:
                seals_raw = self.seals() if self.seals else None
                if isinstance(seals_raw, dict) and seals_raw.get('_cached_seals'):
                    seals_token = seals_raw['token']
                    seals_dirty = seals_forced or (not self._built_once or seals_token != self._seals_token)
                    seals_norm = self._seals_norm_cache if not seals_dirty else _normalize_seals(seals_raw)
                else:
                    seals_token = None
                    seals_norm = _normalize_seals(seals_raw)
                    seals_dirty = seals_forced or (not self._built_once or seals_norm != self._seals_norm_cache)

                quiet_crossed = (previous.next_quiet_crossing is not None
                                 and time.time() >= previous.next_quiet_crossing)

                # Room.programs is an input of its own: an idle lap that changed nothing returns at once.
                inputs_moved = (cards_dirty or pins_dirty or rows_dirty or ledger_dirty or seals_dirty
                                or programs_dirty)
                if not inputs_moved and not quiet_crossed:
                    if self.programs is not None:
                        return  # The same canonical program input already carries every pause.
                    if callable(self._pauses_fn):
                        pauses_val = self._pauses_fn(self._pauses_cores or set()) or {}
                    else:
                        pauses_val = self._pauses_fn or {}
                    pauses_frozen = pauses_val if isinstance(pauses_val, MappingProxyType) else _freeze(pauses_val)
                    if pauses_frozen == self._pauses_cache:
                        return
                    # Pauses changed alone; fall through to reproject with cached other inputs.
                    self._pauses_cache = pauses_frozen
                    pauses_arg = pauses_frozen
                else:
                    pauses_arg = self._pauses_fn

                if cards_dirty:
                    # Typed truth only: one ProgramCards.all batch (Room.cards, Room.owed,
                    # Room.reports and ProgRecords.card_locals_many) on this lap's own Room.
                    # A store that cannot be read answers an empty card set, never stale JSON.
                    raw_cards = self.cards.all(room=room) if room is not None else {}
                    self._cards_cache = {k: _freeze(v) for k, v in raw_cards.items()}
                    if room is not None:
                        self._cards_mark = cards_mark
                        self._card_record_events_built = self._card_record_events_seen
                if pins_dirty:
                    if pins_now is not None:
                        raw_pins = pins_now
                    elif (room is None and pins_mark is _UNMARKED
                          and _is_default_fn(getattr(type(self.pins), 'snapshot', None),
                                             'oc_pins', 'SessionPins.snapshot')):
                        # A lost engine also makes its mark reader unavailable.
                        # Keep only the already-published star membership while
                        # clearing Card/program facts to unknown, never a JSON
                        # fallback or a fabricated fresh mark answer.
                        raw_pins = self._pins_cache or {}
                    else:
                        raw_pins = self.pins.all()
                    self._pins_cache = {k: _freeze(v) for k, v in raw_pins.items()}
                    self._pins_mark = pins_mark
                if rows_dirty:
                    self._cores_cache = evidence_cores(self.evidence.snapshot())
                    self._rows_mark = rows_mark
                if ledger_dirty:
                    raw_ledger = self.evidence.ledger()
                    self._ledger_cache = {k: _freeze(v) for k, v in raw_ledger.items()}
                    self._ledger_mark = ledger_mark
                if seals_dirty:
                    self._seals_token = seals_token
                    self._seals_norm_cache = seals_norm
                if programs_dirty:
                    if custom_programs:
                        self._programs_cache = programs_now
                    self._room_generation_seen = self._room_generation

                if inputs_moved or quiet_crossed:
                    cores = (set(self._cards_cache) | set(self._cores_cache) | set(self._ledger_cache)
                             | set(self._seals_norm_cache[0].get('sealed', ())))
                    cores.update(self._seals_norm_cache[0].get('reopened', ()))
                    cores.update(self._seals_norm_cache[1])
                    cores.update(k[len('program:'):] for k in self._pins_cache if k.startswith('program:'))

                    cores.update(self._programs_cache or ())
                    self._pauses_cores = cores
                    pauses_val = ({} if self.programs is not None else
                                  self._pauses_fn(cores) if callable(self._pauses_fn) else (self._pauses_fn or {}))
                    pauses_arg = pauses_val if isinstance(pauses_val, MappingProxyType) else _freeze(pauses_val)
                    self._pauses_cache = pauses_arg

                built = snapshot(self.cards, self.pins, self.evidence, pauses=pauses_arg,
                                 previous=previous, _stored=self._cards_cache, _stars=self._pins_cache,
                                 _ledger=self._ledger_cache,
                                 _programs=self._programs_cache if self.programs is not None else None,
                                 _seals_norm=self._seals_norm_cache)
            finally:
                _builder_ctx.active = False
                _builder_ctx.room_seals_witness = None

            self._built_once = True
            changed = previous is None or any(
                getattr(previous, name) != getattr(built, name)
                for name in ('cores', 'programs', 'card_cores', 'reports', 'pauses', 'seals', 'queue_entries'))
            with self._condition:
                self._current = built if changed else replace(built, as_of=previous.as_of)
                if changed:
                    self._seq += 1
        finally:
            pane_room.close_room(room)

    def pauses(self, cores=None):
        """Pauses in force from the published Room program answer, for one set of cores or every program.

        The publication's pause truth is the canonical Room projection this builder already holds; no
        private pause cache, no second store read, and no request-thread program listing."""
        cache = self._programs_cache
        if not isinstance(cache, (dict, MappingProxyType)):
            return {}
        wanted = None if cores is None else set(cores)
        found = {}
        for core, program in cache.items():
            if wanted is not None and core not in wanted:
                continue
            if not isinstance(program, (dict, MappingProxyType)):
                continue
            pause = program.get('pause')
            if program.get('paused') or _pause_answer(pause):
                found[core] = _plain(pause) if isinstance(pause, (dict, MappingProxyType)) else {}
        return found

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


# @beacon[
#   id=opc-pane@pane_program_cards.progress,
#   slice_labels=opc-cards-reports,opc-programs,opc-pane,
#   kind=ast,
#   comment=One batched read-only Room.cards question for every listed core plus one batched Room.reports read, projected with typed_card; both progress(cores) and progress(cards, cores) share this typed path with no per-core ProgramCards.load, no N+1 Store.reader open and no JSON or prose fallback.,
# ]
def progress(cards, cores=None):
    """Read the listed programs' progress lines and report items in one typed batch.

    ``progress(cores)`` (the App acceptance shape) and ``progress(cards, cores)`` (the server's call)
    are one implementation: Room.cards selects every requested core with an explicit limit sized for
    the whole set, Room.reports answers the reports in one page, and typed_card projects the flat
    rows. The ``cards`` argument is only the caller's existing handle; the typed Room is the truth,
    so no per-core ProgramCards.load and no JSON card cache is read."""
    if cores is None:
        cores = cards
    wanted = list(dict.fromkeys(core_of(core) for core in (cores or ())))
    answer = {'schemaVersion': 1, 'as_of': time.time(), 'progress': {}, 'reports': {}}
    if not wanted:
        return answer
    room = pane_room.open_room()
    if room is None:
        # No readable engine store: fail closed with the store's own error, never an empty cache.
        from engine.room import Room
        room = Room.open()
    try:
        CardsStore.require_migrated(room.store)
        handles = [f'[ap:{core}]' for core in wanted]
        rows = room_items(room.cards(programs=handles, limit=max(1, len(handles))))
        reports = {}
        for item in room_items(room.reports(include_briefs=True, limit=_ALL_ROWS)):
            reports.setdefault(item.get('home_program'), []).append(item)
        for row in rows:
            core = core_of(row['program'])
            card = typed_card(row, owed=[], reports=reports.get(row['program'], []))
            if card.get('progress'):
                answer['progress'][core] = card['progress']
            if card.get('reports'):
                answer['reports'][core] = card['reports']['items']
    finally:
        pane_room.close_room(room)
    return answer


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
