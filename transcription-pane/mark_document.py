"""The marks layer's single-document adapter over the engine's mark tables, dispatching by kind.

Each kind is one permanent document of valued entries, now held in the engine store through `MarkStore`:
`view-saved` in `mark_views(saved=1)` + `mark_notes('view_saved')`, `model-choices` in
`mark_marks(kind='model')`, `item-tags` in `mark_tag_defs` + `mark_marks(kind='tag')`. Reads answer from the
process `AppRoomHub`'s frozen RAM projection (`hub_mark_projection`); the one `open_marks()` door is the writer,
and every write is one mark transaction whose committed event wakes the Hub. There is no Library document, no
recovery folder and no per-request reader: C8 versions are `mark_history`.
"""
from __future__ import annotations

from contextlib import contextmanager
import sys
from pathlib import Path
import time

import hub_mark_projection
import note_saves

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

SCHEMA = 1


class ReadFailure(Exception):
    """A document that cannot be read as this kind's: the route answers 502 and the page keeps its last state."""


@contextmanager
def open_marks(clock=time.time):
    """The one WRITE door to the engine's mark tables: ``MarkStore.open()`` for one mark transaction.

    Reads answer from the process ``AppRoomHub`` RAM snapshot (``hub_mark_projection``) and never open a store.
    After a block that completed normally the committed event id is handed to ``AppRoomHub.refresh_domain_sync``
    so the next read sees its own write; a no-op write (``None``) skips the wait, and a failed block refreshes
    nothing. A refresh that cannot catch up raises the Hub's own timeout/unavailable error to the route (HTTP 503
    with ``committed: true``)."""
    from engine.mark import MarkStore
    marks = MarkStore.open(clock=clock)
    completed = False
    try:
        yield marks
        completed = True
    finally:
        event_id = marks.last_event_id if completed else None
        marks.close()
    if event_id is not None:
        hub_mark_projection.hub().refresh_domain_sync(event_id)


# @beacon[
#   id=opc-pane@MarkDocument,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=The single-document adapter over the engine's mark tables, dispatching by kind: saved views from mark_views(saved=1) and their own view_saved notes, model choices from mark_marks(kind='model'), tag definitions and assignments from mark_tag_defs and mark_marks(kind='tag'). Reads answer from the AppRoomHub's frozen RAM projection and versions from its one serialized note read; every write runs in one mark transaction and wakes the Hub with its committed event. No Library JSON, recovery file or per-request reader is opened.,
# ]
class MarkDocument:
    """{entity key: value} for one kind, in the one engine store shared by every pane tab and device."""

    def __init__(self, kind, mark, path=None, lock_path=None, *, valid=None, clock=time.time):
        self.kind = kind
        self.valid = valid or (lambda key, value: True)  # (key, value) -> keep it on read
        self.clock = clock

    # ------------------------------------------------------------------ revisions and entries

    def _revision(self, marks):
        """The document's own monotonic revision: every counter a write to it can move."""
        if self.kind == 'view-saved':
            return f"{marks.revision('view-saved')}.{marks.revision('view_saved')}"
        if self.kind == 'model-choices':
            return marks.revision('model-choices')
        return marks.revision('item-tags')

    def _entries(self, marks):
        if self.kind == 'view-saved':
            notes = {row.subject_id: row for row in marks.list_notes('view_saved', include_captured=False)}
            entries = {}
            for view in marks.list_views(saved=True):
                note = notes.get(view.view_id)
                live = note is not None and note.state == 'live'
                entries['view:' + view.view_id] = {
                    'view_id': view.view_id, 'viewId': view.view_id,
                    'root_kind': view.root_kind, 'root_ref': view.root_ref,
                    'rootKind': view.root_kind, 'rootRef': view.root_ref,
                    'renderSpec': view.render_spec, 'rootTitle': view.root_title,
                    'rootDescription': view.root_description,
                    'saved': view.saved_at, 'visited': view.last_opened_at, 'device': view.saved_device,
                    'note': note.text if live else '',
                    **({'noted': note.noted_at} if live and note.noted_at else {}),
                }
            return entries
        if self.kind == 'model-choices':
            entries = {}
            for row in marks.list_marks('model'):
                value = self._model_value(row.meta)
                if self.valid(row.subject, value):
                    entries[row.subject] = value
            return entries
        entries = {'tag:' + defn.tag_id: {'name': defn.name, 'color': defn.color, 'created': defn.created_at}
                   for defn in marks.list_tag_defs()}
        for row in marks.list_marks('tag'):
            entries.setdefault(_wire(row.subject), {'tags': []})['tags'].append(row.value)
        return entries

    @staticmethod
    def _model_value(meta):
        value = {'pinned': bool(meta.get('pinned'))}
        if meta.get('used_at') is not None:
            value['usedAt'] = meta['used_at']
        if meta.get('variant'):
            value['variant'] = meta['variant']
        return value

    def _reply(self, marks, results):
        revision = self._revision(marks)
        return note_saves.attach({'schemaVersion': SCHEMA, 'kind': self.kind, 'revision': revision,
                                  'entries': self._entries(marks)}, results, revision)

    # ------------------------------------------------------------------ read

    def read(self, rev=None):
        """The GET reply {schemaVersion, kind, revision, entries}; {…, unchanged: true} while `rev` still matches.

        Entries and the revision come from the Hub's RAM projection of this kind (one coherent snapshot), never a
        per-request store; the model-choice read filter is this instance's own, as on a write reply."""
        document = hub_mark_projection.hub().marks_document(self.kind)
        revision = document['revision']
        if rev is not None and rev == revision:
            return {'schemaVersion': SCHEMA, 'kind': self.kind, 'revision': revision, 'unchanged': True}
        entries = document['entries']
        if self.kind == 'model-choices':
            entries = {key: value for key, value in entries.items() if self.valid(key, value)}
        return {'schemaVersion': SCHEMA, 'kind': self.kind, 'revision': revision, 'entries': entries}

    # ------------------------------------------------------------------ write

    def write(self, changes, check):
        """Apply {entity key: value | null} in ONE mark transaction; ValueError refuses the whole change.

        A saved view is a note-only C8 save, a typed descriptor save, or null (unsave). A model choice is a
        partial command merged into the fresh entry. An item tag is a definition put/delete or an
        assignment command; deleting a definition cascades to its assignments in the same transaction.
        """
        with open_marks(self.clock) as marks:
            if self.kind == 'view-saved':
                results = self._write_views(marks, changes, check)
            elif self.kind == 'model-choices':
                results = self._write_models(marks, changes, check)
            else:
                results = self._write_tags(marks, changes, check)
            return self._reply(marks, results)

    def _write_views(self, marks, changes, check):
        results = {}

        def commit(store):
            for key, value in changes.items():
                view_id = key[len('view:'):] if key.startswith('view:') else key
                if value is None:
                    store.forget_view(view_id)
                    continue
                if _note_only(value):
                    note, outcome = _put_note(store, self.kind, key, view_id, value)
                    results[key] = note_saves.map_outcome(outcome)
                    continue
                checked = check(key, value, None, self.clock())
                store.save_view(view_id=view_id, root_kind=checked.get('root_kind'),
                                root_ref=checked.get('root_ref'), render_spec=checked.get('render_spec'),
                                root_title=checked.get('root_title'),
                                root_description=checked.get('root_description'),
                                device=checked.get('device'))
                if checked.get('note'):
                    note, outcome = _put_note(store, self.kind, key, view_id, {'text': checked['note']})
                    results[key] = note_saves.map_outcome(outcome)

        marks.batch(commit)
        return results

    def _write_models(self, marks, changes, check):
        def commit(store):
            now = self.clock()
            for key, value in changes.items():
                if value is None:
                    store.clear_mark(key, 'model', retain=False)
                    continue
                existing = store.get_mark(key, 'model')
                old = self._model_value(existing.meta) if existing is not None else None
                fresh = check(key, value, old, now)
                store.set_mark(key, 'model', value=fresh.get('variant') or '',
                               meta={'pinned': bool(fresh.get('pinned')), 'used_at': fresh.get('usedAt'),
                                     'variant': fresh.get('variant')}, preserve_set_at=False)

        marks.batch(commit)
        return {}

    def _write_tags(self, marks, changes, check):
        def commit(store):
            now = self.clock()
            defs = {defn.tag_id: defn for defn in store.list_tag_defs(include_cleared=True)}
            for key, value in changes.items():
                form = _entity(key)
                if form == 'tag':
                    tag_id = key[len('tag:'):]
                    if value is None:
                        store.delete_tag_def(tag_id)
                        continue
                    stored = defs.get(tag_id)
                    old = ({'name': stored.name, 'color': stored.color, 'created': stored.created_at}
                           if stored is not None and stored.cleared_at is None else None)
                    fresh = check(key, value, old, now)
                    store.put_tag_def(tag_id, name=fresh['name'], color=fresh['color'],
                                      created_at=fresh['created'],
                                      expected_version=stored.version if stored is not None else None)
                    continue
                subject = _canonical(key)
                assigned = [row.value for row in store.list_marks('tag', subject=subject)]
                fresh = check(key, value, {'tags': assigned} if assigned else None, now)
                wanted = fresh['tags'] if fresh else []
                for tag in assigned:
                    if tag not in wanted:
                        store.clear_mark(subject, 'tag', value=tag, retain=False)
                for tag in wanted:
                    if tag not in assigned:
                        store.set_mark(subject, 'tag', value=tag, preserve_set_at=False)

        marks.batch(commit)
        return {}

    # ------------------------------------------------------------------ versions

    def note_versions(self, key):
        """One saved view's exact C8 versions from mark_history; no other document kind keeps notes."""
        if self.kind != 'view-saved':
            raise ValueError(f'{self.kind} keeps no note versions')
        view_id = key[len('view:'):] if key.startswith('view:') else key
        return hub_mark_projection.hub().view_note_versions(view_id)


def _note_only(value):
    return isinstance(value, dict) and bool(set(value) & {'text', 'note'}) and set(value) <= note_saves.FIELDS


def _put_note(store, kind, key, subject_id, payload):
    request = note_saves.request(kind, key, payload)
    return store.put_note('view_saved', subject_id, text=request.text, parts=request.parts,
                          base=None if request.base is note_saves.MISSING else request.base,
                          operation_id=request.operationId, retry=request.retry)


def _canonical(key):
    from engine.mark.addresses import to_canonical
    return to_canonical(key)


def _wire(subject):
    from engine.mark.addresses import to_wire
    return to_wire(subject)


def _entity(key):
    if not isinstance(key, str) or not key:
        raise ValueError('an entity key is text')
    if key.startswith('tag:'):
        return 'tag'  # A tag id addresses mark_tag_defs; only item/view/program keys are mark subjects.
    _canonical(key)
    return key.split(':', 1)[0]
