"""☆ item favorites: one record per starred message or tool call, kept in the Manager Library on E:.

    <library_dir>/item-favorites/index.json          {schemaVersion, stars: {key: entry}, retained: {key: entry}}
    <library_dir>/item-favorites/bodies/<sha256(key)>.json   the saved copy, whole, as the readers returned it

The folder comes from the one settings loader (`library_dir`); its item_favorites_lock
stays in WSL lock_dir (only WSL processes write, and E: is DrvFs). Mutations fail on
unreadable index bytes and preserve unparseable ones aside before starting empty.
A list read pairs entries with the index revision under both locks: an absent index is
empty, and an unreadable, unparseable, non-object, or non-object stars/retained index
raises rather than reading as empty. Every write takes the lock, reads fresh, writes temp + fsync +
atomic replace and reads the bytes back. Star is idempotent (an active key keeps its first evidence); unstar moves
the entry to `retained` with its body, and starring again restores it exactly. A missing or
hash-bad body is restored only from that file's own `.unreadable-*` copy when the copy's
sha256 is the recorded one; otherwise it stays unavailable. No cap, expiry or confirmation; the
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
import item_reader
import oc_history_settings
import mark_files
import note_saves

SCHEMA = 1
NOTE_LIMIT = 16000
EXCERPT = 200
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
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Thin delegate: item_reader.locate_item owns the scan. This keeps the Show resolver's one-reader shape (seq, fileEpoch, complete).,
# ]
def locate_item(key, backend, address, read_page):
    """One destination reader's location, adapted from item_reader. No scan of its own."""
    hit = item_reader.locate_item(key, read_page, [(backend, address)])[0]
    return {'seq': hit['seq'], 'fileEpoch': hit['fileEpoch'], 'complete': hit['complete']}


# @beacon[
#   id=opc-pane@live_snapshot,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Thin delegate: a History tool row's whole call comes from item_reader.read_item on the live reader, located by key. None when that reader does not hold the call; a star never takes a neighbour.,
# ]
def live_snapshot(key, backend, address, read_page, read_snapshot):
    """One call's whole record from its live reader; None when that reader does not hold it."""
    try:
        item = item_reader.read_item(key, read_page, candidates=[(backend, address)], read_snapshot=read_snapshot)
    except item_reader.ItemReadError:
        return None
    return item.get('snapshot')


# @beacon[
#   id=opc-pane@capture_item,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Thin adapter over item_reader.read_item: shapes the Library entry and body (message parts joined, a call's snapshot, oversize and preview labels unchanged). The ref is a hint. A key no reader holds fails the star; a neighbour is never saved.,
# ]
def capture_item(key, ref, read_page, read_snapshot, *, label=None, clock=time.time, candidates=None):
    """(entry fields, body) for one item. The span and any relocation belong to item_reader."""
    session, message, _call_id = item_keys.parse(key)
    try:
        item = item_reader.read_item(key, read_page, hint=ref, candidates=candidates, read_snapshot=read_snapshot)
    except item_reader.ItemReadError as error:
        raise CaptureError(error.code, error.status, str(error)) from error
    now = clock()
    source = item['source']
    common = {'session': session, 'backend': source['backend'], 'seq': source['seq'], 'label': _label(label),
              'completeness': item['completeness']}
    if item['kind'] == 'message':
        body = {'schemaVersion': SCHEMA, 'key': key, 'kind': 'message', 'role': item.get('role'),
                'text': item['text'], 'textBytes': item.get('textBytes') or 0, 'parts': item.get('parts'),
                'time': item.get('time'), 'model': item.get('model'), 'effort': item.get('effort'),
                'savedAt': now, 'completeness': item['completeness'],
                'source': {'backend': source['backend'], 'session': session, 'seq': source['seq']}}
        fields = {'kind': 'message', 'role': item.get('role'), 'time': item.get('time'),
                  'excerpt': item['text'][:EXCERPT], 'availability': item['availability'], **common}
        return fields, body
    call = item.get('call') or {}
    body = {'schemaVersion': SCHEMA, 'key': key, 'kind': 'call', **(item.get('callFacts') or {}), 'message': message,
            'savedAt': now, 'completeness': item['completeness'],
            'source': {'backend': source['backend'], 'session': session, 'seq': source['seq']}}
    body.update(item.get('snapshotFields') or {})
    excerpt = body.get('input') if isinstance(body.get('input'), str) else ''
    fields = {'kind': 'call', 'role': 'assistant', 'tool': call.get('name'), 'status': body.get('status'),
              'time': call.get('time'), 'excerpt': excerpt[:EXCERPT], 'availability': item['availability'], **common}
    return fields, body


# @beacon[
#   id=opc-pane@ItemStars,
#   slice_labels=opc-pane,opc-data-map,
#   kind=ast,
#   comment=The one ☆ Library store under thread and WSL locks: unchanged paged reads compare the index revision before parsing or copying; full reads use that same cache and revision to copy at most 200 entries. A changed or uncached index is read strictly and malformed bytes remain unavailable rather than empty. Strict fresh mutations preserve damaged indexes and first saved bodies. A missing or hash-bad body is restored only from its hash-matched .unreadable copy. Active retained and combined-unstar note changes use C8 exact recovery before canonical publication; ordinary unstar retains the note and no recovery record authorizes replay.,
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
        self._page_revision, self._page_keys, self._page_positions = None, (), {}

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

    def snapshot(self, *, uncached=False):
        """(revision, stars, retained notes, retained noted entries) under both locks.

        An absent index is honestly empty. Unreadable bytes, unparseable JSON, a non-object
        root, or a non-object stars or retained section raise OSError and leave the last
        cache untouched. Individually invalid entries keep today's filter. uncached drops
        the stat cache before the read. A read never publishes.
        """
        with self.lock:
            with self._sidecar():
                if uncached:
                    self._stamp = None
                revision = self.revision()
                index = self._classify_index()
                again = self.revision()
                if again != revision:
                    revision, index = again, self._classify_index()
                try:
                    stat = self.index_path.stat()
                    self._cache, self._stamp = index, (stat.st_mtime_ns, stat.st_size)
                except OSError:
                    self._cache, self._stamp = index, None
                stars = {key: dict(entry) for key, entry in index['stars'].items()}
                notes = {key: entry['note'] for key, entry in index['retained'].items()
                         if isinstance(entry.get('note'), str) and entry['note']}
                noted = {key: dict(entry) for key, entry in index['retained'].items()
                         if isinstance(entry.get('note'), str) and entry['note']}
                return revision, stars, notes, noted

    def page(self, *, rev=None, after=None, limit=200, uncached=False):
        """One revisioned slice of this store's own cache, under both existing locks.

        None for the three entry maps means unchanged. Page keys preserve the existing
        envelope's star order followed by noted retained entries. A moved revision starts
        at page one; neither a page nor an unchanged read builds another document cache.
        """
        def witness():
            try:
                stat = self.index_path.stat()
            except FileNotFoundError:
                return '0', None
            return f'{stat.st_mtime_ns}-{stat.st_size}', (stat.st_mtime_ns, stat.st_size)

        with self.lock:
            with self._sidecar():
                revision, stamp = witness()
                if not uncached and after is None and rev is not None and rev == revision:
                    return revision, None, None, None, None
                if uncached or self._page_revision != revision or self._stamp != stamp:
                    if uncached:
                        self._stamp = None
                    index = self._classify_index()
                    again, again_stamp = witness()
                    if again != revision:
                        revision, stamp, index = again, again_stamp, self._classify_index()
                    self._cache, self._stamp = index, stamp
                    self._page_revision = revision
                    self._page_keys = (*index['stars'], *(key for key, entry in index['retained'].items()
                        if key not in index['stars'] and isinstance(entry.get('note'), str) and entry['note']))
                    self._page_positions = {key: n for n, key in enumerate(self._page_keys)}
                start = self._page_positions.get(after, -1) + 1 if after is not None and rev == revision else 0
                selected = self._page_keys[start:start + min(200, limit)]
                stars = {key: dict(self._cache['stars'][key]) for key in selected if key in self._cache['stars']}
                noted = {key: dict(self._cache['retained'][key]) for key in selected
                         if key in self._cache['retained'] and isinstance(self._cache['retained'][key].get('note'), str)
                         and self._cache['retained'][key]['note']}
                notes = {key: entry['note'] for key, entry in noted.items()}
                next_after = selected[-1] if selected and start + len(selected) < len(self._page_keys) else None
                return revision, stars, notes, noted, next_after

    def _classify_index(self):
        """The filtered index, or OSError. Does not replace the cache."""
        state, data, error = mark_files.read_document(self.index_path)
        if state == 'absent':
            return {'stars': {}, 'retained': {}}
        if state != 'ok' or not isinstance(data, dict):
            detail = str(error) if error else 'not a JSON object'
            raise OSError(f'item favorites cannot be read: {detail}')
        if not isinstance(data.get('stars', {}), dict) or not isinstance(data.get('retained', {}), dict):
            raise OSError('item favorites cannot be read: stars or retained is not an object')
        return {name: {key: dict(entry) for key, entry in (data.get(name) or {}).items()
                       if item_keys.valid(key) and isinstance(entry, dict)
                       and type(entry.get('pinned_at')) in (int, float)}
                for name in ('stars', 'retained')}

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
        """The saved copy of an active or retained star, checked against its recorded hash.

        A missing or hash-mismatched file is restored from that file's own verified
        preservation when one copy hashes to the recorded sha256. Otherwise the saved
        copy is unavailable. None only when the key was never saved.
        """
        entry, _ = self.get(key)
        if entry is None:
            return None
        meta = entry.get('body') if isinstance(entry.get('body'), dict) else {}
        recorded = meta.get('sha256')
        name = meta.get('file')
        if not isinstance(name, str) or '/' in name or '\\' in name or name.startswith('.'):
            raise CaptureError(502, 'read-failure', 'saved copy unavailable: the saved copy has no file')
        path = self.bodies / name
        try:
            raw = path.read_bytes()
        except OSError:
            raw, reason = None, 'saved copy unavailable: the file is missing'
        else:
            if isinstance(recorded, str) and hashlib.sha256(raw).hexdigest() == recorded:
                return json.loads(raw)
            raw, reason = None, 'saved copy unavailable: the file does not match its recorded hash'
        if isinstance(recorded, str):
            preserved = self._preserved_body(name, recorded)
            if preserved is not None:
                self.recover_body(path, preserved)
                return json.loads(preserved)
        raise CaptureError(502, 'read-failure', reason)

    def _preserved_body(self, filename, recorded):
        """Bytes of this body file's own .unreadable-* copy, only when they hash to recorded.

        The prefix is preserve_unreadable's name for this file. Other names in bodies/
        (Syncthing and the rest) are not candidates.
        """
        prefix = filename + '.unreadable-'
        try:
            names = os.listdir(self.bodies)
        except FileNotFoundError:
            return None
        for name in names:
            if not name.startswith(prefix):
                continue
            try:
                data = (self.bodies / name).read_bytes()
            except OSError:
                continue
            if hashlib.sha256(data).hexdigest() == recorded:
                return data
        return None

    # @beacon[
    #   id=opc-marks@ItemStars.recover_body,
    #   slice_labels=opc-marks,opc-pane,
    #   kind=ast,
    #   comment=Restores one saved body from bytes that already match the entry's recorded sha256. Preserves a damaged canonical file first with the existing helper, then publishes those exact bytes under both locks. Does not change the index, the star, the note or pinned_at, and does not recapture.,
    # ]
    def recover_body(self, path, data):
        """Publish hash-matched preserved bytes in place of a missing or damaged body file."""
        with self.lock:
            with self._sidecar():
                if path.exists():
                    mark_files.preserve_unreadable(path)
                self._publish(path, data)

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

    def _preserve_different_body(self, path, data):
        """Copy an existing body before replacement when its bytes differ.

        Absent or identical: no copy. The caller holds both locks. A failed read or
        copy raises and writes nothing, so the press publishes neither body nor index.
        """
        try:
            existing = path.read_bytes()
        except FileNotFoundError:
            return
        if existing != data:
            mark_files.preserve_unreadable(path)

    def star(self, key, capture):
        """Star `key`: (entry, how) with how 'existing', 'restored' or 'captured'. `capture()` -> (fields, body) runs
        only for a key the index does not hold, outside the lock. An existing body file with different bytes is
        copied first; a failed copy fails the press without writing. The new body is published and read back
        before the entry."""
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
            path = self.bodies / name
            self._preserve_different_body(path, data)
            self._publish(path, data)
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
