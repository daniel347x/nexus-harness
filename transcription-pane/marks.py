"""The marks layer's kind registry: GET/POST /api/marks/<kind> is one route for every mark kind.

A kind declares how a request addresses its document, `shard_of(args)` (a GET's query fields, as a Query, or a POST's
JSON body; it answers the shard, or None for a single-document kind), `read(shard, rev)` and `write(shard, body)`
answering the reply, its GET fields and its body limit. The route (server.Handler._marks_route) owns the /m origin
guard, the method, the body bound and /api/pins' envelopes, so a later mark is a declaration in KINDS, not a hand-built
route, loader and toggler. Two shapes: sharded per conversation (`round-reads`, round_reads.RoundReads: item-keyed
booleans, high churn) and single-document (DocumentKind over mark_document.MarkDocument: one permanent document of
valued entries, rarely written; `view-saved` is the first, and U2's 🔖, 📌, session notes and ★ answer the same way).
Every mark is attached by an entity key of one grammar (ENTITY). Pages read every kind through static/marks.js.
"""
from __future__ import annotations

import math
import re
import threading

import item_keys
import mark_document
import round_reads
import view_roots  # the View-root key (KEY) and inner-history checks Recent roots already use: one definition

NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,63}\Z')
# The entity-key grammar every mark is attached by: the canonical forms (a program by its core, a session by its
# session key, a message or call by its item key) and a View root by Recent roots' own root key (view_roots.KEY), so a
# root's marks and its Recent-roots entry join by key at read time.
ENTITY = {
    'program': re.compile(r'program:[A-Z0-9]{6}\Z'),
    'session': re.compile(r'session:' + item_keys.SESSION.pattern),
    'item': item_keys.KEY,
    'view': re.compile(r'view:(?:' + view_roots.KEY.pattern + r')\Z'),
}


def entity(key):
    """The form of an entity key: 'program', 'session', 'item' or 'view'; ValueError for anything else."""
    if isinstance(key, str) and len(key) <= 512:
        for form, pattern in ENTITY.items():
            if pattern.fullmatch(key) and (form != 'item' or item_keys.valid(key)):
                return form
    raise ValueError('an entity key is program:<CORE>, session:<session key>, item:<session key>@<message>[/<call>] '
                     'or view:<root key>')


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


class MarkError(Exception):
    """A refused or failed mark request: the route answers {schemaVersion, status, error} with `code`."""

    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


class Query(dict):
    """A GET's single-valued query fields, so a kind can tell them from a POST body."""


class RoundReadsKind:
    """`round-reads`: Dan's explicit read/unread per round, one shard per conversation (round_reads.RoundReads)."""

    name = round_reads.KIND
    body_limit = 512 * 1024
    query_fields = frozenset({'of', 'rev'})

    def __init__(self, store=None):
        self.store = store if store is not None else round_reads.RoundReads()

    def shard_of(self, args):
        """GET ?of=<any stamped item key of the conversation>[&rev=]; POST {schemaVersion: 1, session, set}."""
        if isinstance(args, Query):
            if 'of' not in args or set(args) - self.query_fields:
                raise MarkError(400, 'schema', 'round reads take of=<item key> and an optional rev=')
            try:
                return item_keys.parse(args['of'])[0]
            except ValueError as error:
                raise MarkError(400, 'schema', str(error)) from None
        if (not isinstance(args, dict) or set(args) != {'schemaVersion', 'session', 'set'}
                or type(args['schemaVersion']) is not int or args['schemaVersion'] != 1
                or not isinstance(args['session'], str) or not item_keys.SESSION.fullmatch(args['session'])
                or not isinstance(args['set'], dict)):
            raise MarkError(400, 'schema', 'round reads take {schemaVersion: 1, session, set: {item key: true|false|null}}')
        return args['session']

    def read(self, shard, rev):
        try:
            return self.store.read(shard, rev)
        except round_reads.ReadFailure as error:
            raise MarkError(502, 'read-failure', str(error)) from None

    def write(self, shard, body):
        try:
            return self.store.write(shard, body['set'])
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None


# @beacon[
#   id=opc-pane@DocumentKind,
#   slice_labels=opc-pane,opc-rounds,
#   kind=ast,
#   comment=The single-document kind interface (the marks layer's second shape, which U2 reuses): shard_of answers None, a GET takes only rev=, a POST is {schemaVersion: 1, set: {entity key of the kind's forms: value | null}} (1 to max_keys); read and write go to one mark_document.MarkDocument, whose entries the kind's check(key, value, old, now) validates and stamps on write and valid(key, value) keeps on read. A new single-document kind is a subclass naming its MARK_FILES entry, forms and check, and a KINDS entry.,
# ]
class DocumentKind:
    """A single-document kind: one permanent Library document (mark_document.MarkDocument) of valued entries."""

    name = None          # the route's kind name
    mark = None          # its oc_history_settings.MARK_FILES entry
    forms = frozenset()  # the entity-key forms (ENTITY) it accepts
    body_limit = 512 * 1024
    max_keys = 100
    query_fields = frozenset({'rev'})

    def __init__(self, store=None):
        self.store = store if store is not None else mark_document.MarkDocument(self.name, self.mark)
        self.store.valid = self.valid

    def check(self, key, value, old, now):
        """The value to store for key (old: the stored one, or None); ValueError refuses the whole change."""
        raise NotImplementedError

    def accepts(self, value):
        """A stored value, on read: kept, or dropped like any malformed entry."""
        raise NotImplementedError

    def valid(self, key, value):
        try:
            return entity(key) in self.forms and self.accepts(value)
        except ValueError:
            return False

    def shard_of(self, args):
        """GET [?rev=]; POST {schemaVersion: 1, set: {entity key: value | null}}. One document: no shard."""
        if isinstance(args, Query):
            if set(args) - self.query_fields:
                raise MarkError(400, 'schema', f'{self.name} takes only an optional rev=')
            return None
        if (not isinstance(args, dict) or set(args) != {'schemaVersion', 'set'}
                or type(args['schemaVersion']) is not int or args['schemaVersion'] != 1
                or not isinstance(args['set'], dict) or not 1 <= len(args['set']) <= self.max_keys):
            raise MarkError(400, 'schema', f'{self.name} takes {{schemaVersion: 1, set: {{entity key: value | null}}}} '
                                           f'with 1 to {self.max_keys} keys')
        for key in args['set']:
            try:
                form = entity(key)
            except ValueError as error:
                raise MarkError(400, 'schema', str(error)) from None
            if form not in self.forms:
                raise MarkError(400, 'schema', f'{self.name} keys are ' + ' or '.join(f + ':' for f in sorted(self.forms)))
        return None

    def read(self, shard, rev):
        try:
            return self.store.read(rev)
        except mark_document.ReadFailure as error:
            raise MarkError(502, 'read-failure', str(error)) from None

    def write(self, shard, body):
        try:
            return self.store.write(body['set'], self.check)
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None


class ViewSavedKind(DocumentKind):
    """`view-saved`: View's saved views, keyed view:<root key>, one per root. Each is a frozen copy of a root's whole
    inner history (its trail) and cursor, with Dan's own note: {entries, cursor, note, device?} from the page, plus
    `saved` (server time of the trail's last change: the ★ or a Save again) and `noted` (of the note's), which a page
    sends only to write an unstarred view back whole (Undo). Changed only by a Save again, its note, or unstarring;
    never trimmed or counted with Recent roots."""

    name, mark, forms = 'view-saved', 'view_saved', frozenset({'view'})
    NOTE_MAX = 16000  # the Edit Note window's own limit (note-editor.js LIMIT)
    FIELDS = frozenset({'entries', 'cursor', 'note', 'device', 'saved', 'noted'})

    @classmethod
    def content(cls, value):
        """What the page owns of a saved view, checked as Recent roots checks an inner history."""
        if not isinstance(value, dict) or not {'entries', 'cursor'} <= set(value) or set(value) - cls.FIELDS:
            raise ValueError('a saved view is {entries, cursor, note, device}')
        entries = view_roots._entries(value['entries'])
        cursor, note, device = value['cursor'], value.get('note', ''), value.get('device')
        if type(cursor) is not int or not 0 <= cursor < len(entries):
            raise ValueError('cursor is an entry of that inner history')
        if not isinstance(note, str) or len(note) > cls.NOTE_MAX:
            raise ValueError(f'a note is text of at most {cls.NOTE_MAX} characters')
        if device is not None and device not in view_roots.DEVICES:
            raise ValueError('device is phone, desktop, page or framed')
        return {'entries': entries, 'cursor': cursor, 'note': note, **({'device': device} if device else {})}

    def check(self, key, value, old, now):
        fresh, kept = self.content(value), old if isinstance(old, dict) else None
        if kept is None:
            # A new entry keeps the times it brings (Undo writing an unstarred view back whole); a new ★ brings none.
            kept = {**fresh, **{f: value[f] for f in ('saved', 'noted') if _number(value.get(f))}}
        same = kept.get('entries') == fresh['entries'] and kept.get('cursor') == fresh['cursor']
        fresh['saved'] = kept['saved'] if same and _number(kept.get('saved')) else now
        if same and 'device' in kept:
            fresh['device'] = kept['device']  # where the trail was saved, not where its note was last edited
        if fresh['note']:
            fresh['noted'] = kept['noted'] if kept.get('note') == fresh['note'] and _number(kept.get('noted')) else now
        return fresh

    def accepts(self, value):
        try:
            self.content(value)
        except ValueError:
            return False
        return _number(value.get('saved')) and ('noted' not in value or _number(value['noted']))


KINDS = {RoundReadsKind.name: RoundReadsKind, ViewSavedKind.name: ViewSavedKind}


class Registry:
    """One instance of each declared kind, made on its first request, so a kind's store (locks, caches) is shared."""

    def __init__(self, kinds=None):
        self._made = dict(kinds or {})
        self._lock = threading.Lock()

    def kind(self, name):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise MarkError(404, 'missing', 'no such mark kind')
        with self._lock:
            if name not in self._made:
                if name not in KINDS:
                    raise MarkError(404, 'missing', f'no mark kind {name}')
                self._made[name] = KINDS[name]()
            return self._made[name]
