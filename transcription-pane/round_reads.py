"""Explicit read/unread for the rounds list: the `round-reads` mark kind, held in the engine store.

A round's state is keyed by its reply's permanent item key (item_keys), so live and 📦 History share it, and
it lives in `mark_marks(kind='read')` under the canonical `turn:<prefixed sid>@<message>` subject, one
half-open range per conversation; the baseline is `mark_meta['round_reads_since']`. Every read is one
request-scoped `MarkStore` read of the store's own rows and both counters, and every write keeps one mark
transaction. There is no Library shard, no `since.json` and no lock file.
"""
from __future__ import annotations

import time

import item_keys
import mark_document

SCHEMA = 1
KIND = 'round-reads'
MAX_KEYS = 2000


class ReadFailure(Exception):
    """A store that cannot be read as this conversation's: the route answers 502 and the page keeps its last state."""


# @beacon[
#   id=opc-pane@RoundReads,
#   slice_labels=opc-pane,opc-rounds,opc-marks,opc-data-map,
#   kind=ast,
#   comment=Explicit read/unread over mark_marks(kind='read') in one half-open subject range per conversation, with the baseline in mark_meta['round_reads_since'] and the revision the shard and baseline counters together. Every read opens one request-scoped MarkStore.reader() read of the store's own rows and counters; true/false/null write in one MarkStore.open() mark transaction. No Library shard, baseline file or lock.,
# ]
class RoundReads:
    """Explicit item marks and their known baseline for every pane device, in the one engine store."""

    def __init__(self, folder=None, lock_dir=None, *, clock=time.time):
        self.folder = folder      # accepted from callers that still pass the old Library folder; never read
        self.lock_dir = lock_dir
        self.clock = clock

    @staticmethod
    def check_session(session):
        if not isinstance(session, str) or not item_keys.SESSION.fullmatch(session):
            raise ValueError('a canonical session key (claude:cc-…, antigravity:agy-…, or opencode:ses_…) is required')

    @staticmethod
    def _sid(session):
        """The prefixed session id a wire session key names (cc-…, agy-…, ses_…)."""
        return session.partition(':')[2]

    @staticmethod
    def _revision_of(marks, session):
        """The shard counter and the baseline counter, as one change witness.

        The shard counter is the store's own `rev:round-reads:<native sid>`, the key a read mark's write bumps
        (``MarkStore._mark_revision`` strips the engine prefix), so this witness moves exactly when this
        conversation's marks do."""
        return f"{marks.revision('round-reads', shard=RoundReads._sid(session))}.{marks.revision('round-reads-since')}"

    def since(self):
        """The baseline mark_meta records, float seconds, or None when it is not known."""
        with mark_document.read_marks() as marks:
            return self._since_of(marks)

    def revision(self, session):
        """The shard's own counter and the baseline's, as one change witness."""
        self.check_session(session)
        with mark_document.read_marks() as marks:
            return self._revision_of(marks, session)

    def _reply(self, session, since, revision, reads):
        return {'schemaVersion': SCHEMA, 'kind': KIND, 'session': session, 'since': since,
                'revision': revision, 'reads': {key: dict(value) for key, value in reads.items()}}

    def read(self, session, rev=None):
        """The GET reply {schemaVersion, kind, session, since, revision, reads}; {…, unchanged: true} while
        `rev` still matches. One request-scoped store read; a conversation with no marks reads as empty."""
        self.check_session(session)
        with mark_document.read_marks() as marks:
            revision = self._revision_of(marks, session)
            if rev is not None and rev == revision:
                return {'schemaVersion': SCHEMA, 'kind': KIND, 'session': session, 'revision': revision,
                        'unchanged': True}
            return self._reply(session, self._since_of(marks), revision, self._reads(marks, session))

    @staticmethod
    def _since_of(marks):
        """The baseline text from an open writer, float seconds or None (the write reply's own snapshot)."""
        value = marks.get_meta('round_reads_since')
        try:
            return float(value) if value not in (None, '') else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _reads(marks, session):
        from engine.mark.addresses import round_reads_range, to_wire
        return {to_wire(row.subject): {'read': row.value == '1', 'at': row.set_at}
                for row in marks.list_marks('read', subject_range=round_reads_range(RoundReads._sid(session)))}

    def write(self, session, changes):
        """Apply {item key: true | false | null} (null removes the explicit entry: Undo) in ONE mark
        transaction and return the GET reply for the new state. 1 to MAX_KEYS keys, each of this session."""
        self.check_session(session)
        if not isinstance(changes, dict) or not 1 <= len(changes) <= MAX_KEYS:
            raise ValueError(f'set takes 1 to {MAX_KEYS} item keys')
        for key, value in changes.items():
            if item_keys.parse(key)[0] != session:
                raise ValueError('every key must belong to session')
            if value is not None and type(value) is not bool:
                raise ValueError('each value is true, false or null')
        from engine.mark.addresses import to_canonical
        with mark_document.open_marks(self.clock) as marks:
            def commit(store):
                for key, value in changes.items():
                    subject = to_canonical(key)
                    if value is None:
                        store.clear_mark(subject, 'read', retain=False)
                    else:
                        store.set_mark(subject, 'read', value='1' if value else '0', preserve_set_at=False)
            marks.batch(commit)
            revision = self._revision_of(marks, session)
            since = self._since_of(marks)
            reads = self._reads(marks, session)
        return self._reply(session, since, revision, reads)
