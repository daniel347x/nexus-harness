"""C8 note decisions and the wire result of a save, called by the stores that own the mark tables.

This module owns no store and no lock and touches no file: the owning store opens MarkStore and calls
put_note, which runs the C8 decision under that store's own transaction. Exact versions are read back from
mark_history; app-marks/recovery/ is retired.
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
from uuid import uuid4

MISSING = object()
FIELDS = frozenset({'base', 'text', 'operationId', 'retry', 'note', 'parts'})
NOTE_LIMIT = 16000
RESULT_FIELDS = frozenset({'outcome', 'current', 'keptVersionId', 'snapshotRevision', 'noteSaves'})
# MarkStore's domain outcome -> the C8 wire name the pages have always read.
OUTCOMES = {'saved': 'applied', 'unchanged': 'applied', 'merged': 'merged', 'displaced': 'keptBoth'}


def normalized(text):
    """The established item/session legacy note normalization, not a recovery-text transformation."""
    return text.replace('\r\n', '\n').replace('\r', '\n').strip()


@dataclass(frozen=True)
class NoteSave:
    kind: str
    entityKey: str
    base: object
    text: str
    operationId: str
    retry: bool
    submitted: str
    submitted_base: object = MISSING
    parts: list | None = None


def request(kind, key, payload, *, normalize=None):
    """Adapt the field-only grammar or legacy {note}; modern text/base remain exact Unicode strings.

    Legacy normalization stays at the adapter boundary. `parts` is the optional typed note parts list the
    note-capable kinds pass through; MarkStore validates each part before anything is written. No length
    bound applies to base/evidence.
    """
    if not isinstance(payload, dict) or set(payload) - FIELDS or len({'text', 'note'} & set(payload)) != 1:
        raise ValueError('a note save is {base?, text, operationId?, retry?, parts?}, or legacy {note}')
    submitted = payload.get('text', payload.get('note'))
    base = payload.get('base', MISSING)
    operation = payload.get('operationId', uuid4().hex)
    retry = payload.get('retry', False)
    parts = payload.get('parts')
    if parts is not None and (not isinstance(parts, list) or any(not isinstance(part, dict) for part in parts)):
        raise ValueError('parts is a list of note-part objects')
    if not isinstance(submitted, str) or (base is not MISSING and not isinstance(base, str)):
        raise ValueError('note text and an optional base are text')
    if not isinstance(operation, str) or not operation or type(retry) is not bool:
        raise ValueError('operationId is nonempty text and retry is Boolean')
    text, compared_base = submitted, base
    if 'note' in payload and normalize is not None:
        text = normalize(text)
        if base is not MISSING:
            compared_base = normalize(base)
    if len(text) > NOTE_LIMIT:
        raise ValueError(f'a note is at most {NOTE_LIMIT} characters')
    return NoteSave(kind, key, compared_base, text, operation, retry, submitted, base, parts)


def version_id(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _edits(base, changed):
    return [(a, b, changed[c:d]) for op, a, b, c, d in
            SequenceMatcher(None, base, changed, autojunk=False).get_opcodes() if op != 'equal']


# @beacon[
#   id=opc-marks@merge_note_lines,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Joins only unambiguous non-overlapping line edits: forward and reverse geometry must agree and a repeated-line deletion must not slide. Overlap deletion versus edit and an over-16000 result keep separate exact versions instead.,
# ]
def merge_lines(base, current, incoming):
    """Return a unique line-level non-overlap merge, or None; never crop or reject the save."""
    if not current or not incoming:
        return None  # delete versus edit is kept separately
    original, left, right = (text.splitlines(keepends=True) for text in (base, current, incoming))
    edits = []
    for changed in (left, right):
        forward = _edits(original, changed)
        reverse = [(len(original) - b, len(original) - a, list(reversed(lines)))
                   for a, b, lines in reversed(_edits(list(reversed(original)), list(reversed(changed))))]
        if forward != reverse:
            return None
        for edit in forward:
            a, b, lines = edit
            # Longest-block diff can choose the same alignment in both directions even when deleting
            # one of adjacent identical lines. Such a deletion can slide and has no unique line identity.
            if not lines and a < b and ((a > 0 and original[a - 1] == original[b - 1])
                                       or (b < len(original) and original[a] == original[b])):
                return None
            if edit not in edits:
                edits.append(edit)
    edits.sort(key=lambda edit: (edit[0], edit[1]))
    for first, second in zip(edits, edits[1:]):
        a, b, _ = first
        c, d, _ = second
        if c < b or (a == b and a == c) or (c == d and c == b):
            return None
    merged, at = [], 0
    for a, b, lines in edits:
        merged.extend(original[at:a])
        merged.extend(lines)
        at = b
    merged.extend(original[at:])
    result = ''.join(merged)
    return result if len(result) <= NOTE_LIMIT else None


# @beacon[
#   id=opc-marks@map_outcome,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Maps one MarkStore NoteSaveOutcome to the C8 wire result the pages have always read: saved and unchanged apply, merged merges, displaced keeps both exact versions. Carries the current text and the locked snapshot revision, never a file witness.,
# ]
def map_outcome(result):
    """The one C8 wire result for a MarkStore NoteSaveOutcome under the owning store's transaction."""
    wire = {'outcome': OUTCOMES[result.outcome], 'current': result.current,
            'snapshotRevision': result.snapshot_revision}
    if result.kept_version_id:
        wire['keptVersionId'] = result.kept_version_id
    return wire


def attach(reply, results, snapshot):
    """Add C8 results to the owning store's committed reply (never before its transaction ends)."""
    if not results:
        return reply
    results = {key: {**result, 'snapshotRevision': result.get('snapshotRevision', snapshot)}
               for key, result in results.items()}
    if len(results) == 1:
        return {**reply, **next(iter(results.values()))}
    return {**reply, 'noteSaves': results, 'snapshotRevision': snapshot}
