"""The marks layer's kind registry: GET/POST /api/marks/<kind> is one route for every mark kind.

A kind declares how a request addresses its document, `shard_of(args)` (a GET's query fields, as a Query, or a POST's
JSON body; it answers the shard, or None for a single-document kind), `read(shard, rev)` and `write(shard, body)`
answering the reply, its GET fields and its body limit. The route (server.Handler._marks_route) owns the /m origin
guard, the method, the body bound and /api/pins' envelopes, so a later mark is a declaration in KINDS, not a hand-built
route, loader and toggler. Two shapes: sharded per conversation (`round-reads`, round_reads.RoundReads: item-keyed
booleans, high churn) and single-document (DocumentKind over mark_document.MarkDocument: one permanent document of
valued entries, rarely written; `view-saved` is the first, `item-tags` the ★ list's colour-coded tags). The marks
that predate the layer (U2: ★ `stars`, 📌 `showcase`, 🔖 `bookmarks`, `session-notes` and Recent roots' `view-roots`)
are LegacyKind adapters: the same single-document envelope over each one's existing store, file, format and lock,
unchanged.
Every mark is attached by an entity key of one grammar (ENTITY). Pages read every kind through static/marks.js.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import sys
import threading
from typing import Any
from uuid import uuid4

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from bookmarks import Bookmarks
import hub_mark_projection
import item_keys
import mark_document
import note_saves
from oc_pins import SessionPins
import round_reads
from session_notes import NOTE_LIMIT, SessionNotes
from showcase import Showcase
import view_roots  # the View-root key (KEY) and inner-history checks Recent roots already use: one definition

NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,63}\Z')
# The entity-key grammar every mark is attached by: the canonical forms (a program by its core, a session by its
# session key, a message or call by its item key), a View root by the opaque `vw_…` id the store mints (a
# root's marks and its Recent-roots entry join by that one id), a model by the OpenCode catalog's
# provider/model: the provider one nonempty segment without a slash, the model free-form (slashes, colons, hyphens,
# dots and other release-name characters), never whitespace or a control character in either part, and an item tag
# by its own opaque, permanent id (`item-tags`: the items and saved views that carry a tag name that id).
_CONTROL = r'\x00-\x1f\x7f-\x9f'
ENTITY = {
    'program': re.compile(r'program:[A-Z0-9]{6}\Z'),
    'session': re.compile(r'session:' + item_keys.SESSION.pattern),
    'item': item_keys.KEY,
    'view': re.compile(r'view:vw_[0-9a-f]{8,37}\Z'),
    'model': re.compile(r'model:[^\s' + _CONTROL + r'/]+/[^\s' + _CONTROL + r']+\Z'),
    'tag': re.compile(r'tag:[a-z0-9]{4,24}\Z'),
}


# @beacon[
#   id=opc-marks@entity,
#   slice_labels=opc-app-surface,opc-marks,opc-pane,
#   kind=ast,
#   comment=Validate and classify a mark entity key against ENTITY (program, session, item, view, model, tag); Registry.descriptors publishes these grammars and each kind's declared prefixes without serializing behavior.,
# ]
def entity(key):
    """The form of an entity key: 'program', 'session', 'item', 'view', 'model' or 'tag'; ValueError for anything else."""
    if isinstance(key, str) and len(key) <= 512:
        for form, pattern in ENTITY.items():
            if pattern.fullmatch(key) and (form != 'item' or item_keys.valid(key)):
                return form
    raise ValueError('an entity key is program:<CORE>, session:<session key>, item:<session key>@<message>[/<call>], '
                     'view:<root key>, model:<provider>/<model> or tag:<id>')


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


class MarkError(Exception):
    """A refused or failed mark request: the route answers {schemaVersion, status, error} with `code`.

    payload, when set, is merged into that envelope. A failed promised-batch publication carries
    its operation receipt there, and the fresh entries when that read works. No payload leaves
    every other kind's envelope bytes unchanged.
    """

    def __init__(self, code, status, message, payload=None):
        super().__init__(message)
        self.code, self.status, self.payload = code, status, payload


class Query(dict):
    """A GET's single-valued query fields, so a kind can tell them from a POST body."""


class Kind:
    """Pure class-level descriptors shared by every kind; no store is constructed or read."""

    @classmethod
    def descriptor(cls) -> dict[str, Any]:
        """Return fresh JSON data for the kind's immutable declarations and existing request limits."""
        limits = {'body_bytes': cls.body_limit}
        if hasattr(cls, 'max_keys'):
            limits['max_keys'] = cls.max_keys
        return {
            'name': cls.name, 'shape': cls.shape, 'prefixes': list(cls.prefixes),
            'entity_kinds': list(cls.entity_kinds), 'what': cls.what, 'ops': list(cls.ops),
            'storage_key': cls.storage_key, 'limits': limits,
        }


class RoundReadsKind(Kind):
    """`round-reads`: Dan's explicit read/unread per round, one shard per conversation (round_reads.RoundReads)."""

    name = round_reads.KIND
    shape = 'sharded'
    prefixes = ('item:',)
    entity_kinds = ('item',)
    what = 'Read state'
    ops = ('set',)
    storage_key = 'round_reads'
    body_limit = 512 * 1024
    query_fields = frozenset({'of', 'session', 'rev', 'uncached'})

    def __init__(self, store=None):
        self.store = store if store is not None else round_reads.RoundReads()

    def shard_of(self, args):
        """GET ?of=<any stamped item key of the conversation>[&rev=], or ?session=<session key>[&rev=] (a read of a
        conversation not on screen: the Programs rows' unread counts); POST {schemaVersion: 1, session, set}."""
        if isinstance(args, Query):
            if len({'of', 'session'} & set(args)) != 1 or set(args) - self.query_fields:
                raise MarkError(400, 'schema', 'round reads take of=<item key> or session=<session key>, and an optional rev= or uncached=1')
            if 'session' in args:
                if not item_keys.SESSION.fullmatch(args['session']):
                    raise MarkError(400, 'schema', 'session= takes a canonical session key (claude:cc-…, antigravity:agy-…, or opencode:ses_…)')
                return args['session']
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

    def read(self, shard, rev, *, uncached=False):
        try:
            return self.store.read(shard, None if uncached else rev)
        except round_reads.ReadFailure as error:
            raise MarkError(502, 'read-failure', str(error)) from None

    def write(self, shard, body):
        try:
            return self.store.write(shard, body['set'])
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None


# @beacon[
#   id=opc-pane@DocumentKind,
#   slice_labels=opc-pane,opc-marks,opc-app-surface,
#   kind=ast,
#   comment=Single-document kind interface over MarkDocument: shard_of answers None; GET reads rev or uncached, POST validates the bounded set through check and valid. Subclasses declare their storage key forms and pure descriptor fields; descriptor calls construct no store and existing read-only reads are unchanged.,
# ]
class DocumentKind(Kind):
    """A single engine document with class-level descriptors and unchanged MarkDocument read/write ownership."""

    name = None          # the route's kind name
    mark = None          # its oc_history_settings.MARK_FILES entry
    forms = frozenset()  # the entity-key forms (ENTITY) it accepts
    body_limit = 512 * 1024
    max_keys = 100
    query_fields = frozenset({'rev', 'uncached'})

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
                raise MarkError(400, 'schema', f'{self.name} takes an optional rev= or uncached=1')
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

    def read(self, shard, rev, *, uncached=False):
        try:
            return self.store.read(None if uncached else rev)
        except mark_document.ReadFailure as error:
            raise MarkError(502, 'read-failure', str(error)) from None

    def write(self, shard, body):
        try:
            return self.store.write(body['set'], self.check)
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None


# @beacon[
#   id=opc-marks@ViewSavedKind,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Saved views carry typed roots and render specs in the engine store; class descriptors publish the document shape and set/note/delete operations without constructing it. C8 notes and exact versions retain their existing owner; whole cards accept read-only projection fields and null unsaves without dropping recents. NOTE_MAX aliases note_saves.NOTE_LIMIT.,
# ]
class ViewSavedKind(DocumentKind):
    """`view-saved`: View's saved views, keyed view:<view_id>, one per root.

    A typed descriptor save is {root_kind, root_ref, renderSpec, rootTitle?, rootDescription?, note?,
    device?, whole: true}; a field-only save is the C8 note grammar (text|note with base/operationId/retry/
    parts) for an already saved view; null unsaves it. The store stamps the saved time and keeps the note's
    own noted time. Missing entries still retain whole creation and Undo. Never trimmed or counted with
    Recent roots. Pure class declarations expose this kind's metadata without opening the document.
    """

    name, mark, forms = 'view-saved', 'view_saved', frozenset({'view'})
    shape = 'document'
    prefixes = ('view:',)
    entity_kinds = ('view',)
    what = 'Saved view change'
    ops = ('set', 'note', 'delete')
    storage_key = 'view_saved'
    NOTE_MAX = note_saves.NOTE_LIMIT
    FIELDS = frozenset({'view_id', 'viewId', 'root_kind', 'root_ref', 'rootKind', 'rootRef', 'renderSpec',
                        'rootTitle', 'rootDescription', 'note', 'device', 'whole', 'saved', 'visited', 'noted'})
    ROOT_KINDS = frozenset({'node', 'subtree', 'dock', 'group', 'parcel', 'estate'})

    def check(self, key, value, old, now):
        """A typed descriptor save: whole:true consent, the view's root identity and its render spec.

        A card returned by GET may come back whole (Undo): its read-only projection fields (viewId,
        saved, visited, noted) are accepted and only validated, never written over the stored row.
        """
        if not isinstance(value, dict) or ('whole' in value and value['whole'] is not True):
            raise ValueError('a whole saved-view write takes whole:true')
        if set(value) - (self.FIELDS | note_saves.FIELDS):
            raise ValueError('a saved view is a typed descriptor or a note')
        root_kind = value.get('root_kind', value.get('rootKind'))
        root_ref = value.get('root_ref', value.get('rootRef'))
        spec = value.get('renderSpec')
        if root_kind not in self.ROOT_KINDS or not isinstance(root_ref, str) or not root_ref:
            raise ValueError('a saved view needs root_kind and root_ref')
        if spec is not None and not isinstance(spec, dict):
            raise ValueError('a render spec is an object')
        for field in ('saved', 'visited', 'noted'):
            stamp = value.get(field)
            if stamp is not None and (type(stamp) not in (int, float) or not math.isfinite(stamp)):
                raise ValueError(f'a saved view {field} is an optional number')
        note = value.get('note')
        if note is not None and (not isinstance(note, str) or len(note) > self.NOTE_MAX):
            raise ValueError(f'a note is text of at most {self.NOTE_MAX} characters')
        device = value.get('device')
        if device is not None and device not in view_roots.DEVICES:
            raise ValueError('device is phone, desktop, page or framed')
        title, description = value.get('rootTitle'), value.get('rootDescription')
        for text, maximum in ((title, view_roots.NAME_MAX), (description, view_roots.DESCRIPTION_MAX)):
            if text is not None and (not isinstance(text, str) or len(text) > maximum):
                raise ValueError('a root title or description is bounded text')
        return {'root_kind': root_kind, 'root_ref': root_ref, 'render_spec': spec or {'root': root_ref},
                'root_title': title, 'root_description': description, 'device': device, 'note': note}

    def accepts(self, value):
        """A stored descriptor, on read: the canonical typed shape only."""
        return (isinstance(value, dict) and value.get('root_kind') in self.ROOT_KINDS
                and isinstance(value.get('root_ref'), str) and bool(value['root_ref']))

    def note_versions(self, key):
        """One saved view's exact C8 versions; ?versions=1 is served here like every note kind."""
        try:
            if entity(key) not in self.forms:
                raise ValueError('view-saved keys are view:<view_id>')
            return self.store.note_versions(key)
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None




# @beacon[
#   id=opc-pane@ModelChoicesKind,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Model-choice descriptors publish the model prefix and set/delete operations; behavior remains MarkDocument code. Partial pin/use commands merge in the fresh transaction, every use stamps server time and preserves the full variant, Default clears it, pinning keeps use, and null removes the entry without expiry or count caps.,
# ]
class ModelChoicesKind(DocumentKind):
    """`model-choices`: Dan's shared saved and recent OpenCode models, keyed `model:<provider>/<model>`.

    Each entry is {pinned: bool, usedAt?: <server time>, variant?: <thinking variant>}: `pinned` is the durable pin,
    `usedAt` the last use on any device, `variant` the variant that use left (absent = Default). A command is partial
    — {pinned: bool} and/or {used: true, variant?: <nonempty text>} — and merges into the entry a fresh locked read
    yields, so a pin from one device and a use from another preserve each other's independent fields. A pin or unpin
    keeps usedAt and variant; a use stamps usedAt every time and keeps the pin; a use without a variant clears it
    (Default). Nothing expires, is pruned or is capped; null removes an entry through DocumentKind.
    The descriptor reads only these class declarations, never a document.
    """

    name, mark, forms = 'model-choices', 'model_choices', frozenset({'model'})
    shape = 'document'
    prefixes = ('model:',)
    entity_kinds = ('model',)
    what = 'Model choice'
    ops = ('set', 'delete')
    storage_key = 'model_choices'
    FIELDS = frozenset({'pinned', 'usedAt', 'variant'})
    COMMANDS = frozenset({'pinned', 'used', 'variant'})

    @classmethod
    def _variant(cls, value):
        """A variant name: nonempty catalog text, with no extra model-specific length limit."""
        if not isinstance(value, str) or not value:
            raise ValueError('a variant is nonempty catalog text')
        return value

    @classmethod
    def _command(cls, value):
        """The checked partial command {pinned: bool?, used: true?, variant: text?}; ValueError for anything else."""
        if (not isinstance(value, dict) or not value or set(value) - cls.COMMANDS
                or not set(value) & {'pinned', 'used'}):
            raise ValueError('a model choice command is {pinned: true|false} and/or {used: true, variant?: text}')
        command = {}
        if 'pinned' in value:
            if type(value['pinned']) is not bool:
                raise ValueError('pinned is true or false')
            command['pinned'] = value['pinned']
        if 'used' in value:
            if value['used'] is not True:
                raise ValueError('used is true')
            command['used'] = True
        if 'variant' in value:
            if 'used' not in value:
                raise ValueError('a variant goes with a use')
            command['variant'] = cls._variant(value['variant'])
        return command

    def check(self, key, value, old, now):
        """Merge the partial command into `old` (the locked fresh read's entry); fields not in the command stay."""
        command = self._command(value)
        fresh = {field: old[field] for field in ('pinned', 'usedAt', 'variant')
                 if isinstance(old, dict) and field in old}
        fresh['pinned'] = command.get('pinned', fresh.get('pinned', False))
        if 'used' in command:
            fresh['usedAt'] = now
            if 'variant' in command:
                fresh['variant'] = command['variant']
            else:
                fresh.pop('variant', None)
        return {field: fresh[field] for field in ('pinned', 'usedAt', 'variant') if field in fresh}

    def accepts(self, value):
        """A stored value, on read: the canonical {pinned, usedAt?, variant?} shape only."""
        if not isinstance(value, dict) or set(value) - self.FIELDS or type(value.get('pinned')) is not bool:
            return False
        if 'usedAt' in value and not (_number(value['usedAt']) and value['usedAt'] >= 0):
            return False
        if 'variant' in value and not (isinstance(value['variant'], str) and bool(value['variant'])):
            return False
        return True


# @beacon[
#   id=opc-marks@ItemTagsKind,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=One engine-backed tag vocabulary with declarative tag/item/view prefixes and set/delete operations. Stable ids and partial definition or assignment edits merge under MarkDocument; deleting a definition strips all assignments atomically, readers ignore undefined ids, and no count cap expiry or sibling note/body read is introduced by descriptors.,
# ]
class ItemTagsKind(DocumentKind):
    """`item-tags`: one colour-tag vocabulary for permanently keyed items and saved views, in the engine store.

    Three key forms. `tag:<id>` is a tag, {name, color, created}: the id is opaque and permanent, so renaming or
    recolouring a tag is one entry however many entities carry it. `item:<item key>` is an item's tags, {tags: [<id>, …]},
    keyed by the ★ list's own permanent item key (item_keys.KEY), so a tag stays with its item through unstar, restar,
    trimming and archiving. `view:<root key>` uses the marks layer's existing view entity grammar for the same {tags}
    value, independently of the saved trail, note and versions. Unstar, Undo and Save again never change its identity
    or its assignments. Nothing here copies, reads or changes an item or saved view, its star, note or versions.
    Class-level descriptor fields export only the shared document grammar.

    A command is partial and merges into the entry a fresh locked read yields (as model-choices does), so a phone and
    a desktop tagging at once keep each other's changes: a tag takes {name?, color?} (a new tag needs its name; the
    colour is one of COLORS, grey by default); an item or view takes {add?: [ids], remove?: [ids]}, or {tags: [ids]} to set its
    list whole (an explicit whole-list restore). Bulk tagging undoes with inverse partial commands, preserving
    unrelated device edits. An item left with no tag has no entry. null removes
    an entry; removing a tag also takes its id off every item and view, in that same transaction (write). An id no tag defines
    is ignored by readers. No cap on tags or on tagged items, and nothing expires.
    """

    name, mark, forms = 'item-tags', 'item_tags', frozenset({'item', 'view', 'tag'})
    shape = 'document'
    prefixes = ('tag:', 'item:', 'view:')
    entity_kinds = ('tag', 'item', 'view')
    what = 'Tag'
    ops = ('set', 'delete')
    storage_key = 'item_tags'
    COLORS = ('red', 'orange', 'amber', 'green', 'teal', 'cyan', 'blue', 'purple', 'pink', 'gray')
    NAME_MAX = 40   # a tag's name, after its whitespace is folded
    ID = re.compile(r'[a-z0-9]{4,24}\Z')

    @classmethod
    def _name(cls, value):
        """A tag's name: one line of printable text, whitespace folded; ValueError for anything else."""
        name = ' '.join(value.split()) if isinstance(value, str) else ''
        if not name or len(name) > cls.NAME_MAX or not name.isprintable():
            raise ValueError(f'a tag name is 1 to {cls.NAME_MAX} printable characters on one line')
        return name

    @classmethod
    def _ids(cls, value, what):
        """A list of tag ids, each once, in the order given; ValueError for anything else."""
        if (not isinstance(value, list)
                or not all(isinstance(tag, str) and cls.ID.fullmatch(tag) for tag in value)):
            raise ValueError(f'{what} is a list of tag ids')
        return list(dict.fromkeys(value))

    def _tag(self, value, old, now):
        if set(value) - {'name', 'color', 'created'} or not set(value) & {'name', 'color'}:
            raise ValueError('a tag command is {name} and/or {color}')
        kept = old if isinstance(old, dict) else {}
        if 'name' not in value and 'name' not in kept:
            raise ValueError('a new tag needs a name')
        color = value.get('color', kept.get('color', 'gray'))
        if color not in self.COLORS:
            raise ValueError('a tag colour is one of ' + ', '.join(self.COLORS))
        # The first write's time stands. A tag written back whole (Undo of a delete) brings the time it had.
        created = next((stamp for stamp in (kept.get('created'), value.get('created')) if _number(stamp)), now)
        return {'name': self._name(value['name']) if 'name' in value else kept['name'], 'color': color, 'created': created}

    def _item(self, value, old):
        if 'tags' in value:
            if set(value) != {'tags'}:
                raise ValueError('an item tag command is {tags: [ids]}, or {add: [ids]} and/or {remove: [ids]}')
            tags = self._ids(value['tags'], 'tags')
        else:
            if set(value) - {'add', 'remove'}:
                raise ValueError('an item tag command is {tags: [ids]}, or {add: [ids]} and/or {remove: [ids]}')
            gone = set(self._ids(value.get('remove', []), 'remove'))
            tags = [tag for tag in (old or {}).get('tags', []) if tag not in gone]
            tags += [tag for tag in self._ids(value.get('add', []), 'add') if tag not in tags]
        return {'tags': tags} if tags else None

    def check(self, key, value, old, now):
        """Merge one partial command into `old` (the locked fresh read's entry). An item whose list ends empty is
        stored as no entry at all (None)."""
        if not isinstance(value, dict) or not value:
            raise ValueError('an item-tags command is an object, or null to remove the entry')
        return self._tag(value, old, now) if key.startswith('tag:') else self._item(value, old)

    def valid(self, key, value):
        """A stored entry: a tag's canonical {name, color, created}, or an item/view's unchanged non-empty {tags}."""
        try:
            form = entity(key)
        except ValueError:
            return False
        if not isinstance(value, dict):
            return False
        if form == 'tag':
            return (set(value) == {'name', 'color', 'created'} and isinstance(value['name'], str)
                    and 0 < len(value['name']) <= self.NAME_MAX and value['color'] in self.COLORS
                    and _number(value['created']))
        return (form in {'item', 'view'} and set(value) == {'tags'} and isinstance(value['tags'], list)
                and bool(value['tags'])
                and all(isinstance(tag, str) and bool(self.ID.fullmatch(tag)) for tag in value['tags']))

    def write(self, shard, body):
        """One mark transaction: a tag definition put or delete, or an assignment command. Deleting a definition
        strips its id from every item and view assignment in that same transaction, so no pre-lock read is needed."""
        try:
            return self.store.write(body['set'], self.check)
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None


def operation_id(body):
    """The operation identity a write's receipt carries: the client's operationId when it sent
    one, else a fresh server id — a retry that repeats its id reconciles against the same name."""
    given = body.get('operationId') if isinstance(body, dict) else None
    return given if isinstance(given, str) and given else uuid4().hex


def operation_receipt(operation, kind, entity, outcomes, status, error=None):
    """The one receipt shape a write's reply carries: the operation's identity, the captured kind
    and entity, confirmed|uncertain, and per key the entry as it was read before the batch (prior,
    null for absent) and — confirmed only — the entry the batch left (result, null for absent).
    An uncertain key carries no result: unknown is never spelled as absent."""
    keys = {key: ({'prior': prior, 'result': result, 'status': 'confirmed'} if status == 'confirmed'
                  else {'prior': prior, 'status': 'uncertain'})
            for key, prior, result in outcomes}
    receipt = {'id': operation, 'kind': kind, 'entity': entity, 'status': status, 'keys': keys}
    if error is not None:
        receipt['error'] = error
    return receipt


def _results_committed(entries, outcomes):
    """True when a fresh read shows every key's in-batch result exactly (None means absent)."""
    if not isinstance(entries, dict) or not outcomes:
        return False
    for key, _prior, result in outcomes:
        if result is None:
            if key in entries:
                return False
        elif entries.get(key) != result:
            return False
    return True


# @beacon[
#   id=opc-marks@LegacyKind,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Legacy mark adapters publish class descriptors without stores while retaining the existing engine-backed envelope and read-only polling. Promised-batch writes validate every key then apply one transaction with confirmed or uncertain per-key receipts; failed reads remain unavailable, and per-key C8 note and View-root saves retain their owning protocols.,
# ]
class LegacyKind(Kind):
    """A mark with a legacy file: §16's single-document envelope over its existing store (U2), the file unchanged.

    Pure descriptors read class attributes only. A kind declares its write promise: ``'batch'`` — one POST set is one promised mutation of the
    kind's one document, every key validated first and then applied and published by one store batch
    callback under the store's existing locks, the reply carrying the operation receipt. A failed
    publication answers 502 unconfirmed with that receipt, unless a fresh read proves the keys
    committed. A no-effect batch over a damaged document answers 502 read-failure, as a GET does,
    and publishes nothing. ``'per-key'`` is independent per-key locked mutations, each answering its own
    locked result (``session-notes``' C8 saves, ``view-roots``' per-op snapshots), whose grammar
    and replies stay exactly as their owning units left them.
    """

    name = None
    forms = frozenset()  # the entity-key forms (their prefixes) it accepts; the store's own check has the last word
    body_limit = 512 * 1024
    max_keys = 100
    query_fields = frozenset({'rev', 'uncached'})
    write_promise = 'per-key'

    def __init__(self, store=None):
        self.store = store if store is not None else self.make()

    def make(self):
        """The store, when the server hands in none (the server always hands in its shared instance)."""
        raise NotImplementedError

    def current(self):
        """The store's entries from a fresh read; mark_document.ReadFailure when its file cannot be read."""
        raise NotImplementedError

    def prepare(self, key, value):
        """One checked change: a per-key callable the store's batch callback applies to its fresh
        read; ValueError refuses the whole set."""
        raise NotImplementedError

    def form(self, key):
        """The key's form when the kind takes it (by prefix; the store checks the rest); ValueError otherwise."""
        form = key.split(':', 1)[0] if isinstance(key, str) and ':' in key else None
        if form not in self.forms:
            raise ValueError(f'{self.name} keys are ' + ' or '.join(f + ':' for f in sorted(self.forms)))
        return form

    def shard_of(self, args):
        """GET [?rev=]; POST {schemaVersion: 1, set: {key: value | null}} (a promised-batch kind
        also takes operationId, echoed in its receipt). One document: no shard."""
        if isinstance(args, Query):
            if set(args) - self.query_fields:
                raise MarkError(400, 'schema', f'{self.name} takes an optional rev= or uncached=1')
            return None
        optional = {'operationId'} if self.write_promise == 'batch' else set()
        if (not isinstance(args, dict) or not {'schemaVersion', 'set'} <= set(args)
                or set(args) - optional - {'schemaVersion', 'set'}
                or type(args['schemaVersion']) is not int or args['schemaVersion'] != 1
                or not isinstance(args['set'], dict) or not 1 <= len(args['set']) <= self.max_keys):
            raise MarkError(400, 'schema', f'{self.name} takes {{schemaVersion: 1, set: {{key: value | null}}}} '
                                           f'with 1 to {self.max_keys} keys')
        if 'operationId' in args and (not isinstance(args['operationId'], str) or not args['operationId']
                                      or len(args['operationId']) > 4096):
            raise MarkError(400, 'schema', 'operationId is nonempty text of at most 4096 characters')
        return None

    def envelope(self, revision, entries):
        return {'schemaVersion': 1, 'kind': self.name, 'revision': revision, 'entries': json.loads(json.dumps(entries))}

    def read(self, shard, rev, *, uncached=False):
        """A full read of the kind's one store; a subclass that can answer a revision overrides this."""
        try:
            shot = self.store.snapshot()
        except mark_document.ReadFailure as error:
            raise MarkError(502, 'read-failure', str(error)) from None
        if not uncached and rev is not None and rev == shot['revision']:
            return {'schemaVersion': 1, 'kind': self.name, 'revision': shot['revision'], 'unchanged': True}
        return self.envelope(shot['revision'], shot['pins'])

    def write(self, shard, body):
        """One promised batch: every key validates first, then one store batch callback applies
        them all and publishes once under the store's existing locks. A published batch answers
        200 with that batch's receipt — per-key prior and result values, confirmed — beside the
        committed entries and revision captured under the same lock, never a post-lock reread.
        A failed publication is 502 unconfirmed: the uncertain receipt (priors, the store's error,
        no invented result), plus a fresh read's entries when that read works, so today's client
        shows the save was not confirmed and nothing was half-applied. A fresh read that proves
        every key's result committed answers 200 confirmed instead. A no-effect batch over a
        damaged document answers 502 read-failure, the same sentence a GET uses, with no receipt
        and nothing published."""
        try:
            changes = [(key, self.prepare(key, value)) for key, value in body['set'].items()]
        except LookupError as error:
            raise MarkError(404, 'missing', str(error)) from None
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None
        batch = self.store.apply_batch(changes)
        if 'read_failure' in batch:
            detail = batch['read_failure'] or 'not a JSON object'
            raise MarkError(502, 'read-failure', f'{self.name} cannot be read: {detail}')
        operation = operation_id(body)
        if batch['published']:
            reply = self.envelope(batch['revision'], batch['entries'])
            return {**reply, 'operation': operation_receipt(operation, self.name, None,
                                                            batch['outcomes'], 'confirmed')}
        # The one publication failed. Nothing was half-applied, but whether the file was replaced
        # stays unknown. One fresh read: prove every key's result committed, or answer 502 with
        # the uncertain receipt and that read's entries only when the read itself worked.
        fresh = None
        try:
            fresh = self.read(None, None)
        except MarkError:
            fresh = None
        if fresh is not None and _results_committed(fresh.get('entries'), batch['outcomes']):
            return {**fresh, 'operation': operation_receipt(operation, self.name, None,
                                                            batch['outcomes'], 'confirmed')}
        receipt = operation_receipt(operation, self.name, None, batch['outcomes'],
                                    'uncertain', batch['error'])
        payload = {'kind': self.name, 'operation': receipt}
        if isinstance(fresh, dict) and 'entries' in fresh:
            payload['revision'] = fresh['revision']
            payload['entries'] = fresh['entries']
        raise MarkError(502, 'unconfirmed',
                        'the store could not confirm the save; nothing was half-applied', payload)


class PinsKind(LegacyKind):
    """A pin-shaped store, {schemaVersion: 1, <payload>: {key: entry}, …} over the engine's mark tables: its entries
    are what its pane route answered (active entries only), its keys pass the store's own check. One POST set is one
    promised mutation of that one store: the batch callback applies every per-key change and commits once."""

    store_class = SessionPins
    write_promise = 'batch'

    def make(self):
        return self.store_class()

    def current(self):
        shot = self.store.snapshot()  # the store's own fresh read; entries and revision come from one snapshot
        if shot['state'] == 'unreadable':
            raise mark_document.ReadFailure(f'{self.name} cannot be read: {shot["detail"] or "not a JSON object"}')
        return shot['pins']

    def read(self, shard, rev, *, uncached=False):
        """A matching rev is answered unchanged; a full read pairs the entries with the same snapshot's revision."""
        try:
            try:
                shot = self.store.snapshot(rev=rev, uncached=uncached)
            except TypeError:
                shot = self.store.snapshot()
        except mark_document.ReadFailure as error:
            raise MarkError(502, 'read-failure', str(error)) from None
        if shot.get('unchanged') or (not uncached and rev is not None and rev == shot['revision']):
            return {'schemaVersion': 1, 'kind': self.name, 'revision': shot['revision'], 'unchanged': True}
        return self.envelope(shot['revision'], shot['pins'])

    def checked(self, key, value):
        self.form(key)
        self.store._check_key(key)
        if value is not None and not isinstance(value, dict):
            raise ValueError(f'a {self.name} value is an object, or null to remove it')


# @beacon[
#   id=opc-marks@StarsKind,
#   slice_labels=opc-pane,opc-marks,opc-history,
#   kind=ast,
#   comment=★ on programs and sessions as the stars kind, publishing program/session descriptor prefixes over the engine store's mark_marks(kind='star'|'keep') that oc.sh starred, star_new_program, oc_seal --clear-star and trimming's R4 also write. Reads and the revision answer from the AppRoomHub's frozen RAM projection of the stars document (zero SessionPins read); writes keep the store's own promised batch. {} stars (a program's retained entry back whole), {mark: 'keep' | null} sets or clears Keep on an active star only (Keep never invents a star), null unstars (a program's entry retained, a session's deleted); the server's own fields in a value (pinned_at, …) are ignored.,
# ]
class StarsKind(PinsKind):
    """Program/session stars with pure class descriptors, Keep and retained-on-unstar program lineage."""

    name, forms, store_class = 'stars', frozenset({'program', 'session'}), SessionPins
    shape = 'document'
    prefixes = ('program:', 'session:')
    entity_kinds = ('program', 'session')
    what = 'Star'
    ops = ('set', 'keep', 'clear')
    storage_key = 'stars'

    @staticmethod
    def _default_store(store):
        """The production star store: a SessionPins with no injected Store, whose reads the Hub projection replaces."""
        return type(store) is SessionPins and getattr(store, '_store', None) is None

    @staticmethod
    def _require_migrated():
        """Fail closed before the one-time import, from the Hub's RAM migration flag (never a store open)."""
        from engine.mark.addresses import MarkMigrationPendingError
        if not hub_mark_projection.ready_snapshot().marks_migrated:
            raise MarkMigrationPendingError('mark migration pending; run oc.sh room mark import-legacy')

    def current(self):
        if self._default_store(self.store):
            return hub_mark_projection.mark_snapshot('stars')[1]
        return super().current()

    def read(self, shard, rev, *, uncached=False):
        self._require_migrated()
        if self._default_store(self.store):
            revision, entries, _data = hub_mark_projection.mark_snapshot('stars')
            if not uncached and rev is not None and rev == revision:
                return {'schemaVersion': 1, 'kind': self.name, 'revision': revision, 'unchanged': True}
            return {'schemaVersion': 1, 'kind': self.name, 'revision': revision, 'entries': entries}
        return super().read(shard, rev, uncached=uncached)

    def write(self, shard, body):
        self._require_migrated()
        reply = super().write(shard, body)
        # SessionPins keeps the writer, so the route's own committed event wakes the Hub here (a no-op skips).
        event_id = getattr(self.store, 'last_event_id', None)
        if event_id is not None:
            hub_mark_projection.hub().refresh_domain_sync(event_id)
        return reply

    def prepare(self, key, value):
        self.checked(key, value)
        if value is None:
            return self.store._set_change(key, False)
        if 'mark' in value:
            if value['mark'] not in ('keep', None):
                raise ValueError("a star's mark is 'keep' or null")
            return self.store._mark_change(key, value['mark'])
        return self.store._set_change(key, True)


class ShowcaseKind(PinsKind):
    """`showcase`: 📌 visual pins (showcase.Showcase, mark_marks(kind='showcase')): {} pins (a repeated pin keeps
    its time), null unpins; never a ★."""

    name, forms, store_class = 'showcase', frozenset({'program', 'session'}), Showcase
    shape = 'document'
    prefixes = ('program:', 'session:')
    entity_kinds = ('program', 'session')
    what = 'Pin'
    ops = ('set', 'clear')
    storage_key = 'showcase'

    def prepare(self, key, value):
        self.checked(key, value)
        return self.store._set_change(key, value is not None)


class BookmarksKind(PinsKind):
    """`bookmarks`: 🔖 program find-again marks (bookmarks.Bookmarks, mark_marks(kind='bookmark')), program keys
    only: {} bookmarks (a repeated one keeps its time), null removes it."""

    name, forms, store_class = 'bookmarks', frozenset({'program'}), Bookmarks
    shape = 'document'
    prefixes = ('program:',)
    entity_kinds = ('program',)
    what = 'Bookmark'
    ops = ('set', 'clear')
    storage_key = 'bookmarks'

    def prepare(self, key, value):
        self.checked(key, value)
        return self.store._set_change(key, value is not None)


class SessionNotesKind(PinsKind):
    """`session-notes`: one note per session (session_notes.SessionNotes, mark_notes('session')), session keys
    only: field-only C8 or legacy {note}; null saves an empty note through the same owner. Independent of the star.
    Batches still prevalidate then apply per key, not a new multi-key transaction engine."""

    name, forms, store_class = 'session-notes', frozenset({'session'}), SessionNotes
    shape = 'document'
    prefixes = ('session:',)
    entity_kinds = ('session',)
    what = 'Session note'
    ops = ('set', 'note', 'clear')
    storage_key = 'session_notes'
    write_promise = 'per-key'  # U04's C8 protocol: per-key saves, no batch receipt folded in

    def prepare(self, key, value):
        self.checked(key, value)
        payload = {'note': ''} if value is None else value if 'text' in value else {f: value[f] for f in note_saves.FIELDS if f in value}
        note_saves.request('session', key, payload, normalize=note_saves.normalized)
        return lambda: self.store.save_note(key, payload)

    def write(self, shard, body):
        try:
            changes = [(key, self.prepare(key, value)) for key, value in body['set'].items()]
            results = {}
            for key, change in changes:
                last = change()
                results[key] = {f: last[f] for f in note_saves.RESULT_FIELDS if f in last}
            return note_saves.attach(self.envelope(last['snapshotRevision'], last['notes']), results, last['snapshotRevision'])
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None

    def note_versions(self, key):
        try:
            self.form(key)
            return self.store.note_versions(key)
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None


# @beacon[
#   id=opc-marks@ViewRootsKind,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Recent roots publish view-prefix descriptors and touch/note/forget operations; existing engine reads and revision snapshots remain unchanged. Per-op mutations keep C8 note outcomes and list snapshots, older noted roots stay, and exact-version queries retain their meanings.,
# ]
class ViewRootsKind(LegacyKind):
    """`view-roots`: View's Recent roots, each root's card keyed `view:<view_id>`, whose root notes are
    its marks; the store owns list order, notes and coherent revision snapshots. Descriptors read only class attributes."""

    name, forms = 'view-roots', frozenset({'view'})
    shape = 'document'
    prefixes = ('view:',)
    entity_kinds = ('view',)
    what = 'Recent roots change'
    ops = ('touch', 'note', 'forget')
    storage_key = 'view_roots'
    body_limit = view_roots.BODY_LIMIT
    query_fields = frozenset({'rev', 'key', 'uncached'})
    write_promise = 'per-key'  # U03's per-op locked snapshots, kept as they are

    def __init__(self, store=None, metadata=None):
        super().__init__(store)
        self.metadata = metadata  # () -> read_metadata(kind, handle): describe's request-local, cache-only reader

    def make(self):
        return view_roots.ViewRoots()

    def shard_of(self, args):
        """GET [?rev=][&key=<root key>] (the one root whose whole inner history comes back); POST set, or an op."""
        if isinstance(args, Query):
            if set(args) - self.query_fields:
                raise MarkError(400, 'schema', 'view-roots takes an optional rev=, key=<root key> or uncached=1')
            if 'key' in args:
                try:
                    return view_roots._bare_key(args['key'])
                except ValueError as error:
                    raise MarkError(400, 'schema', str(error)) from None
            return None
        if isinstance(args, dict) and 'op' in args:
            return None  # the store's own op grammar, checked by ViewRoots.apply / describe
        return super().shard_of(args)

    def envelope(self, revision, listed):
        out = {'schemaVersion': 1, 'kind': self.name, 'revision': revision,
               'entries': {'view:' + card['key']: {k: v for k, v in card.items() if k != 'key'} for card in listed['roots']},
               'limit': listed['limit'], 'limits': listed['limits'], 'notedMax': listed['notedMax']}
        if 'opened' in listed:
            out['opened'] = listed['opened']
        out.update({f: listed[f] for f in note_saves.RESULT_FIELDS if f in listed})
        return out

    def read(self, shard, rev, *, uncached=False):
        try:
            try:
                revision, listed = self.store.read(shard, snapshot=True, rev=rev, uncached=uncached)
            except TypeError:
                revision, listed = self.store.read(shard, snapshot=True)
            if listed is None or (not uncached and shard is None and rev is not None and rev == revision):
                return {'schemaVersion': 1, 'kind': self.name, 'revision': revision, 'unchanged': True}
            return self.envelope(revision, listed)
        except OSError as error:
            raise MarkError(502, 'read-failure', str(error)) from None
        except view_roots.Missing as error:
            raise MarkError(404, 'missing', str(error)) from None

    def prepare(self, key, value, *, snapshot=False):
        self.form(key)
        root = view_roots._bare_key(key)
        if value is None:
            return lambda: self.store.apply({'schemaVersion': 1, 'op': 'remove', 'key': root}, snapshot=snapshot)
        if not isinstance(value, dict):
            raise ValueError('a root note is an object, or null to remove the root')
        payload = value if 'text' in value else {f: value[f] for f in note_saves.FIELDS if f in value}
        note_saves.request('view-roots', key, payload, normalize=str.strip)
        return lambda: self.store.apply({'schemaVersion': 1, 'op': 'note', 'key': root, **payload}, snapshot=snapshot)

    def note_versions(self, key):
        try:
            # Existing marks ?key addresses the native root key, not the view: join prefix.
            return self.store.note_versions(key)
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None

    def write(self, shard, body):
        """Keep per-op legacy mutations; return the last op's own locked snapshot, not a post-lock reread/stat."""
        try:
            results = {}
            if 'op' not in body:
                changes = [(key, self.prepare(key, value, snapshot=True)) for key, value in body['set'].items()]
                for key, change in changes:
                    revision, listed = change()
                    if 'outcome' in listed:
                        results[key] = {f: listed[f] for f in note_saves.RESULT_FIELDS if f in listed}
            elif body.get('op') == 'describe':
                if self.metadata is None:
                    raise ValueError('describe needs the pane server’s metadata reader')
                revision, listed = self.store.describe(body, self.metadata(), snapshot=True)
            else:
                revision, listed = self.store.apply(body, snapshot=True)
        except view_roots.Missing as error:
            raise MarkError(404, 'missing', str(error)) from None
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None
        reply = self.envelope(revision, listed)
        if 'op' not in body and len(changes) > 1:
            reply = {k: v for k, v in reply.items() if k not in note_saves.RESULT_FIELDS}
        return note_saves.attach(reply, results, revision)


_item_capture = threading.local()


def bind_item_capture(fn):
    """The request's item reader, for a star that must capture. None clears it."""
    _item_capture.fn = fn


# @beacon[
#   id=opc-marks@ItemFavoritesKind,
#   slice_labels=opc-marks,opc-pane,
#   kind=ast,
#   comment=Item-favorites publish item-prefix descriptors and set/note/clear operations without constructing ItemStars. The one injected store retains read-only revision polling, existing paged reads, capture restore unstar and C8 notes; unavailable stays unavailable, never an empty success or second store.,
# ]
class ItemFavoritesKind(Kind):
    """Message and tool-call stars: pure descriptors over the pane's one injected ItemStars instance."""

    name = 'item-favorites'
    shape = 'document'
    prefixes = ('item:',)
    entity_kinds = ('item',)
    what = 'Star'
    ops = ('set', 'note', 'clear')
    storage_key = 'item_favorites'
    forms = frozenset({'item'})
    body_limit = 128 * 1024
    query_fields = frozenset({'rev', 'uncached', 'key', 'versions', 'after', 'limit'})
    write_promise = 'per-key'

    def __init__(self, store=None):
        if store is None:
            raise MarkError(500, 'missing', 'item-favorites requires the shared ItemStars instance')
        self.store = store

    def shard_of(self, args):
        if isinstance(args, Query):
            if set(args) - self.query_fields:
                raise MarkError(400, 'schema', 'item-favorites takes rev=, after=, limit=, uncached=1, key= or versions=1')
            return args.get('key')
        if not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1:
            raise MarkError(400, 'schema', 'item-favorites takes schemaVersion 1')
        if 'set' in args:
            if not isinstance(args['set'], dict) or not args['set']:
                raise MarkError(400, 'schema', 'item-favorites set needs one item key')
            return None
        if not isinstance(args.get('key'), str):
            raise MarkError(400, 'schema', 'an item star needs schemaVersion 1 and key')
        return None

    def envelope(self, revision, stars, notes, noted):
        entries = {key: {**entry, 'starred': True} for key, entry in stars.items()}
        for key, entry in noted.items():
            if key not in entries:
                entries[key] = {**entry, 'starred': False}
        return {'schemaVersion': 1, 'kind': self.name, 'revision': revision, 'entries': entries,
                'retainedNotes': notes, 'retainedNoted': noted}

    def read(self, shard, rev, *, uncached=False, after=None, limit=None):
        """Read one bounded page, or the existing unchanged envelope on the store's revision."""
        value = '200' if limit is None else str(limit)
        if not value.isascii() or not value.isdigit() or int(value) < 1:
            raise MarkError(400, 'schema', 'limit must be a positive integer')
        try:
            revision, stars, notes, noted, next_after = self.store.page(
                rev=rev if shard is None or after is not None else None,
                after=after, limit=min(200, int(value)), uncached=uncached)
        except OSError as error:
            raise MarkError(502, 'read-failure', str(error)) from None
        if stars is None:
            return {'schemaVersion': 1, 'kind': self.name, 'revision': revision, 'unchanged': True}
        return {**self.envelope(revision, stars, notes, noted), 'nextAfter': next_after}

    def note_versions(self, key):
        return self.store.note_versions(key)

    def write(self, shard, body):
        """One item command, as a document set or the legacy item body. Same store either way."""
        if 'set' in body:
            if len(body['set']) != 1:
                raise MarkError(400, 'schema', 'item-favorites writes one key at a time')
            key, value = next(iter(body['set'].items()))
            if not isinstance(value, dict):
                raise MarkError(400, 'schema', 'an item command is an object')
            return self._apply(key, value)
        return self._apply(body['key'], {k: v for k, v in body.items() if k not in ('schemaVersion', 'key')})

    def _apply(self, key, value):
        from item_stars import CaptureError
        fields = set(value)
        try:
            saved = entry = None
            note_reply = None
            if fields <= {'starred', 'ref', 'label'} and value.get('starred') is True and isinstance(value.get('ref'), str):
                capture = getattr(_item_capture, 'fn', None)
                if capture is None:
                    raise CaptureError(404, 'missing', 'that item is not in the ★ history; star it in its conversation')
                entry, saved = self.store.star(key, lambda: capture(key, value['ref'], value.get('label')))
            elif fields == {'starred'} and value.get('starred') is True:
                def never_saved():
                    raise CaptureError(404, 'missing', 'that item is not in the ★ history; star it in its conversation')
                entry, saved = self.store.star(key, never_saved)
            elif value.get('starred') is False and fields <= {'starred', 'ref', 'note'}:
                if 'note' in fields and value['note'] != '':
                    raise ValueError('combined unstar only takes an empty note')
                if 'note' in fields:
                    note_reply = self.store.unstar(key, delete_note=True, snapshot=True)
                else:
                    self.store.unstar(key)
            elif fields & {'note', 'text'} and fields <= note_saves.FIELDS:
                note_reply = self.store.save_note(key, {name: value[name] for name in fields})
            else:
                raise ValueError('an item star is {key, ref, starred: true[, label]}, {key, starred: true} (restore), '
                                 '{key, starred: false[, note: ""]} or {key, note}')
        except CaptureError as error:
            raise MarkError(error.code, error.status, str(error)) from None
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None
        try:
            revision, stars, notes, noted = self.store.snapshot()
        except OSError as error:
            raise MarkError(502, 'read-failure', str(error)) from None
        reply = self.envelope(revision, stars, notes, noted)
        reply['key'] = key
        reply['entry'] = entry
        if saved is not None:
            reply['saved'] = saved
        if isinstance(note_reply, dict):
            reply.update({name: note_reply[name] for name in note_saves.RESULT_FIELDS if name in note_reply})
            if 'noteSaves' in note_reply:
                reply['noteSaves'] = note_reply['noteSaves']
        return reply


KINDS = {kind.name: kind for kind in (RoundReadsKind, ViewSavedKind, ModelChoicesKind, ItemTagsKind, StarsKind,
                                      ShowcaseKind, BookmarksKind, SessionNotesKind, ViewRootsKind, ItemFavoritesKind)}


# @beacon[
#   id=opc-marks@Registry,
#   slice_labels=opc-pane,opc-marks,opc-app-surface,
#   kind=ast,
#   comment=The marks layer's kind registry: declarative descriptors read KINDS without constructing stores; kind requests lazily share one instance per kind, with item-favorites supplied by the pane. Existing read-only polling and promised-batch operation receipts stay in their owning adapters.,
# ]
class Registry:
    """Publish class descriptors without stores, and lazily share one store instance per requested kind."""

    def __init__(self, kinds=None):
        self._made = dict(kinds or {})
        self._lock = threading.Lock()

    # @beacon[
    #   id=opc-marks@Registry.descriptors,
    #   slice_labels=opc-app-surface,opc-pane,opc-marks,
    #   kind=ast,
    #   comment=Export ordered declarative KINDS metadata and browser-compatible ENTITY patterns with shared polling and batch settings; construct no kind or store and preserve read-only Store.reader polling behavior.,
    # ]
    def descriptors(self) -> dict[str, Any]:
        """Static JSON descriptors only; behavior remains code and this call opens no store."""
        return {
            'cadence_ms': 10000, 'batch_limit': 2000, 'document_batch_limit': 100,
            'entity_patterns': {name: '^' + pattern.pattern.replace(r'\Z', '$')
                                for name, pattern in ENTITY.items()},
            'kinds': {name: kind.descriptor() for name, kind in KINDS.items()},
        }

    def kind(self, name):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise MarkError(404, 'missing', 'no such mark kind')
        with self._lock:
            if name not in self._made:
                if name not in KINDS:
                    raise MarkError(404, 'missing', f'no mark kind {name}')
                self._made[name] = KINDS[name]()
            return self._made[name]
