"""The observer's shadow view ([ap:NQ6Z23] §5.6): ``Runtime.reconcile_owned`` run on a read-only snapshot.

The observer's worker process opens one read transaction on ``host.sqlite3``, runs the one observe-and-reconcile
sequence on a :class:`ShadowStore` over it, and turns what the sequence wrote into frames for the host loop to apply.
A shadow run writes nothing, to the database or to any file: every effect of the sequence goes through the view's
store (``agy_put``, ``agy_raw_append``, ``agy_file_put``), and here each only buffers. Reads see the snapshot overlaid
with the job's own puts, in the order the live store would hold them.

This module is the worker's; the host loop imports only :func:`value_digest`.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
import sqlite3

from .agy_delivery import Delivery
from . import agy_control, agy_reads, host_enums
from .agy_lifecycle import LifecycleTranscript
from .store import AGY_KINDS, agy_execution_facts, agy_order_facts

PAGE_ROWS = 199                 # one observation page: at most 199 new rows ...
PAGE_BYTES = 512 * 1024         # ... and 512 KiB of new transcript (§5.6 step 2)
FRAME_PUTS = 200                # a frame: the next whole units up to 200 puts ...
FRAME_BYTES = 1024 * 1024       # ... and 1 MiB of bodies and file bytes; a larger unit is a frame by itself
_ABSENT = object()
_OVERLAY_BASE = 1 << 62         # overlaid rows sort after every snapshot rowid, as INSERT OR REPLACE moves them


def value_digest(record, key):
    """The digest of one record key's value, as the frame guard compares it: canonical JSON, or absent."""
    if key not in record:
        return hashlib.sha256(b'\x00absent').hexdigest()
    text = json.dumps(record[key], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


# @beacon[
#   id=opc-neon-host@ShadowStore,
#   slice_labels=opc-neon-host,opc-host-store,
#   kind=ast,
#   comment=Overlay canonical typed Neon control reads in one read-only snapshot and buffer prepared puts, native byte-index facts and file effects for the observer; no native body copy or legacy-table fallback is read or written.,
# ]
class ShadowStore:
    """The Store surface the sequence uses, over one read-only snapshot, with every effect buffered.

    ``log`` keeps the effects in the sequence's own write order, each tagged with its phase: ``observation`` until
    the view's transcript has observed, ``effects`` after it. :func:`plan` turns the log into units and frames."""

    def __init__(self, path):
        self.path = Path(path)
        self.db = sqlite3.connect(f'file:{self.path}?mode=ro', uri=True, isolation_level=None,
                                  check_same_thread=False)
        self.db.execute('BEGIN')  # one read transaction: every read below sees one commit
        self.overlay = {}        # (kind, host_uuid, key) -> (order, text): the job's own puts
        self.order = 0
        self.log = []            # ('put', phase, kind, host_uuid, key) | ('raw', phase, path, offset, data) | ('file', phase, path, data)
        self.files = {}          # path -> bytes a buffered create would write
        self.phase = 'observation'
        self.observation = None  # what the observation step left: see ObservedTranscript.observe

    def close(self):
        """End the read transaction and the connection: the job's snapshot is no longer held."""
        try:
            self.db.execute('ROLLBACK')
        except sqlite3.Error:
            pass
        self.db.close()

    def records_version(self, host_uuid):
        row = self.db.execute('SELECT records_version FROM agy_versions WHERE host_uuid=?', (host_uuid,)).fetchone()
        return None if row is None else row[0]

    def stored_text(self, kind, host_uuid, key=''):
        return agy_reads.record_text(self.db, kind, host_uuid, key)

    def current_text(self, kind, host_uuid, key=''):
        entry = self.overlay.get((kind, host_uuid, str(key)))
        return entry[1] if entry is not None else self.stored_text(kind, host_uuid, key)

    # The Store surface the sequence reads and writes.

    def agy_get(self, kind, host_uuid, key=''):
        text = self.current_text(kind, host_uuid, key)
        return json.loads(text) if text is not None else None

    def agy_records(self, kind, host_uuid=None):
        rows = [(rowid, agy_control.text(body)) for rowid, owner, key, body in agy_reads.record_rows(
            self.db, kind, host_uuid)
                if (kind, owner, key) not in self.overlay]
        rows += [(_OVERLAY_BASE + order, text) for (k, owner, key), (order, text) in self.overlay.items()
                 if k == kind and (host_uuid is None or owner == host_uuid)]
        return [json.loads(text) for _, text in sorted(rows, key=lambda row: row[0])]

    def agy_put(self, kind, host_uuid, body, key=''):
        if kind not in AGY_KINDS:
            raise ValueError('unsupported Antigravity record kind')
        key = str(key)
        session = body if kind == 'execution' else self.agy_get('execution', host_uuid) or {}
        item = agy_control.encode(kind, host_uuid, key, body, generation=session.get('generation'))
        text = item.text
        if self.current_text(kind, host_uuid, key) == text:
            return  # the live store's write-on-change: no statement, no move
        self.order += 1
        self.overlay[(kind, host_uuid, key)] = (self.order, text)
        self.log.append(('put', self.phase, kind, host_uuid, key))

    def agy_index_entries(self, host_uuid, entries):
        """Buffer byte coordinates only; they travel with the observation unit, not as native puts."""
        for entry in entries:
            facts = agy_order_facts(entry)
            if facts is not None:
                self.log.append(('order', self.phase, host_uuid, facts))

    def agy_raw_append(self, path, offset, data):
        self.log.append(('raw', self.phase, str(path), offset, bytes(data)))

    def agy_file_put(self, path, data, *, exclusive=False):
        """``immutable``'s compare happens here, in the worker: an existing original with these bytes is accepted
        with no file effect; different bytes fail as the live store fails; an absent one is a buffered create."""
        path, data = Path(path), bytes(data)
        held = self.files.get(str(path))
        if held is None and path.exists():
            if path.read_bytes() != data:
                raise ValueError('immutable result artifact differs from its committed bytes')
            return False
        if held is not None:
            if held != data:
                raise ValueError('immutable result artifact differs from its committed bytes')
            return False
        self.files[str(path)] = data
        self.log.append(('file', self.phase, str(path), data))
        return True

    @contextmanager
    def batch(self, defer_sync=False):
        yield  # a shadow run commits nothing; the frames are the transactions

    def commit(self):
        pass


class ObservedTranscript(LifecycleTranscript):
    """The view's transcript: one observation page, and the record keys that step changed.

    It observes a page at a time (``PAGE_ROWS``, ``PAGE_BYTES``) and records the execution record as it was before
    and after the observation step, so the keys that step changed are found by comparison, never listed by hand."""

    def observe(self, payload, *, arrival=None, max_rows=PAGE_ROWS, max_bytes=PAGE_BYTES):
        before = copy.deepcopy(self.record)
        try:
            return super().observe(payload, arrival=arrival, max_rows=max_rows, max_bytes=max_bytes)
        finally:
            store = self.store
            store.observation = {
                'record_before': before, 'record_after': copy.deepcopy(self.record),
                'stat': getattr(self, 'last_stat', None),
                'texts': {key: store.overlay[key][1] for key in store.overlay}}
            store.phase = 'effects'


def shadow_view(store, record, hook_reference):
    """``Runtime.reconcile_owned``'s view for the observer ([ap:NQ6Z23] §5.6): the execution's current generation as
    stored in the job's snapshot, over a :class:`ShadowStore`. Its transcript observes one page and notes the record
    keys that step changed; its ``Delivery`` creates no folder; its ``save`` is ``Native.save``'s write, buffered."""
    from .antigravity import ReconcileView, terminal_error

    def save():
        if record.get('terminal_error'):
            record['terminal_error'] = terminal_error(record['terminal_error'])
        store.agy_put('execution', record['host_uuid'], record)

    return ReconcileView(sid=record['host_uuid'], record=record, store=store,
                         transcript=ObservedTranscript(store, record), delivery=Delivery(store, record, create=False),
                         hook_reference=hook_reference, save=save)


def _record_keys(before, after):
    """The keys whose value differs between two records, in ``after``'s order, then the keys ``after`` lost."""
    changed = [key for key in after if key not in before or value_digest(before, key) != value_digest(after, key)]
    return changed + [key for key in before if key not in after]


def _key_entries(before, after):
    """[(key, old digest, new value JSON or None for a removed key)] for the keys that changed."""
    return [(key, value_digest(before, key),
             None if key not in after else json.dumps(after[key], ensure_ascii=False).encode('utf-8'))
            for key in _record_keys(before, after)]


def changed_puts(store, sid, generation):
    """The job's puts that differ from the snapshot, each at its last write's place in the sequence.

    Answers ``(observation, effects, files)``: the observation step's puts (its native rows, and its source and
    execution record as that step left them), the later puts in write order (the source and the execution record
    excluded: they are the closing unit's), and the buffered file creates in order."""
    last = {}
    for index, entry in enumerate(store.log):
        if entry[0] == 'put':
            last[entry[2:]] = (index, entry[1])
    source_key, record_key = ('source', sid, str(generation)), ('execution', sid, '')
    observation, effects = [], []
    for key, (index, phase) in sorted(last.items(), key=lambda item: item[1][0]):
        text = store.overlay[key][1]
        if text == store.stored_text(*key):
            continue  # equal to the snapshot's body: dropped
        if key in (source_key, record_key):
            continue  # carried by the observation and closing units below
        (observation if phase == 'observation' else effects).append((key, text))
    files = [(entry[2], entry[3]) for entry in store.log if entry[0] == 'file']
    return observation, effects, files


def _source_settled(text):
    source = json.loads(text) if text else {}
    return {key: source.get(key) for key in ('offset', 'pending', 'prefix_ok', 'reconciled', 'reason')}


def nothing_new(store, sid, generation, record):
    """§5.6: a job that brings nothing new applies nothing. Nothing new means no new row and no changed put, with
    the source's offset, pending, prefix_ok, reconciled and reason as stored: only the source's observation stamp
    may differ. (The execution record carries no context report: ``card_body`` computes it, DECISION [ap:MBACWL].)"""
    observation, effects, files = changed_puts(store, sid, generation)
    if observation or effects or files or any(entry[0] in ('raw', 'order') for entry in store.log):
        return False  # a capture append, or a cut of an uncommitted capture tail, is an effect
    stored_source = store.stored_text('source', sid, generation)
    final_source = store.current_text('source', sid, generation)
    if _source_settled(stored_source) != _source_settled(final_source):
        return False
    stored_record = store.stored_text('execution', sid)
    if stored_record is None:
        return False
    return not _record_keys(json.loads(stored_record), record)


class Unit:
    """One indivisible piece of a change set: puts, file creates, the capture append, and record keys."""

    def __init__(self, kind):
        self.kind = kind
        self.puts, self.files, self.raw, self.keys, self.order = [], [], None, [], []

    @property
    def put_count(self):
        return len(self.puts) + len(self.order)

    @property
    def size(self):
        return (sum(len(text.encode('utf-8')) for _, text, _ in self.puts) + sum(len(data) for _, data in self.files)
                + (len(self.raw[2]) if self.raw else 0) + len(agy_control.text(self.order).encode('utf-8')))


def _put(key, text, facts=None):
    return key, text, facts


def plan(store, view, snapshot_record, *, frame_puts=FRAME_PUTS, frame_bytes=FRAME_BYTES):
    """The job's change set as frames ([ap:NQ6Z23] §5.6 step 2): the observation unit, the effect units in the
    sequence's write order, then the closing unit, packed into frames of at most ``frame_puts`` puts and
    ``frame_bytes`` bytes (a larger unit is a frame by itself). Answers a list of frames, each
    ``{'puts': [AgyEncodedPut(...)], 'files': [(path, bytes)], 'raw': (path, offset, bytes) | None,
    'keys': [(key, old digest, new JSON bytes | None)], 'units': [...], 'oversize': bool}``."""
    sid, generation = view.sid, view.record['generation']
    observation, effects, files = changed_puts(store, sid, generation)
    seen = store.observation or {'record_before': snapshot_record, 'record_after': copy.deepcopy(snapshot_record),
                                 'texts': {}}
    source_key, record_key = ('source', sid, str(generation)), ('execution', sid, '')
    stored_source = store.stored_text(*source_key)
    final_source = store.current_text(*source_key)
    final_record = view.record

    # The observation unit: its rows, the capture append of exactly that page's bytes, the source, and the record
    # as the job read it with only the keys that step changed.
    first = Unit('observation')
    first.puts = [_put(key, text) for key, text in observation]
    first.order = [(entry[2], entry[3]) for entry in store.log if entry[0] == 'order']
    raws = [entry for entry in store.log if entry[0] == 'raw']
    if raws:
        _, _, path, offset, data = raws[-1]
        first.raw = (path, offset, data)
    observed_source = seen['texts'].get(source_key)
    observed_record_text = seen['texts'].get(record_key)
    obs_keys = _key_entries(seen['record_before'], seen['record_after'])

    # The effect units, in write order: a result put with the original it names and the call or batch puts that
    # follow it; any other put stands alone.
    units, current = [], None
    originals = dict(files)
    for key, text in effects:
        kind = key[0]
        if kind == 'result':
            current = Unit('effect')
            units.append(current)
            path = json.loads(text).get('artifact_path')
            if path in originals:
                current.files.append((path, originals.pop(path)))
            current.puts.append(_put(key, text))
        elif kind in ('call', 'batch') and current is not None:
            current.puts.append(_put(key, text))
        else:
            current = None
            unit = Unit('effect')
            unit.puts.append(_put(key, text))
            units.append(unit)
    if originals:  # an original no changed result names (the result itself unchanged): it travels first
        unit = Unit('effect')
        unit.files = list(originals.items())
        units.insert(0, unit)

    # The closing unit: the source with reconciled true, the encoded execution record, the keys that changed.
    closing = Unit('closing')
    rest_keys = _key_entries(seen['record_after'], final_record)
    record_text = agy_control.encode('execution', sid, '', final_record).text
    stored_record_text = store.stored_text(*record_key)
    record_facts = agy_execution_facts(final_record)

    single = _fits([first, *units, closing], frame_puts, frame_bytes, extra=_closing_size(
        final_source, stored_source, record_text, stored_record_text))
    if single:
        frame_puts_list = list(first.puts)
        for unit in units:
            frame_puts_list += unit.puts
        if final_source is not None and final_source != stored_source:
            frame_puts_list.append(_put(source_key, final_source))
        if record_text != stored_record_text:
            frame_puts_list.append(_put(record_key, record_text, record_facts))
        frame = {'puts': [_encoded(key, text, generation) for key, text, facts in frame_puts_list],
                 'order': first.order,
                 'files': [item for unit in units for item in unit.files], 'raw': first.raw,
                 'keys': _key_entries(snapshot_record, final_record), 'units': ['observation', 'closing'],
                 'oversize': False}
        if not frame['puts'] and not frame['files'] and not frame['raw'] and not frame['keys'] and not frame['order']:
            return []
        frame['oversize'] = len(frame['puts']) > frame_puts or _frame_size(frame) > frame_bytes
        return [frame]

    # More than one frame: the first frame's source reads reconciled false, so a partial store reads unfinished.
    source = json.loads(observed_source or stored_source or final_source or '{}')
    source['reconciled'] = False
    first.puts.append(_put(source_key, json.dumps(source, ensure_ascii=False)))
    if observed_record_text is not None and observed_record_text != stored_record_text:
        first.puts.append(_put(record_key, observed_record_text, agy_execution_facts(seen['record_after'])))
    first.keys = obs_keys
    if final_source is not None:
        closing.puts.append(_put(source_key, final_source))
    if record_text != stored_record_text:
        closing.puts.append(_put(record_key, record_text, record_facts))
    closing.keys = rest_keys
    frames, packed = [], []
    for unit in [first, *units, closing]:
        if packed and not _fits([*packed, unit], frame_puts, frame_bytes):
            frames.append(_frame(packed, frame_puts, frame_bytes, generation))
            packed = []
        packed.append(unit)
    frames.append(_frame(packed, frame_puts, frame_bytes, generation))
    return frames


def _closing_size(final_source, stored_source, record_text, stored_record_text):
    size, puts = 0, 0
    if final_source is not None and final_source != stored_source:
        size, puts = size + len(final_source.encode('utf-8')), puts + 1
    if record_text != stored_record_text:
        size, puts = size + len(record_text.encode('utf-8')), puts + 1
    return puts, size


def _fits(units, frame_puts, frame_bytes, extra=(0, 0)):
    puts = sum(unit.put_count for unit in units) + extra[0]
    size = sum(unit.size for unit in units) + extra[1]
    return puts <= frame_puts and size <= frame_bytes


def _frame_size(frame):
    return (sum(len(item.text.encode('utf-8')) for item in frame['puts']) + sum(len(d) for _, d in frame['files'])
            + (len(frame['raw'][2]) if frame['raw'] else 0)
            + len(agy_control.text(frame.get('order', ())).encode('utf-8')))


def _encoded(key, text, generation=None):
    """Extract typed columns in the observer, never in the host's frame-apply loop."""
    return agy_control.encode(*key, json.loads(text), generation=generation)


def _frame(units, frame_puts, frame_bytes, generation=None):
    frame = {'puts': [_encoded(key, text, generation) for unit in units for key, text, facts in unit.puts],
             'order': [row for unit in units for row in unit.order],
             'files': [item for unit in units for item in unit.files],
             'raw': next((unit.raw for unit in units if unit.raw), None),
             'keys': [entry for unit in units for entry in unit.keys],
             'units': [unit.kind for unit in units]}
    frame['oversize'] = len(units) == 1 and (len(frame['puts']) > frame_puts or _frame_size(frame) > frame_bytes)
    return frame


def frames(store, view, snapshot_record, **limits):
    """The frames of one job, or [] when it brings nothing new (§5.6)."""
    if nothing_new(store, view.sid, view.record['generation'], view.record):
        return []
    return plan(store, view, snapshot_record, **limits)
