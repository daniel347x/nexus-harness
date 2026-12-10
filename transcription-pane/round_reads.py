"""Explicit read/unread for the rounds list: the `round-reads` mark kind, one Library document per conversation.

    <library_dir>/app-marks/round-reads/since.json              {schemaVersion: 1, since: <epoch s>}
    <library_dir>/app-marks/round-reads/<sha256(session)>.json  {schemaVersion: 1, session, reads: {<item key>: {read, at}}}
    <lock_dir>/round-reads/since.lock, <lock_dir>/round-reads/<sha256(session)>.lock

A round's state is keyed by its reply's permanent item key (item_keys), so live and 📦 History share it. A shard holds
only Dan's explicit entries, `read: false` included (that is how a round older than `since` becomes unread); the default
rule (unread from `since` on, read before it) is the page's. Both folders come from the one settings loader; every lock
is in WSL lock_dir. Mutations follow mark_files: the store's thread lock, then the shard's flock, a strict fresh read
(unreadable fails with the bytes unchanged; unparseable is copied aside, then empty) and publication only on a change.
A read never copies anything aside: an unreadable or unparseable shard fails it (ReadFailure). A shard is named by the
SHA-256 of its session key, and only the one a request addresses is ever opened, so Syncthing copies, temp files and
since.json are never read as one. No cap, expiry or liveness pruning; trimming, Cards and the universe never construct it.
The baseline is created only on an evidence-free first installation. Loss recovers the existing last-good tuple or
readable preserved baseline bytes; unknown stays None. Replies hold the existing since and shard flocks together.
"""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
import json
import math
from pathlib import Path
import re
import threading
import time

import item_keys
import mark_files
import oc_history_settings

SCHEMA = 1
KIND = 'round-reads'
MAX_KEYS = 2000
SHARD = re.compile(r'[0-9a-f]{64}\.json\Z')


class ReadFailure(Exception):
    """A shard that cannot be read as this conversation's: the route answers 502 and the page keeps its last state."""


def shard_name(session):
    """`<sha256 hex of the session key>.json`: a session key's `:` cannot appear in a Windows file name."""
    return hashlib.sha256(session.encode('utf-8')).hexdigest() + '.json'


def _stamp(path, *, strict=False):
    """mtime_ns-size, or '0' for absence; locked snapshots propagate other stat errors."""
    try:
        stat = Path(path).stat()
    except FileNotFoundError:
        return '0'
    except OSError:
        if strict:
            raise
        return '0'
    return f'{stat.st_mtime_ns}-{stat.st_size}'


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _since_value(data):
    if isinstance(data, dict) and _number(data.get('since')) and data['since'] >= 0:
        return data['since']
    return None


def _is_shard(path, data):
    """A shard document is an object whose session hashes to its own file name; anything else is unparseable."""
    return (SHARD.fullmatch(path.name) is not None and isinstance(data, dict) and isinstance(data.get('session'), str)
            and shard_name(data['session']) == path.name)


def _reads(session, data):
    """The valid explicit entries of one shard: keys of this session's grammar, values {read: bool, at: number}."""
    reads = data.get('reads') if isinstance(data, dict) else None
    out = {}
    for key, value in (reads.items() if isinstance(reads, dict) else ()):
        try:
            owner = item_keys.parse(key)[0]
        except ValueError:
            continue
        if (owner == session and isinstance(value, dict) and type(value.get('read')) is bool
                and _number(value.get('at'))):
            out[key] = {'read': value['read'], 'at': value['at']}
    return out


# @beacon[
#   id=opc-pane@RoundReads,
#   slice_labels=opc-pane,opc-rounds,opc-marks,opc-data-map,
#   kind=ast,
#   comment=Explicit read/unread shards in the existing Library with thread + since/shard WSL locks. Damaged shards require verified preservation before replacement; replies capture entries/baseline/revision under those same locks. since recovers last-good or preserved baseline evidence on demand and leaves unknown loss as None, never recreation-now; GET fails on damaged shards without copying them.,
# ]
class RoundReads:
    """Explicit item marks and their known baseline, with coherent locked replies shared by every pane device."""

    def __init__(self, folder=None, lock_dir=None, *, clock=time.time):
        settings = oc_history_settings.load() if folder is None or lock_dir is None else None
        self.folder = Path(folder if folder is not None else settings.mark_path('round_reads'))
        self.lock_dir = Path(lock_dir if lock_dir is not None else settings.mark_lock('round_reads'))
        self.since_path = self.folder / 'since.json'
        self.clock = clock
        self.lock = threading.Lock()
        self._since = ('0', None)  # (since.json's stamp, its value) from the last good read

    @staticmethod
    def check_session(session):
        if not isinstance(session, str) or not item_keys.SESSION.fullmatch(session):
            raise ValueError('a canonical session key (claude:cc-…, antigravity:agy-…, or opencode:ses_…) is required')

    def path(self, session):
        return self.folder / shard_name(session)

    def lock_path(self, session):
        return self.lock_dir / (shard_name(session)[:-len('.json')] + '.lock')

    def revision(self, session):
        """The shard's change witness, a '.', and since.json's ('0' for an absent file)."""
        return _stamp(self.path(session)) + '.' + _stamp(self.since_path)

    @contextmanager
    def _baseline(self):
        """Hold the existing baseline owners through a reply; always take its flock before a shard's."""
        with self.lock:
            first = not (self.lock_dir / 'since.lock').exists()
            with mark_files.locked(self.lock_dir / 'since.lock'):
                yield self._since_snapshot(first)

    # @beacon[
    #   id=opc-pane@RoundReads._since_snapshot,
    #   slice_labels=opc-marks,opc-rounds,
    #   kind=ast,
    #   comment=Under the existing baseline locks recover the earliest known last-good/preserved value before restoring since.json; verify damaged bytes before replacement. Only an evidence-free first installation uses the clock; unreadable/unknown loss stays honest without a new store or scan on the healthy path.,
    # ]
    def _since_snapshot(self, first):
        """Return (witness, baseline) under self.lock + since.lock; never advance known evidence on loss."""
        state, data, _ = mark_files.read_document(self.since_path)
        value = _since_value(data) if state == 'ok' else None
        stamp = _stamp(self.since_path, strict=value is not None)
        known = self._since
        if value is not None and (known[1] is None or value <= known[1]):
            self._since = (stamp, value)
            return self._since
        # Recovery is demand-only. These are the existing copy-aside files, not another baseline store.
        for saved in self.folder.glob('since.json.unreadable-*'):
            saved_state, saved_data, _ = mark_files.read_document(saved)
            saved_value = _since_value(saved_data) if saved_state == 'ok' else None
            if saved_value is not None and (known[1] is None or saved_value < known[1]):
                known = (_stamp(saved, strict=True), saved_value)
        if state == 'unreadable':
            # Cannot replace bytes we cannot preserve. A known witness still means what it meant before the I/O loss.
            if known[1] is not None:
                self._since = known
            return known if known[1] is not None else (stamp, None)
        value = known[1]
        if value is None:
            try:
                empty = not any(self.folder.iterdir())
            except FileNotFoundError:
                empty = True
            except OSError:
                empty = False
            if state != 'absent' or not first or not empty:
                return stamp, None
            value = self.clock()  # Only the first installation, not recovery from damage or disappearance.
        if state != 'absent':
            mark_files.preserve_unreadable(self.since_path)
        body = json.dumps({'schemaVersion': SCHEMA, 'since': value}) + '\n'
        mark_files.publish(self.since_path, body.encode('utf-8'))
        self._since = (_stamp(self.since_path, strict=True), value)
        return self._since

    def since(self):
        """The first-installation baseline or recovered evidence; None for unknown loss, OSError for failed repair."""
        with self._baseline() as (_, value):
            return value

    def _reply(self, session, since, revision, reads):
        return {'schemaVersion': SCHEMA, 'kind': KIND, 'session': session, 'since': since,
                'revision': revision, 'reads': {key: dict(value) for key, value in reads.items()}}

    def read(self, session, rev=None):
        """The GET reply {schemaVersion, kind, session, since, revision, reads}; {…, revision, unchanged: true} while
        `rev` still matches. An absent shard reads as empty; an unreadable or unparseable one raises ReadFailure."""
        self.check_session(session)
        path = self.path(session)
        with self._baseline() as (baseline_revision, since), mark_files.locked(self.lock_path(session)):
            state, data, error = mark_files.read_document(path)
            if state == 'absent':
                reads = {}
            elif state == 'ok' and _is_shard(path, data):
                reads = _reads(session, data)
            else:
                raise ReadFailure(f'read state cannot be read ({state}): {error or "not this conversation’s document"}')
            revision = _stamp(path, strict=True) + '.' + baseline_revision
            if rev is not None and rev == revision:
                return {'schemaVersion': SCHEMA, 'kind': KIND, 'session': session, 'revision': revision, 'unchanged': True}
            return self._reply(session, since, revision, reads)

    def write(self, session, changes):
        """Apply {item key: true | false | null} (null removes the explicit entry: Undo) in one mutation and return
        the GET reply for the new document. 1 to MAX_KEYS keys, each of this session; `at` is the server's time on
        each changed entry. Unreadable bytes or failed preservation raise OSError. Baseline and shard witnesses are
        captured with the entries while the existing baseline and shard locks still hold."""
        self.check_session(session)
        if not isinstance(changes, dict) or not 1 <= len(changes) <= MAX_KEYS:
            raise ValueError(f'set takes 1 to {MAX_KEYS} item keys')
        for key, value in changes.items():
            if item_keys.parse(key)[0] != session:
                raise ValueError('every key must belong to session')
            if value is not None and type(value) is not bool:
                raise ValueError('each value is true, false or null')
        path = self.path(session)
        with self._baseline() as (baseline_revision, since), mark_files.locked(self.lock_path(session)):
            state, data, error = mark_files.read_document(path)
            if state == 'unreadable':
                raise error
            good = state == 'ok' and _is_shard(path, data)
            if state != 'absent' and not good:
                mark_files.preserve_unreadable(path)
            reads = _reads(session, data) if good else {}
            changed, now = state != 'absent' and not good, self.clock()
            for key, value in changes.items():
                old = reads.get(key)
                if value is None:
                    if old is not None:
                        del reads[key]
                        changed = True
                elif old is None or old['read'] is not value:
                    reads[key] = {'read': value, 'at': now}
                    changed = True
            if changed:
                body = json.dumps({'schemaVersion': SCHEMA, 'session': session, 'reads': reads},
                                  ensure_ascii=False, indent=1) + '\n'
                mark_files.publish(path, body.encode('utf-8'))
            return self._reply(session, since, _stamp(path, strict=True) + '.' + baseline_revision, reads)
