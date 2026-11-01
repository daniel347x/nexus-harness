"""The marks layer's single-document store: one permanent Library document per kind, holding valued entries.

    <library_dir>/app-marks/<MARK_FILES[name]>   {schemaVersion: 1, kind: <kind>, entries: {<entity key>: <value>}}
    <lock_dir>/<MARK_FILES[name]>.lock

The second store shape of the marks layer (round_reads.RoundReads is the first: sharded per conversation, item-keyed
booleans). This one is for marks that are permanent and rarely written: one document, read whole with `rev`, each entry
the kind's own JSON value, which the kind's check validates and stamps (marks.DocumentKind). U4's discipline, as every
mark store: the store's thread lock, then the WSL flock; a strict fresh read (unreadable fails with the bytes unchanged;
unparseable, or not this kind's document, is copied aside, then empty); publication only on a change. A read never
copies anything aside: an unreadable or unparseable document fails it (ReadFailure, the route's 502). Entries whose key
or value the kind refuses are dropped on read. No cap, expiry or liveness pruning; trimming, Cards and the universe
never construct it.
"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time

import mark_files
import oc_history_settings

SCHEMA = 1


class ReadFailure(Exception):
    """A document that cannot be read as this kind's: the route answers 502 and the page keeps its last state."""


def _stamp(path):
    """A file's change witness (mtime_ns-size); '0' while it is absent or cannot be looked at."""
    try:
        stat = Path(path).stat()
    except OSError:
        return '0'
    return f'{stat.st_mtime_ns}-{stat.st_size}'


# @beacon[
#   id=opc-pane@MarkDocument,
#   slice_labels=opc-pane,opc-rounds,
#   kind=ast,
#   comment=The marks layer's single-document store (the second shape beside the sharded RoundReads): one permanent Library document per kind, {schemaVersion, kind, entries: {entity key: value}}, its path and WSL lock from the settings loader. read(rev) answers the envelope or unchanged; write(changes, check) replaces or (null) removes whole entries in one mutation. U4 discipline: thread lock then flock, strict fresh read, unparseable or another kind's document copied aside then empty, publish only a change; a GET never copies aside and fails (502) on an unreadable or unparseable document.,
# ]
class MarkDocument:
    """{entity key: value} for one kind, in one Library document shared by every pane tab and device."""

    def __init__(self, kind, mark, path=None, lock_path=None, *, valid=None, clock=time.time):
        settings = oc_history_settings.load() if path is None or lock_path is None else None
        self.kind = kind
        self.path = Path(path if path is not None else settings.mark_path(mark))
        self.lock_path = Path(lock_path if lock_path is not None else settings.mark_lock(mark))
        self.valid = valid or (lambda key, value: True)  # (key, value) -> keep it on read
        self.clock = clock
        self.lock = threading.Lock()

    def revision(self):
        return _stamp(self.path)

    def _entries(self, data):
        """The entries of a well-formed document, keeping only those the kind still accepts."""
        entries = data.get('entries')
        return {key: value for key, value in entries.items() if self.valid(key, value)}

    def _is_document(self, data):
        return isinstance(data, dict) and data.get('kind') == self.kind and isinstance(data.get('entries'), dict)

    def _reply(self, revision, entries):
        return {'schemaVersion': SCHEMA, 'kind': self.kind, 'revision': revision, 'entries': json.loads(json.dumps(entries))}

    def read(self, rev=None):
        """The GET reply {schemaVersion, kind, revision, entries}; {…, revision, unchanged: true} while `rev` still
        matches. An absent document reads as empty; an unreadable or unparseable one raises ReadFailure."""
        revision = self.revision()
        if rev is not None and rev == revision:
            return {'schemaVersion': SCHEMA, 'kind': self.kind, 'revision': revision, 'unchanged': True}
        state, data, error = mark_files.read_document(self.path)
        if state == 'absent':
            return self._reply(revision, {})
        if state == 'ok' and self._is_document(data):
            return self._reply(revision, self._entries(data))
        raise ReadFailure(f'{self.kind} cannot be read ({state}): {error or "not this kind’s document"}')

    def write(self, changes, check):
        """Apply {entity key: value | null} in one mutation: a value replaces its entry whole, null removes it. Each
        value goes through check(key, value, old, now) -> the stored value (ValueError refuses the whole change, with
        nothing written). Answers the GET reply for the new document; unreadable bytes fail it unchanged (OSError)."""
        with self.lock, mark_files.locked(self.lock_path):
            state, data, error = mark_files.read_document(self.path)
            if state == 'unreadable':
                raise error
            good = state == 'ok' and self._is_document(data)
            entries = self._entries(data) if good else {}
            now = self.clock()
            fresh = dict(entries)
            for key, value in changes.items():
                if value is None:
                    fresh.pop(key, None)
                else:
                    fresh[key] = check(key, value, entries.get(key), now)
            if state != 'absent' and not good:
                mark_files.preserve_unreadable(self.path)
            if fresh != entries or (state != 'absent' and not good):
                body = json.dumps({'schemaVersion': SCHEMA, 'kind': self.kind, 'entries': fresh},
                                  ensure_ascii=False, indent=1) + '\n'
                mark_files.publish(self.path, body.encode('utf-8'))
            return self._reply(self.revision(), fresh)
