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
from app_room_hub import HubUnavailableError, get_hub
from engine.prog import ProgRecords
from engine.prog.cards import CardsNotMigrated, CardsStore
from engine.store import ProgNotMigrated
from program_cards import GROUPS, QUIET_GRACE, core_of, group

PAUSE_FIELDS = ('since', 'by', 'via', 'why', 'underlying')   # the cards answer's pauses block (U03 2UPBBM §6.8)
_CARD_FILE = re.compile(r'[A-Z0-9]{6}\.json')
_UNMARKED = object()
_builder_ctx = threading.local()


def _is_default_fn(fn, module, qualname):
    return getattr(fn, '__module__', None) == module and getattr(fn, '__qualname__', None) == qualname


def _core_key(handle):
    """One Hub projection key as the local core: an [ap:CORE] handle, or the core as written."""
    return handle[4:-1] if isinstance(handle, str) and handle.startswith('[ap:') and handle.endswith(']') else handle



_REMOTE_FS = frozenset({'9p', 'drvfs', 'cifs', 'fuse.drvfs'})
_fs_type_lock = threading.Lock()
_fs_type_cache: dict[int, str] = {}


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


# @beacon[
#   id=opc-pane@pane_program_cards.cards_mark,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=The one filesystem witness for authored Workflowy card files, for the Hub's card-read gate: a remote 9p/DrvFs folder answers its directory stamp (a ProgramCards._save replaces a file, moving it) and a local filesystem also stamps every CORE.json, so a Hub lap reads cards only when the card folder or a card file actually moved; _UNMARKED marks an in-memory stub with no folder and no witness.,
# ]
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


def _hub_snapshot(snapshot=None):
    """The ready published Hub snapshot (or the supplied immutable publication).

    An object carrying a ``status`` must be ``"ready"``; an unavailable Hub raises the contract error. A
    publication without a status (the cards builder's own frozen Snapshot) is already a published read."""
    snap = snapshot if snapshot is not None else get_hub().snapshot()
    status = getattr(snap, 'status', None)
    if status is not None and status != 'ready':
        raise HubUnavailableError('the App Room Hub has no ready snapshot')
    return snap


def require_prog_migrated(store=None, *, snapshot=None):
    """Fail closed (ProgNotMigrated / CardsNotMigrated) until both typed gates are stamped; strictly read-only.

    The App reads ``HubSnapshot.prog_migrated`` and ``HubSnapshot.cards_migrated`` in RAM (one Hub lap old,
    never a request-thread reader); an unavailable Hub raises ``HubUnavailableError``, a different 503 from
    the migration gate. A supplied engine Store (an injected test store) answers through
    ``ProgRecords.require_migrated`` and ``CardsStore.require_migrated`` directly."""
    if store is not None:
        ProgRecords.require_migrated(store)
        CardsStore.require_migrated(store)
        return True
    snap = _hub_snapshot(snapshot)
    if not getattr(snap, 'prog_migrated', False):
        raise ProgNotMigrated("prog_records migration pending (prog_meta['records_migrated_at'] unset)")
    if not getattr(snap, 'cards_migrated', False):
        raise CardsNotMigrated("prog_cards migration pending (prog_cards_meta['migrated_at'] unset)")
    return True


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


def _queue_as_of(queue):
    clock = getattr(queue, 'clock', None)
    try:
        return float(clock()) if callable(clock) else time.time()
    except Exception:  # noqa: BLE001 — a test clock that refuses its own call never fails the cards answer
        return time.time()


_seal_cache_lock = threading.Lock()
_seal_cache = {'latest': None, 'queue_doc': None, 'scan_as_of': _UNMARKED, 'token': 0,
               'sealed': None, 'reopened': None, 'queue_status': None}


def _hub_seals(latest, queue_doc):
    """The seal bundle from one Hub publication, in RAM: active records, reopened cores and the queue block."""
    sealed = {core: {key: entry.get(key) for key in ('sealed_at', 'seal', 'via')}
              | {'outcome': oc_seal_ledger.outcome(entry)}
              for core, entry in latest.items() if entry.get('state') != 'reopened'}
    reopened = sorted(core for core, entry in latest.items() if entry.get('state') == 'reopened')
    queue = {'paused': _plain(queue_doc.get('paused')),
             'entries': [_plain(entry) for entry in queue_doc.get('entries') or ()]}
    return sealed, reopened, queue


# @beacon[
#   id=opc-pane@pane_program_cards.seal_block,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=The cards and /api/program-seal answer's seal facts from the App Room Hub publication in RAM: HubSnapshot.seals_latest's active records (reopened cores listed for Seal again) and HubSnapshot.seal_queue's paused/entries block, never oc_seal_ledger.latest() or a store read; the builder's lap passes its own snapshot through _builder_ctx so one publication agrees with itself. Never a Workflowy read. Reuses the cached projection while the Hub's seal and queue objects and the scan's as-of stand; a pre-migration publication raises ProgNotMigrated (the route's 503) and an unavailable Hub raises HubUnavailableError (HTTP 503, never an empty seal set).,
# ]
def seal_block(owner, *, default_queue=None, default_scan=None, snapshot=None):
    """The ten-second answer's seal facts: every sealed program (the index), the reopened ones (Seal again),
    and the queue. Never a store or Workflowy read: the Hub's frozen seals_latest and seal_queue in RAM."""
    queue = getattr(owner, 'seal_queue', None) or default_queue
    scan = getattr(owner, 'seal_scan', None) or default_scan
    snap = snapshot if snapshot is not None else getattr(_builder_ctx, 'snapshot', None)
    snap = _hub_snapshot(snap)
    if getattr(snap, 'prog_migrated', True) is False:
        raise ProgNotMigrated("prog_records migration pending (prog_meta['records_migrated_at'] unset)")
    latest = getattr(snap, 'seals_latest', None)
    latest = latest if hasattr(latest, 'items') else {}
    queue_doc = getattr(snap, 'seal_queue', None)
    queue_doc = queue_doc if hasattr(queue_doc, 'items') else {}
    scan_as_of = _scan_as_of(scan)
    with _seal_cache_lock:
        # Content equality, not identity: every Hub publication freezes fresh proxies of unchanged data, so an
        # identity key would miss on every lap; these two mappings change only when seals or the queue do.
        if (_seal_cache['latest'] == latest and _seal_cache['queue_doc'] == queue_doc
                and _seal_cache['scan_as_of'] == scan_as_of):
            if getattr(_builder_ctx, 'active', False):
                return {'_cached_seals': True, 'token': _seal_cache['token'],
                        'sealed': _seal_cache['sealed'], 'reopened': _seal_cache['reopened'],
                        'queue': _seal_cache['queue_status'], 'scan_as_of': _seal_cache['scan_as_of']}
            q_copy = _plain(_seal_cache['queue_status'])
            if q_copy is not None:
                q_copy['as_of'] = _queue_as_of(queue)
            return {'sealed': _plain(_seal_cache['sealed']), 'reopened': list(_seal_cache['reopened']),
                    'queue': q_copy, 'scan_as_of': _seal_cache['scan_as_of']}
    sealed, reopened, q_base = _hub_seals(latest, queue_doc)
    q_status = {**q_base, 'as_of': _queue_as_of(queue)}
    frozen_sealed = _freeze(sealed)
    frozen_reopened = tuple(reopened)
    frozen_queue = _freeze(q_base)
    with _seal_cache_lock:
        _seal_cache.update(latest=latest, queue_doc=queue_doc, scan_as_of=scan_as_of,
                           token=_seal_cache['token'] + 1, sealed=frozen_sealed, reopened=frozen_reopened,
                           queue_status=frozen_queue)
        token = _seal_cache['token']
    if getattr(_builder_ctx, 'active', False):
        return {'_cached_seals': True, 'token': token, 'sealed': frozen_sealed,
                'reopened': frozen_reopened, 'queue': frozen_queue, 'scan_as_of': scan_as_of}
    return {'sealed': sealed, 'reopened': reopened, 'queue': q_status, 'scan_as_of': scan_as_of}


def _pause_answer(pause):
    """Whether a pause projection belongs in the cards answer: in force, or explicitly unreadable."""
    return (isinstance(pause, (dict, MappingProxyType))
            and (bool(pause.get('in_force')) or 'unknown' in pause))


def _starred(snapshot, key):
    """Whether the Hub's published stars projection holds this wire key (active entry)."""
    kind = (getattr(snapshot, 'marks', None) or {}).get('stars')
    entries = getattr(kind, 'entries', None)
    return hasattr(entries, 'get') and entries.get(key) is not None


def _core_in_universe(identity, cards, evidence, scan, snapshot=None):
    """Check whether one paused core belongs to the cards answer's universe without a store read."""
    folder = getattr(cards, 'folder', None)
    if folder is not None:
        try:
            if (Path(folder) / f'{identity}.json').exists():
                return True
        except OSError:
            pass
    else:
        stored = getattr(snapshot, 'cards_by_program', None)
        if hasattr(stored, 'get') and stored.get(identity) is not None:
            return True
    if _starred(snapshot, 'program:' + identity):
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


def _hub_pauses(owner, cards, evidence, core, default_scan, *, snapshot=None):
    """Pauses in force from the Hub publication in RAM: one program's, or the cards universe's."""
    snap = getattr(_builder_ctx, 'snapshot', None) or snapshot
    if snap is None:
        snap = get_hub().snapshot()
    if getattr(snap, 'status', None) != 'ready':
        raise HubUnavailableError("; ".join(getattr(snap, 'reasons', ()) or ("engine room unavailable",)))
    source = getattr(snap, 'pauses_by_program', None)
    if not hasattr(source, 'items'):
        return {}
    if core:
        pause = source.get(core)
        return {core: _plain(pause)} if _pause_answer(pause) else {}
    scan = getattr(owner, 'seal_scan', None) or default_scan
    return {_core_key(identity): _plain(pause) for identity, pause in source.items()
            if _pause_answer(pause) and _core_in_universe(_core_key(identity), cards, evidence, scan, snap)}


def _reader_takes_cores(reader):
    """Whether a custom pause reader still takes the sorted core list (the App's reader takes none)."""
    code = getattr(reader, '__code__', None)
    return code is None or code.co_argcount > 0


# @beacon[
#   id=opc-pane@pane_program_cards.pauses,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=Program Core's pauses in force for one program or the cards universe: strictly the published SnapshotBuilder Hub program snapshot when a builder is wired, else the App Room Hub snapshot's RAM pauses_by_program projection over the cards universe — never a private pause cache, a direct index reach or a store read; a custom injected reader answers sorted(cores) (or the App's whole-mapping reader, filtered here), and the App hands program_cards.pauses its snapshot so oc_meta.open_meta is never opened.,
# ]
def pauses(owner, cards, pins, evidence, core=None, *, default_reader=None, default_scan=None, snapshot=None):
    """Program Core's pauses in force (U03 [ap:2UPBBM] §5.4) for one program, or every program the cards answer and
    the rows can show: the local cards' file names, the starred programs, the session universe's and the status scan's.
    The production paths read the Hub's canonical pause projection through the published SnapshotBuilder or the Hub
    snapshot in RAM; {} when the Hub cannot answer: no pause is shown, never one guessed."""
    reader = getattr(owner, 'pause_reader', None) or default_reader
    builder = getattr(owner, 'program_card_snapshot', None) or getattr(owner, 'program_cards_builder', None)
    if reader is None or _is_default_fn(reader, 'program_cards', 'pauses'):
        found = (builder.pauses(cores={core} if core else None) if builder is not None else
                 _hub_pauses(owner, cards, evidence, core, default_scan, snapshot=snapshot))
        return found if getattr(_builder_ctx, 'active', False) else _plain(found)
    cores = {core} if core else set()
    if not core:
        try:
            with os.scandir(cards.folder) as names:
                cores.update(entry.name[:-5] for entry in names if _CARD_FILE.fullmatch(entry.name))
        except (AttributeError, OSError):
            pass  # no local cards folder: the other sources still name every program the rows can show
        snap = snapshot if snapshot is not None else get_hub().snapshot()
        kind = (getattr(snap, 'marks', None) or {}).get('stars')
        entries = getattr(kind, 'entries', None)
        if hasattr(entries, 'items'):
            cores.update(key[len('program:'):] for key in entries if key.startswith('program:'))
        cores.update(row['program'] for side in evidence.snapshot() for row in side
                     if isinstance(row.get('program'), str))
        scan = getattr(owner, 'seal_scan', None) or default_scan
        cores.update(row['core'] for row in _scan_cores_ref(scan)
                     if isinstance(row, dict) and isinstance(row.get('core'), str))
    try:
        if _reader_takes_cores(reader):
            return reader(sorted(cores)) or {}
        found = reader() or {}
        return {identity: _plain(value) for identity, value in found.items()
                if _core_key(identity) in cores and _pause_answer(value)}
    except HubUnavailableError:
        raise
    except Exception:  # noqa: BLE001 — a custom non-engine display reader has no pause evidence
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


# @beacon[
#   id=opc-pane@evidence_cores,
#   slice_labels=opc-programs,
#   kind=ast,
#   comment=The program cores the live-universe evidence names, for core discovery only: liveness, quiet time, pause and lifecycle come from the Hub's Room.programs projection, never from these rows.,
# ]
def evidence_cores(evidence_snapshot):
    """The program cores the live-universe evidence names, for membership and core discovery only.

    Liveness, quiet time, pause and lifecycle are NOT taken from these rows: the Hub's Room program answer
    owns them (W1-F2 A2, Lead correction), so an evidence row can never become a second program verdict."""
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
#   comment=The builder joins the Hub's canonical Room program work pause and lifecycle with the Hub's typed SQLite cards (Owed, reports, passive Seal request), stars, seals and queue; Room names and kinds fill only missing authored display fields. Reuse cached inputs unchanged core witnesses and quiet-grace deadlines; resident process presence never proves work and HTTP requests never build snapshots.,
# ]
def snapshot(cards, pins, evidence, *, pauses=None, seals=None, previous=None, programs=None,
             _stored=None, _stars=None, _ledger=None, _programs=None, _seals_norm=None):
    """Build one immutable projection on the builder thread; project changed cores only.

    ``_programs`` is the Hub's canonical program answer ({core: {turn_live, quiet_since, pause,
    lifecycle}}) and is the only source for those four facts; ``pauses`` is used only when the
    owner wired no program answer. The input witness contains exactly the facts the card rule reads,
    and the quiet grace is also a fact. No published object is mutated."""
    from engine.meta import rules
    stored = get_hub().program_cards_all() if _stored is None else _stored
    stars = get_hub().marks_document("stars")["entries"] if _stars is None else _stars
    ledger = ({k: _plain(v) for k, v in get_hub().require_ready().seals_latest.items()}
              if _ledger is None else _ledger)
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
#   comment=One builder joins the Hub's immutable RAM publication of typed SQLite cards (Owed, reports, passive Seal), stars, seals, queue and canonical Room program projections (including missing display names and kinds) with in-process evidence rows and seal scan: zero SQLite polling, zero Room follower, zero idle reads. It projects changed inputs only (object-identity change marks), skips full snapshot rebuilds when projected card fields did not move, and publishes one immutable revision for every tab; canonical pause and lifecycle never come from private tables and unchanged inputs retain quiet-grace memoization and request-thread separation. An unavailable Hub keeps the last publication; require_prog_migrated answers the Hub's 503 and both migration gates separately.,
# ]
class SnapshotBuilder:
    """The sole snapshot writer; HTTP readers take a pointer and copy at most 100 cores."""
    def __init__(self, cards, pins, evidence, *, pauses=None, seals=None, interval=1, programs=None,
                 snapshot=None):
        self.cards, self.pins, self.evidence = cards, pins, evidence
        self._pauses_fn, self.seals, self.interval = pauses, seals, interval
        # The canonical program answer (turn_live, quiet_since, pause, lifecycle). None reads the App Room Hub's
        # frozen programs_by_handle each lap; a test may inject a focused answer.
        self.programs = programs
        # None reads get_hub().snapshot() each lap; a test may inject one frozen publication.
        self._snapshot_source = snapshot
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
        self._cards_obj, self._cards_cache = None, None
        self._stars_obj, self._pins_cache = None, None
        self._rows_mark, self._cores_cache = _UNMARKED, None
        self._ledger_obj, self._ledger_cache = None, None
        # An injected ledger (a test's rows or the retired oc_seal_ledger.read) is called as before; with none
        # the Hub's frozen seals_latest is the one ledger (production's UniverseEvidence carries no reader).
        ledger_fn = getattr(evidence, 'ledger', None)
        self._ledger_injected = callable(ledger_fn) and not _is_default_fn(ledger_fn, 'oc_seal_ledger', 'read')
        self._programs_obj, self._programs_cache = None, None
        self._seals_token, self._seals_norm_cache = None, None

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

    def _snapshot(self):
        """This lap's frozen publication: the injected one, or the App Room Hub's current pointer read."""
        return self._snapshot_source if self._snapshot_source is not None else get_hub().snapshot()

    def _programs(self, publication):
        """The canonical program answer for this lap, frozen: the Hub's RAM mapping, or an injected one.

        The Hub's ``programs_by_handle`` is keyed by the canonical ``[ap:CORE]`` handle; the caller normalizes
        it to local core keys once, only when its object changes."""
        if self.programs is not None:
            raw = self.programs() if callable(self.programs) else self.programs
            if isinstance(raw, MappingProxyType):
                return raw
            return MappingProxyType({core: _freeze(value) for core, value in (raw or {}).items()})
        raw = getattr(publication, 'programs_by_handle', None)
        return raw if hasattr(raw, 'items') else MappingProxyType({})

    def _lap(self):
        """Run one lap over the Hub publication and the local RAM writers: no SQLite read, no Room follower."""
        previous = self._current
        publication = self._snapshot()
        if getattr(publication, 'status', None) != 'ready':
            return                        # keep the last publication; the route answers the Hub's 503
        custom_programs = self.programs is not None
        programs_raw = self._programs(publication)
        cards_now = getattr(publication, 'cards_by_program', None)
        cards_now = cards_now if hasattr(cards_now, 'items') else {}
        kind = (getattr(publication, 'marks', None) or {}).get('stars')
        stars_now = getattr(kind, 'entries', None)
        stars_now = stars_now if hasattr(stars_now, 'items') else {}
        seals_now = getattr(publication, 'seals_latest', None)
        seals_now = seals_now if hasattr(seals_now, 'items') else {}
        rows_mark = _evidence_rows_mark(self.evidence)
        hub_ledger = not custom_programs and not self._ledger_injected
        if hub_ledger:
            ledger_dirty = not self._built_once or seals_now != self._ledger_obj
            ledger = (seals_now if ledger_dirty else self._ledger_cache)
        else:
            ledger_dirty = True
            ledger = self.evidence.ledger()

        _builder_ctx.active = True
        _builder_ctx.snapshot = publication
        try:
            seals_raw = self.seals() if self.seals else None
            if isinstance(seals_raw, dict) and seals_raw.get('_cached_seals'):
                seals_token = seals_raw['token']
                seals_dirty = not self._built_once or seals_token != self._seals_token
                seals_norm = self._seals_norm_cache if not seals_dirty else _normalize_seals(seals_raw)
            else:
                seals_token = None
                seals_norm = _normalize_seals(seals_raw)
                seals_dirty = not self._built_once or seals_norm != self._seals_norm_cache

            if custom_programs:
                programs_dirty = not self._built_once or programs_raw != self._programs_cache
                programs_now = programs_raw
            else:
                programs_dirty = not self._built_once or programs_raw != self._programs_obj
                programs_now = (_freeze({_core_key(handle): row for handle, row in programs_raw.items()})
                                if programs_dirty else self._programs_cache)
            cards_dirty = not self._built_once or cards_now != self._cards_obj
            pins_dirty = not self._built_once or stars_now != self._stars_obj
            rows_dirty = (not self._built_once or rows_mark is _UNMARKED
                          or not _same_rows_mark(rows_mark, self._rows_mark))

            quiet_crossed = (previous.next_quiet_crossing is not None
                             and time.time() >= previous.next_quiet_crossing)

            # Every input is an object of its own: an idle lap that changed nothing returns at once.
            inputs_moved = (cards_dirty or pins_dirty or rows_dirty or ledger_dirty or seals_dirty
                            or programs_dirty)
            if not inputs_moved and not quiet_crossed:
                return  # every input, the canonical program pauses included, is unchanged

            if cards_dirty:
                self._cards_cache = {k: _freeze(v) for k, v in cards_now.items()}
                self._cards_obj = cards_now
            if pins_dirty:
                self._pins_cache = {k: _freeze(v) for k, v in stars_now.items()}
                self._stars_obj = stars_now
            if rows_dirty:
                self._cores_cache = evidence_cores(self.evidence.snapshot())
                self._rows_mark = rows_mark
            if ledger_dirty:
                self._ledger_cache = {k: _freeze(v) for k, v in ledger.items()}
                self._ledger_obj = seals_now
            if seals_dirty:
                self._seals_token = seals_token
                self._seals_norm_cache = seals_norm
            if programs_dirty:
                self._programs_cache = programs_now
                self._programs_obj = programs_raw

            if inputs_moved or quiet_crossed:
                cores = (set(self._cards_cache) | set(self._cores_cache) | set(self._ledger_cache)
                         | set(self._seals_norm_cache[0].get('sealed', ())))
                cores.update(self._seals_norm_cache[0].get('reopened', ()))
                cores.update(self._seals_norm_cache[1])
                cores.update(k[len('program:'):] for k in self._pins_cache if k.startswith('program:'))

                cores.update(self._programs_cache or ())
                pauses_arg = {}

            built = snapshot(self.cards, self.pins, self.evidence, pauses=pauses_arg,
                             previous=previous, _stored=self._cards_cache, _stars=self._pins_cache,
                             _ledger=self._ledger_cache,
                             _programs=self._programs_cache,
                             _seals_norm=self._seals_norm_cache)
        finally:
            _builder_ctx.active = False
            _builder_ctx.snapshot = None

        self._built_once = True
        changed = previous is None or any(
            getattr(previous, name) != getattr(built, name)
            for name in ('cores', 'programs', 'card_cores', 'reports', 'pauses', 'seals', 'queue_entries'))
        with self._condition:
            self._current = built if changed else replace(built, as_of=previous.as_of)
            if changed:
                self._seq += 1

    def pauses(self, cores=None):
        """Pauses in force from the published Hub program answer, for one set of cores or every program.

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
#   comment=The listed programs' progress and home/secondary report items from the App Room Hub's published typed cards_by_program in RAM (or a passed cards-builder publication's projected programs); accepts both progress(cores) and progress(cards, cores) shapes with zero per-core Store.reader() opens and zero JSON fallback; an unavailable Hub raises HubUnavailableError (HTTP 503).,
# ]
def progress(cards, cores=None, *, snapshot=None):
    """Read the listed programs' progress and report items from the published Hub cards (RAM).

    Accepts both ``progress(cores)`` and ``progress(cards, cores)``. ``progress`` and ``reports`` come
    from the Hub's published typed ``cards_by_program`` in RAM (or a passed builder Snapshot); an
    unavailable Hub raises ``HubUnavailableError``; there is zero per-core Store.reader() and zero JSON read."""
    if cores is None:
        cores = cards
    snap = _hub_snapshot(snapshot)
    cards_map = getattr(snap, 'cards_by_program', None)
    programs_map = getattr(snap, 'programs', None)
    lines, reports = {}, {}
    for core in (cores or ()):
        identity = core_of(core)
        card = cards_map.get(identity) if hasattr(cards_map, 'get') else None
        if card is not None:
            if card.get('progress'):
                lines[identity] = _plain(card['progress'])
            report_doc = card.get('reports')
            if isinstance(report_doc, (dict, MappingProxyType)) and report_doc.get('items'):
                reports[identity] = _plain(report_doc['items'])
            continue
        program = programs_map.get(identity) if hasattr(programs_map, 'get') else None
        if isinstance(program, (dict, MappingProxyType)):
            if program.get('progress'):
                lines[identity] = _plain(program['progress'])
            report_doc = program.get('reports')
            if isinstance(report_doc, (dict, MappingProxyType)) and report_doc.get('items'):
                reports[identity] = _plain(report_doc['items'])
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
                                             f'[ap:{core}]', source='fresh',
                                             room_evidence=get_hub().require_ready()), timeout=seconds)
            return 'checked'
        except Exception:
            return 'unavailable'

    return asyncio.run(read())
