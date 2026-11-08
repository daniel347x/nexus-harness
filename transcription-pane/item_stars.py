"""☆ item favorites: one record per starred message or tool call, kept in the Manager Library on E:.

    <library_dir>/item-favorites/index.json          {schemaVersion, stars: {key: entry}, retained: {key: entry}}
    <library_dir>/item-favorites/bodies/<sha256(key)>.json   the saved copy, whole, as the readers returned it

The folder comes from the one settings loader (`library_dir`); its item_favorites_lock
stays in WSL lock_dir (only WSL processes write, and E: is DrvFs). Mutations fail on
unreadable index bytes and preserve unparseable ones aside before starting empty.
Every write takes the lock, reads fresh, writes temp + fsync +
atomic replace and reads the bytes back. Star is idempotent (an active key keeps its first evidence); unstar moves
the entry to `retained` with its body, and starring again restores it exactly. No cap, expiry or confirmation; the
store grows with the stars, never with the sessions. Unknown files in bodies/ (Syncthing) are never enumerated.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

import item_keys
import oc_history_settings
import mark_files
import note_saves

SCHEMA = 1
NOTE_LIMIT = 16000
EXCERPT = 200
LOOK_BACK = 50          # rows read before a message's position, so a message spanning several rows is saved whole
LABEL_FIELDS = {'title': 400, 'role': 40, 'program': 6, 'managerSession': 80}


class CaptureError(Exception):
    """A star that could not be saved: the page rolls its ★ back and says why."""

    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


def _label(value):
    """Display hints only (title, role, program core, Manager-Session): strings within bounds, anything else dropped."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for name, limit in LABEL_FIELDS.items():
        text = value.get(name)
        if isinstance(text, str) and text.strip() and len(text) <= limit and text.isprintable():
            if name != 'program' or re.fullmatch(r'[A-Z0-9]{6}', text):
                out[name] = text
    return out


# @beacon[
#   id=opc-pane@locate_item,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Read-only whole-conversation lookup in one destination reader: scan its stamped message and call keys from the first page through every continuation, including cold indexing; return that reader's position and epoch, never a saved position or a neighbour. No page or elapsed-time cutoff.,
# ]
def locate_item(key, backend, address, read_page):
    """Find a stamped key in this exact reader. Saved seq lacks an address witness, so is not a usable hint.

    `read_page` is capture_item's reader, with optional cursor/file_epoch for forward and indexing continuations.
    A native reader's existing index limit is reported as incomplete, not as proof that an item is absent.
    """
    item_keys.parse(key)
    page = read_page(backend, address, 0)
    while True:
        matches = [row['seq'] for row in [*(page.get('events') or []), *(page.get('eventUpdates') or [])]
                   if type(row.get('seq')) is int and
                   ((row.get('star') or {}).get('key') == key or
                    any((call.get('star') or {}).get('key') == key for call in row.get('calls') or []))]
        if matches:
            return {'seq': min(matches), 'fileEpoch': page.get('fileEpoch'), 'complete': True}
        cursor = page.get('nextCursor') if page.get('hasMore') else None
        cursor = cursor or page.get('indexingContinuation')
        if cursor:
            page = read_page(backend, address, None, cursor=cursor, file_epoch=page.get('fileEpoch'))
        elif page.get('status') in ('indexing', 'validating'):
            # Native transcripts may be still indexing before they can issue any path/cursor at all.
            page = read_page(backend, address, 0)
        else:
            complete = page.get('status') in (None, 'complete', 'incomplete-tail', 'empty') and not page.get('indexLimit')
            return {'seq': None, 'fileEpoch': page.get('fileEpoch'), 'complete': bool(complete)}


# @beacon[
#   id=opc-pane@live_snapshot,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=A ☆ on a 📦 History tool row while its conversation is still live: find the same key in the live reader by scanning it (never a saved position) and return that call's whole snapshot, so the star saves the full call instead of the 120-character preview. None when that reader does not hold the call; a star never takes a neighbour.,
# ]
def live_snapshot(key, backend, address, read_page, read_snapshot):
    """One call's whole record from its live reader, located afresh by key; None when that reader does not hold it."""
    seq = locate_item(key, backend, address, read_page)['seq']
    if seq is None:
        return None
    page = read_page(backend, address, seq)
    for row in page.get('events') or []:
        for call in row.get('calls') or []:
            if (call.get('star') or {}).get('key') == key:
                return read_snapshot(backend, address, page, call)
    return None


# @beacon[
#   id=opc-pane@capture_item,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Reads one starred item again through its own reader (the ref's conversation address and position) and returns its index fields plus the whole saved copy: a message is every row carrying its key (its text parts joined, never cropped; oversize stays labelled); a call is its reader snapshot (input, output, recorded diff, sizes; from a History row, the live copy's snapshot while one exists), an archived call with no live copy or an oversize call its row facts labelled. A key not found where the ref points fails the star, never a neighbour.,
# ]
def capture_item(key, ref, read_page, read_snapshot, *, label=None, clock=time.time):
    """(entry fields, body) for one item read fresh. `read_page(backend, address, from_seq)` is the reader's events
    page; `read_snapshot(backend, address, page, call)` its whole tool record (None where the reader has none)."""
    session, message, call_id = item_keys.parse(key)
    backend, address, seq = item_keys.read_ref(ref)
    rows, pages = {}, {}

    def read(start):
        page = read_page(backend, address, start)
        for row in page.get('events') or []:
            if type(row.get('seq')) is int:
                rows.setdefault(row['seq'], row)
                pages.setdefault(row['seq'], page)
        return page

    # A call is in its own row; a message's earlier text parts (OpenCode, native transcripts) sit just before it.
    read(seq if call_id or backend == 'history' else max(0, seq - LOOK_BACK))
    if seq not in rows:
        read(seq)
    ordered = [rows[n] for n in sorted(rows)]
    now = clock()
    common = {'session': session, 'backend': backend, 'seq': seq, 'label': _label(label)}
    if call_id is None:
        parts = [row for row in ordered if (row.get('star') or {}).get('key') == key]
        if not parts:
            raise CaptureError(409, 'changed', 'that message is no longer where it was; open the conversation and star it again')
        texts = [row['text'] for row in parts if isinstance(row.get('text'), str)]
        oversize = len(texts) != len(parts)
        text = '\n\n'.join(texts)
        first_part = parts[0]
        body = {'schemaVersion': SCHEMA, 'key': key, 'kind': 'message', 'role': first_part.get('kind'),
                'text': text, 'textBytes': sum(r.get('textBytes') or 0 for r in parts), 'parts': len(parts),
                'time': first_part.get('time'), 'model': first_part.get('model'), 'effort': first_part.get('effort'),
                'savedAt': now, 'source': {'backend': backend, 'session': session, 'seq': first_part['seq']}}
        fields = {'kind': 'message', 'role': first_part.get('kind'), 'time': first_part.get('time'),
                  'excerpt': text[:EXCERPT], 'availability': 'oversize' if oversize else 'full', **common}
        return fields, body
    found = [(row, call) for row in ordered for call in row.get('calls') or []
             if (call.get('star') or {}).get('key') == key]
    if len(found) != 1:
        raise CaptureError(409, 'changed', 'that tool call is no longer where it was; open the conversation and star it again')
    row, call = found[0]
    facts = {key_: call.get(key_) for key_ in ('name', 'status', 'previewData', 'inputBytes', 'outputBytes', 'time', 'resultTime')}
    try:
        snapshot = read_snapshot(backend, address, pages[row['seq']], call)
    except CaptureError as error:
        if error.status != 'body-limit':
            raise
        snapshot, availability = None, 'oversize'
    else:
        availability = 'preview' if snapshot is None else 'full'
    body = {'schemaVersion': SCHEMA, 'key': key, 'kind': 'call', **facts, 'message': message,
            'savedAt': now, 'source': {'backend': backend, 'session': session, 'seq': row['seq']}}
    if snapshot is not None:
        for name in ('input', 'output', 'diff', 'inputBytes', 'outputBytes', 'status', 'inputAvailability',
                     'outputAvailability', 'inputFinal', 'time', 'resultTime', 'provenance'):
            if name in snapshot:
                body[name] = snapshot[name]
        if not isinstance(snapshot.get('output'), str) or snapshot.get('inputFinal') is False:
            availability = 'partial'  # starred while it ran: saved as it stood, labelled, never substituted later
    excerpt = body.get('input') if isinstance(body.get('input'), str) else ''
    fields = {'kind': 'call', 'role': 'assistant', 'tool': call.get('name'), 'status': body.get('status'),
              'time': call.get('time'), 'excerpt': excerpt[:EXCERPT], 'availability': availability, **common}
    return fields, body


# @beacon[
#   id=opc-pane@ItemStars,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The one ☆ Library store under thread and WSL locks: strict fresh mutations preserve damaged indexes and first saved bodies. Active retained and combined-unstar note changes use C8 exact recovery before canonical publication; locked note replies pair text with its revision. Ordinary unstar retains the note and no recovery record authorizes replay.,
# ]
class ItemStars:
    """☆ stars -> {pinned_at, kind, session, role, tool, status, time, excerpt, availability, seq, backend, label,
    body: {file, sha256, bytes}[, note, noted]}; shared by every pane tab and device through the one server."""

    def __init__(self, folder=None, lock_path=None, clock=time.time):
        settings = oc_history_settings.load() if folder is None or lock_path is None else None
        self.folder = Path(folder if folder is not None else settings.item_favorites_dir)
        self.lock_path = Path(lock_path if lock_path is not None else settings.item_favorites_lock)
        self.index_path = self.folder / 'index.json'
        self.bodies = self.folder / 'bodies'
        self.clock = clock
        self.lock = threading.Lock()
        self._cache, self._stamp = {'stars': {}, 'retained': {}}, None

    # ---- reading
    def _read(self):
        try:
            stat = self.index_path.stat()
        except OSError:
            self._cache, self._stamp = {'stars': {}, 'retained': {}}, None
            return self._cache
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp != self._stamp:
            state, data, _ = mark_files.read_document(self.index_path)
            data = data if state == 'ok' and isinstance(data, dict) else {}
            self._cache = {name: {key: dict(entry) for key, entry in (data.get(name) or {}).items()
                                  if item_keys.valid(key) and isinstance(entry, dict)
                                  and type(entry.get('pinned_at')) in (int, float)}
                           for name in ('stars', 'retained')}
            self._stamp = stamp
        return self._cache

    def revision(self):
        """The index file's own change witness (mtime + size); '0' while there is no index."""
        try:
            stat = self.index_path.stat()
            return f'{stat.st_mtime_ns}-{stat.st_size}'
        except OSError:
            return '0'

    def all(self):
        with self.lock:
            return {key: dict(entry) for key, entry in self._read()['stars'].items()}

    def retained_notes(self):
        """{key: note} for the unstarred (retained) entries that carry a note, so a note outlives its star in the page."""
        with self.lock:
            return {key: entry['note'] for key, entry in self._read()['retained'].items()
                    if isinstance(entry.get('note'), str) and entry['note']}

    def retained_noted(self):
        """{key: entry} for the unstarred (retained) entries that carry a note, whole index entries as `all()` answers
        active ones (the saved copy stays behind its own read), so the ★ list can keep listing a noted item."""
        with self.lock:
            return {key: dict(entry) for key, entry in self._read()['retained'].items()
                    if isinstance(entry.get('note'), str) and entry['note']}

    def get(self, key):
        """(entry, 'active' | 'retained') or (None, None)."""
        with self.lock:
            index = self._read()
            for state, name in (('active', 'stars'), ('retained', 'retained')):
                if key in index[name]:
                    return dict(index[name][key]), state
        return None, None

    def body(self, key):
        """The saved copy of an active or retained star, checked against its recorded hash; None when absent."""
        entry, _ = self.get(key)
        if entry is None:
            return None
        meta = entry.get('body') or {}
        try:
            raw = (self.bodies / meta['file']).read_bytes()
        except (OSError, KeyError, TypeError):
            raise CaptureError(502, 'read-failure', 'the saved copy cannot be read') from None
        if hashlib.sha256(raw).hexdigest() != meta.get('sha256'):
            raise CaptureError(502, 'read-failure', 'the saved copy does not match its recorded hash')
        return json.loads(raw)

    # ---- writing
    @contextmanager
    def _sidecar(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    @staticmethod
    def _publish(path, data):
        """Temp in the same folder, fsync, atomic replace, then read the bytes back (E: mode bits are not asserted)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.' + path.stem + '-', suffix='.tmp', dir=str(path.parent))
        try:
            with os.fdopen(fd, 'wb') as target:
                try:
                    os.fchmod(target.fileno(), 0o600)
                except OSError:
                    pass
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        if path.read_bytes() != data:
            raise OSError(f'{path.name} did not read back as written')

    def _change(self, change, *, reply=None, read_only=False):
        """Both locks and a strict fresh index read; an optional reply captures the published snapshot inside them."""
        with self.lock:
            with self._sidecar():
                self._stamp = None
                state, data, error = mark_files.read_document(self.index_path)
                if state == 'unreadable':
                    raise error
                if state != 'absent' and not (state == 'ok' and isinstance(data, dict)):
                    if read_only:
                        raise OSError('item notes cannot be read from a damaged index')
                    mark_files.preserve_unreadable(self.index_path)
                data = data if isinstance(data, dict) else {}
                index = {name: {key: dict(entry) for key, entry in (data.get(name) or {}).items()
                                if item_keys.valid(key) and isinstance(entry, dict)
                                and type(entry.get('pinned_at')) in (int, float)}
                         for name in ('stars', 'retained')}
                result, changed = change(index)
                if changed:
                    data = json.dumps({'schemaVersion': SCHEMA, **index}, ensure_ascii=False, indent=1).encode('utf-8')
                    self._publish(self.index_path, data)
                    self._stamp = None
                return reply(result, index) if reply is not None else result

    def star(self, key, capture):
        """Star `key`: (entry, how) with how 'existing', 'restored' or 'captured'. `capture()` -> (fields, body) runs
        only for a key never starred, outside the lock; its body is published and read back before the entry."""
        item_keys.parse(key)
        entry, state = self.get(key)
        if state == 'active':
            return entry, 'existing'
        captured = capture() if state is None else None

        def change(index):
            if key in index['stars']:
                return (dict(index['stars'][key]), 'existing'), False
            if key in index['retained']:
                index['stars'][key] = index['retained'].pop(key)  # the exact entry: time, body and note
                return (dict(index['stars'][key]), 'restored'), True
            if captured is None:
                raise CaptureError(409, 'changed', 'this star changed while it was saved; tap ☆ again')
            fields, body = captured
            name = hashlib.sha256(key.encode('utf-8')).hexdigest() + '.json'
            data = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            self._publish(self.bodies / name, data)
            index['stars'][key] = {**fields, 'pinned_at': self.clock(),
                                   'body': {'file': name, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}}
            return (dict(index['stars'][key]), 'captured'), True

        return self._change(change)

    def unstar(self, key, *, delete_note=False, snapshot=False):
        """Retain an active entry/body; optionally clear note/noted in this same change (also on retained entries).
        Ordinary unstar keeps the note exactly. Combined deletion preserves its displaced note through C8 before
        the same single index publication. snapshot answers that publication under the locks; bodies never change."""
        item_keys.parse(key)
        request = note_saves.request('item', key, {'note': ''}) if delete_note else None

        def change(index):
            entry = index['stars'].pop(key, None)
            active = entry is not None
            if not active:
                entry = index['retained'].get(key)
            if entry is None or (not active and not delete_note):
                return (False, None), False
            kept = dict(entry)
            result = None
            if delete_note:
                result = note_saves.save(request, entry.get('note') or '', self.folder.parent / 'app-marks' / 'recovery')
                kept.pop('note', None)
                kept.pop('noted', None)
            changed = active or kept != entry
            if changed:
                index['retained'][key] = kept
            return (changed, result), changed

        def reply(result, index):
            changed, saved = result
            return self._note_reply(index, key, saved) if snapshot else changed
        return self._change(change, reply=reply)

    def note(self, key, note):
        """Compatible legacy delegate: normalized {note}, False for a key never saved; all saves use C8."""
        try:
            self.save_note(key, {'note': note})
        except CaptureError as error:
            if error.code == 404:
                return False
            raise
        return True

    def _note_reply(self, index, key, result):
        """The note's compatible index envelope and C8 result from one locked snapshot."""
        entry = index['stars'].get(key, index['retained'].get(key))
        revision = note_saves.revision(self.index_path)
        reply = {'schemaVersion': 1, 'key': key, 'entry': dict(entry) if entry else None, 'revision': revision,
                 'stars': {k: dict(v) for k, v in index['stars'].items()},
                 'retainedNotes': {k: v['note'] for k, v in index['retained'].items() if v.get('note')},
                 'retainedNoted': {k: dict(v) for k, v in index['retained'].items() if v.get('note')}}
        return note_saves.attach(reply, {key: result} if result is not None else {}, revision)

    def save_note(self, key, payload):
        """Field-only or legacy note save on the fresh active/retained entry; changes only note/noted."""
        item_keys.parse(key)
        request = note_saves.request('item', key, payload, normalize=note_saves.normalized)

        def change(index):
            name = 'stars' if key in index['stars'] else 'retained' if key in index['retained'] else None
            if name is None:
                raise CaptureError(404, 'missing', 'that item was never starred')
            entry = index[name][key]
            current = entry.get('note') or ''
            result = note_saves.save(request, current, self.folder.parent / 'app-marks' / 'recovery')
            if result['current'] == current:
                return result, False
            updated = dict(entry)
            if result['current']:
                updated['note'], updated['noted'] = result['current'], self.clock()
            else:
                updated.pop('note', None)
                updated.pop('noted', None)
            index[name][key] = updated
            return result, True

        return self._change(change, reply=lambda result, index: self._note_reply(index, key, result))

    def note_versions(self, key):
        item_keys.parse(key)
        def read(index):
            entry = index['stars'].get(key, index['retained'].get(key))
            return note_saves.versions(self.folder.parent / 'app-marks' / 'recovery', 'item', key,
                                       (entry or {}).get('note') or '', note_saves.revision(self.index_path)), False
        return self._change(read, read_only=True)
