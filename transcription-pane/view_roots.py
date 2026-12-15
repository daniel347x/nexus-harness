"""View's recent roots (the outer history), held in the engine store.

Each root View showed is one `mark_views` row with an opaque `vw_…` id, its root kind/ref, its render spec, the
last open time and device; Dan's note on why it mattered is one `mark_notes(subject_kind='view_recent')` row and
the list limit is `mark_meta['view_roots_limit']`. Every read is one request-scoped `MarkStore` read of those rows
and counters and every change one mark transaction. There is no Library JSON document, no inner-history trail and
no lock file: the phone and the desktop share the one store.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import sys
import time

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
import mark_document
import note_saves
LIMITS = (10, 20, 30, 50, 100)
# The list limit a store that has never recorded one answers: the initial configuration the migration importer
# records ('30'). It is never a repair for a recorded value that cannot be read — that one is a named read
# failure in `ViewRoots._limit`.
DEFAULT_LIMIT = 30
NOTED_MAX = None         # compatibility metadata: null means every noted root stays, without a count cap
ROOT_BYTES = 96 * 1024   # one root entry never outgrows the page's own store
HANDLE_MAX = 200
BODY_LIMIT = 256 * 1024  # one POST
DEVICES = ('phone', 'desktop', 'page', 'framed')
# A root's identity: the opaque view id the store mints, or a legacy key a page opened before the cutover.
KEY = re.compile(r'(?:vw_[0-9a-f]{8,37}|(?:(?:node|subtree|dock):(?:ap:[A-Z0-9]{3,16}|hex:[0-9a-f]{8})'
                 r'|pick:(?:dock|group|parcel|estate):[0-9a-z]{1,16}))')
VIEW_ID = re.compile(r'vw_[0-9a-f]{8,37}')
OPS = {'visit': {'key', 'root'}, 'open': {'key'}, 'note': {'key'}, 'remove': {'key'}, 'limit': {'limit'}}
OPTIONAL = {'visit': {'root_kind', 'root_ref', 'render_spec', 'root_title', 'root_description', 'device'},
            'open': {'device'}, 'note': set()}
NAME_MAX, DESCRIPTION_MAX, DESCRIBE_MAX = 2048, 320, 12
HANDLE = re.compile(r'(?:\[ap:[A-Za-z0-9]{3,16}\]|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})?)')
VIEW_SUMMARY_SKIP_HEADINGS = (
    'task', 'purpose', 'result', 'overview', 'description', 'contents', 'summary',
    'context', 'background', 'introduction',
)
_SKIP_HEADING_RE = re.compile(
    r'#{1,6}\s+(?:' + '|'.join(re.escape(heading) for heading in VIEW_SUMMARY_SKIP_HEADINGS) + r')\s*',
    re.I,
)


def _middle(text, maximum):
    text = ' '.join(text.split())
    return text if len(text) <= maximum else text[:maximum // 2] + '…' + text[-((maximum - 1) // 2):]


# @beacon[
#   id=opc-pane@view_roots._description,
#   slice_labels=opc-app-surface,opc-pane,opc-marks,
#   kind=ast,
#   comment=Extract the first meaningful note line for a View root card; compile the generic-heading filter from VIEW_SUMMARY_SKIP_HEADINGS, the same ten headings published by app_metadata for browser consumers.,
# ]
def _description(note):
    """First meaningful note line, skipping the shared generic headings and dropping only Markdown decoration."""
    comment = False
    for line in note.splitlines():
        line = line.strip()
        if comment:
            comment = '-->' not in line
            continue
        if line.startswith('<!--'):
            comment = '-->' not in line
            continue
        if not line or re.match(r'^(?:↩|```|~~~|[-*_]{3,}\s*$)', line):
            continue
        if _SKIP_HEADING_RE.fullmatch(line):
            continue
        return _middle(re.sub(r'^>\s?', '', re.sub(r'^#{1,6}\s+', '', line)), DESCRIPTION_MAX)
    return ''


def _target(entry):
    """Only a root that actually names ONE node/group; tag/symbol/lens roots aren't their source-map ancestor."""
    if isinstance(entry.get('handle'), str) and HANDLE.fullmatch(entry['handle']):
        return 'node', entry['handle']
    selection = entry.get('selection') or {}
    value = selection.get('value')
    if isinstance(value, str):
        return ('node', value) if HANDLE.fullmatch(value) else ('group', value) if selection.get('kind') != 'estate' else None
    if not isinstance(value, dict):
        return None
    for key in ('node', 'subtree', 'dock', 'group'):
        if isinstance(value.get(key), str):
            return ('group' if key == 'group' else 'node'), value[key]
    if value.get('kind') in ('node', 'dock', 'slice_group') and isinstance(value.get('ref'), str):
        return ('group' if value['kind'] == 'slice_group' else 'node'), value['ref']
    if isinstance(value.get('group_id'), str):
        return 'group', value['group_id']
    if value.get('kind') == 'raw_root' and isinstance(value.get('root_uuid'), str):
        return 'node', value['root_uuid']
    return None


class Missing(LookupError):
    """The root asked for is not (or no longer) in the list."""


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def _root(value):
    """A legacy root entry: an object, a pick (its selection) or a handle, no bigger than its page's own store."""
    if not isinstance(value, dict):
        raise ValueError('a root is an object')
    picked = isinstance(value.get('selection'), dict)
    handle = value.get('handle')
    if not picked and not (isinstance(handle, str) and handle.strip() and len(handle) <= HANDLE_MAX):
        raise ValueError('a root is a pick (selection) or a handle')
    if _size(value) > ROOT_BYTES:
        raise ValueError('a root entry is too large')
    return copy.deepcopy(value)


def _bare_key(raw):
    """One root key with at most one leading ``view:`` stripped; ValueError unless it matches KEY.

    The browser and the marks layer may name a root either ``vw_…`` or ``view:vw_…`` (and a legacy
    page still names ``node:ap:…``); the store itself always works with the bare key.
    """
    if not isinstance(raw, str):
        raise ValueError('a root key is required')
    text = raw[len('view:'):] if raw.startswith('view:') else raw
    if not KEY.fullmatch(text):
        raise ValueError('a root key is required')
    return text


# @beacon[
#   id=opc-pane@ViewRoots,
#   slice_labels=opc-pane,opc-app-surface,
#   kind=ast,
#   comment=Recent roots over the engine store: one mark_views row per root keyed by its opaque vw_ id with kind ref render spec last open and device, the root's note in mark_notes('view_recent'), the list limit in mark_meta, and the revision the recent and note counters together. Every read, describe and versions query opens one request-scoped MarkStore.reader() read of those rows and counters; a visit is either a typed descriptor (root_kind root_ref render_spec title description device) or the legacy key plus root, and open/note/remove/limit each run in one MarkStore.open() mark transaction. describe is a read-only metadata fill, older noted roots stay, and no trail, Library document or lock is read or written.,
# ]
class ViewRoots:
    """Recent roots and their notes for every View page, in the one engine store."""

    def __init__(self, path=None, lock_path=None, clock=time.time):
        self.path = path          # accepted from callers that still pass a Library path; never read
        self.lock_path = lock_path
        self.clock = clock

    # ------------------------------------------------------------------ reading

    @staticmethod
    def _limit(marks):
        """The recorded list limit, or the initial default when the store has never recorded one.

        A recorded value that is not one of LIMITS cannot be read as this document's: it raises
        ``mark_document.ReadFailure`` naming the recorded value, so a client answers an honest read error and
        never a silently repaired limit."""
        raw = marks.get_meta('view_roots_limit')
        if raw is None:
            return DEFAULT_LIMIT
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise mark_document.ReadFailure(
                f'recent roots cannot be read: the recorded list limit {raw!r} is not a number') from None
        if value not in LIMITS:
            raise mark_document.ReadFailure(
                'recent roots cannot be read: the recorded list limit ' + str(value) + ' is not one of '
                + ', '.join(map(str, LIMITS)))
        return value

    @staticmethod
    def _revision(marks):
        """The list's own monotonic revision: a view write, a note write or a limit change moves it."""
        return f"{marks.revision('view-roots')}.{marks.revision('view_recent')}.{ViewRoots._limit(marks)}"

    @staticmethod
    def _card(view, note):
        live = note is not None and note.state == 'live'
        return {'key': view.view_id, 'view_id': view.view_id, 'viewId': view.view_id,
                'root_kind': view.root_kind, 'root_ref': view.root_ref,
                'rootKind': view.root_kind, 'rootRef': view.root_ref,
                'renderSpec': view.render_spec, 'rootTitle': view.root_title,
                'rootDescription': view.root_description,
                'root': {'id': 1, 'root': True, 'kind': view.root_kind,
                         'how': view.root_kind if view.root_kind in ('node', 'subtree', 'dock') else 'node',
                         'handle': view.root_ref, 'name': view.root_title,
                         'description': view.root_description},
                'count': 1, 'cursor': 0, 'note': note.text if live else '',
                'device': view.last_device, 'created': view.created_at,
                'visited': view.last_opened_at, 'saved': view.saved_at}

    def _listed(self, marks, key=None):
        """The list, most recently used first, at most `limit` plus every older root that carries a note."""
        notes = {row.subject_id: row for row in marks.list_notes('view_recent', include_captured=False)}
        limit = self._limit(marks)
        views = marks.list_views(recent=True)
        kept = views[:limit] + [view for view in views[limit:] if view.view_id in notes]
        out = {'schemaVersion': 1, 'limit': limit, 'limits': list(LIMITS), 'notedMax': NOTED_MAX,
               'roots': [self._card(view, notes.get(view.view_id)) for view in kept]}
        if key is not None:
            opened = next((card for card in out['roots'] if card['key'] == key), None)
            if opened is None:
                raise Missing('that root is no longer in the list')
            out['opened'] = opened
        return out

    def read(self, key=None, *, snapshot=False, rev=None):
        """The list; with a key, also that root's card as `opened`, changing nothing. Both ``vw_…`` and
        ``view:vw_…`` are accepted. snapshot pairs the list with its own revision; every answer is one
        request-scoped store read of the roots, their notes and the limit."""
        key = _bare_key(key) if key is not None else None
        with mark_document.read_marks() as marks:
            revision = self._revision(marks)
            if snapshot and key is None and rev is not None and rev == revision:
                return revision, None
            out = self._listed(marks, key)
        return (revision, out) if snapshot else out

    # ------------------------------------------------------------------ changes

    def _visit_identity(self, args, marks):
        """(root_kind, root_ref, render_spec, root_title, root_description) a visit names."""
        root_kind, root_ref = args.get('root_kind'), args.get('root_ref')
        spec = args.get('render_spec')
        key = args.get('key')
        if root_kind is None and isinstance(key, str):
            existing = marks.get_view(key)
            if existing is not None:
                root_kind, root_ref = existing.root_kind, existing.root_ref
                spec = existing.render_spec if spec is None else spec
        if root_kind is None and isinstance(args.get('root'), dict):
            target = _target(args['root'])
            if target is not None:
                kind, ref = target
                root_kind, root_ref = ('node' if kind == 'node' else 'group'), ref
                spec = _root(args['root']) if spec is None else spec
        from engine.mark.store import VIEW_ROOT_KINDS
        if root_kind not in VIEW_ROOT_KINDS or not isinstance(root_ref, str) or not root_ref:
            raise ValueError('a visit needs root_kind and root_ref, a known view key, or a root object')
        if spec is None:
            spec = {'root': root_ref}
        if not isinstance(spec, dict):
            raise ValueError('a render spec is an object')
        return root_kind, root_ref, spec, args.get('root_title'), args.get('root_description')

    def apply(self, args, *, snapshot=False):
        """One change from a View page: {schemaVersion 1, op, …} → the list (and, for visit/open, `opened`).
        Notes accept C8 field-only saves and optional typed parts; every change is one mark transaction, and a
        recorded list limit that cannot be read refuses the change before any row is written."""
        if not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1:
            raise ValueError('a change needs schemaVersion 1')
        op = args.get('op')
        if op not in OPS:
            raise ValueError('op is visit, open, note, remove or limit')
        fields = set(args) - {'schemaVersion', 'op'}
        if op == 'note':
            if 'key' not in fields or fields - {'key'} - note_saves.FIELDS:
                raise ValueError('note takes key and ' + ', '.join(sorted(note_saves.FIELDS)))
        elif op == 'visit':
            if fields - (OPS['visit'] | OPTIONAL['visit']):
                raise ValueError('visit takes ' + ', '.join(sorted(OPS['visit'] | OPTIONAL['visit'])))
        else:
            if not OPS[op] <= fields or fields - OPS[op] - OPTIONAL.get(op, set()):
                raise ValueError(op + ' takes exactly ' + ', '.join(sorted(OPS[op] | OPTIONAL.get(op, set()))))
        key = args.get('key')
        if key is not None:
            key = _bare_key(key)
            args = {**args, 'key': key}
        if op == 'visit':
            # A descriptor-only visit (root_kind + root_ref, or a legacy root object) is the browser's
            # normal form; a legacy {op: 'visit', key, root} keeps working too.
            if key is None and not (isinstance(args.get('root'), dict)
                                    or (isinstance(args.get('root_kind'), str)
                                        and isinstance(args.get('root_ref'), str))):
                raise ValueError('a visit needs a root key, root_kind and root_ref, or a root object')
        elif op != 'limit' and not key:
            raise ValueError('a root key is required')
        device = args.get('device')
        if device is not None and device not in DEVICES:
            raise ValueError('device is phone, desktop, page or framed')
        if op == 'limit' and args['limit'] not in LIMITS:
            raise ValueError('limit is one of ' + ', '.join(map(str, LIMITS)))
        request = note_saves.request('view-roots', 'view:' + key,
                                     {name: args[name] for name in note_saves.FIELDS if name in args},
                                     normalize=str.strip) if op == 'note' else None
        with mark_document.open_marks(self.clock) as marks:
            self._limit(marks)  # a recorded limit that cannot be read refuses the change before any row is written
            if op == 'visit':
                root_kind, root_ref, spec, title, description = self._visit_identity(args, marks)
                view = marks.open_view(root_kind, root_ref, render_spec=spec, root_title=title,
                                       root_description=description, device=device)
                revision = self._revision(marks)
                out = self._listed(marks, view.view_id)
            elif op == 'open':
                view = marks.get_view(key)
                if view is None:
                    raise Missing('that root is no longer in the list')
                marks.open_view(view.root_kind, view.root_ref, render_spec=view.render_spec,
                                root_title=view.root_title, root_description=view.root_description,
                                device=device)
                revision = self._revision(marks)
                out = self._listed(marks, key)
            elif op == 'note':
                if marks.get_view(key) is None:
                    raise Missing('that root is no longer in the list')
                _row, outcome = marks.put_note('view_recent', key, text=request.text, parts=request.parts,
                                               base=None if request.base is note_saves.MISSING else request.base,
                                               operation_id=request.operationId, retry=request.retry)
                revision = self._revision(marks)
                out = note_saves.attach(self._listed(marks, key),
                                        {'view:' + key: note_saves.map_outcome(outcome)}, revision)
                return (revision, out) if snapshot else out
            elif op == 'remove':
                marks.forget_view(key, remove_recent=True)
                revision = self._revision(marks)
                out = self._listed(marks)
            else:
                marks.set_meta('view_roots_limit', str(args['limit']))
                revision = self._revision(marks)
                out = self._listed(marks)
        return (revision, out) if snapshot else out

    # ------------------------------------------------------------------ versions and metadata

    def note_versions(self, key):
        """This root's exact C8 versions from mark_history; no recovery folder. Both ``vw_…`` and
        ``view:vw_…`` are accepted."""
        view_id = _bare_key(key)
        if not VIEW_ID.fullmatch(view_id):
            raise ValueError('a root key is required')
        with mark_document.read_marks() as marks:
            return marks.note_versions('view_recent', view_id)

    # @beacon[
    #   id=opc-pane@ViewRoots.describe,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Compatibility metadata fill: resolve names for the listed roots that have none through the caller's cache-only reader and merge them into the answered cards, top level and card.root with metadataVersion 1 so the page adopts them. Keys are normalized through _bare_key, so both vw_… and view:vw_… are accepted and a duplicate after normalization is refused. Read-only: the list is one request-scoped store read taken before any metadata read and a describe never reorders recents, rewrites a view or resurrects a removal. A metadata read that fails for one root is reported as that root's own metadataError beside the card, never dropped and never spread to the other roots.,
    # ]
    def describe(self, args, read_metadata, *, snapshot=False):
        """Resolve metadata outside any store read, merge into this answer only; nothing is rewritten."""
        if (not isinstance(args, dict) or set(args) != {'schemaVersion', 'op', 'keys'}
                or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                or args.get('op') != 'describe'):
            raise ValueError('describe takes exactly schemaVersion 1, op and keys')
        keys = args['keys']
        if not isinstance(keys, list) or not 1 <= len(keys) <= DESCRIBE_MAX:
            raise ValueError(f'describe takes 1 to {DESCRIBE_MAX} distinct root keys')
        normalized = [_bare_key(key) for key in keys]
        if len(set(normalized)) != len(normalized):
            raise ValueError(f'describe takes 1 to {DESCRIBE_MAX} distinct root keys')
        wanted = set(normalized)
        with mark_document.read_marks() as marks:
            revision = self._revision(marks)
            out = self._listed(marks)
        for card in out['roots']:
            if card['key'] not in wanted or card.get('rootTitle'):
                continue
            target = _target(card.get('root') or {})
            if not target:
                continue
            try:
                name, note = read_metadata(*target)
            except Exception as error:  # Reported on its own card, never dropped and never spread.
                card['metadataError'] = str(error) or error.__class__.__name__
                continue
            if not isinstance(name, str) or not isinstance(note, str):
                card['metadataError'] = 'the metadata reader answered neither a name nor a note'
                continue
            if name.strip():
                card['rootTitle'] = _middle(name, NAME_MAX)
                card['root']['name'] = card['rootTitle']
            card['rootDescription'] = _description(note)
            card['root']['description'] = card['rootDescription']
            card['root']['metadataVersion'] = 1
        return (revision, out) if snapshot else out
