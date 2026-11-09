"""C8 note decisions and exact recovery evidence, called under the owning store's existing locks.

This module does not own a canonical store or a lock. The caller fresh-reads, calls save, publishes its
ordinary document if current changed, and only then attaches the locked snapshot to the reply. Recovery
is evidence, never a receipt authorizing a write, and is never read to finish an earlier save.
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import mark_files

MISSING = object()
FIELDS = frozenset({'base', 'text', 'operationId', 'retry', 'note'})
NOTE_LIMIT = 16000
RESULT_FIELDS = frozenset({'outcome', 'current', 'keptVersionId', 'snapshotRevision', 'noteSaves'})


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


def request(kind, key, payload, *, normalize=None):
    """Adapt the field-only grammar or legacy {note}; modern text/base remain exact Unicode strings.

    Legacy normalization stays at the adapter boundary. Even there recovery stores the raw submitted
    note and base, not their normalized current-note spelling. No length bound applies to base/evidence.
    """
    if not isinstance(payload, dict) or set(payload) - FIELDS or len({'text', 'note'} & set(payload)) != 1:
        raise ValueError('a note save is {base?, text, operationId?, retry?}, or legacy {note}')
    submitted = payload.get('text', payload.get('note'))
    base = payload.get('base', MISSING)
    operation = payload.get('operationId', uuid4().hex)
    retry = payload.get('retry', False)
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
    return NoteSave(kind, key, compared_base, text, operation, retry, submitted, base)


def revision(path):
    """A locked canonical snapshot witness; only an absent file means '0', not a failed stat."""
    try:
        stat = Path(path).stat()
    except FileNotFoundError:
        return '0'
    return f'{stat.st_mtime_ns}-{stat.st_size}'


def version_id(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _folder(root, kind, key):
    return Path(root) / kind / hashlib.sha256(key.encode('utf-8')).hexdigest()


def _read_evidence(path, kind, key):
    state, data, error = mark_files.read_document(path)
    if state == 'absent':
        return None
    if (state != 'ok' or not isinstance(data, dict) or data.get('kind') != kind
            or data.get('entityKey') != key or not isinstance(data.get('attempts'), list)
            or any(not isinstance(a, dict) or not isinstance(a.get('submitted'), str)
                   or any(not isinstance(a[f], str) for f in ('base', 'displaced') if f in a)
                   for a in data['attempts'])):
        raise OSError(f'note recovery cannot be read: {path}: {error or state}')
    return data


def _keep(root, save, *, displaced=MISSING):
    # Percent encoding keeps opaque operation IDs inside one filename without restricting their alphabet.
    path = _folder(root, save.kind, save.entityKey) / (quote(save.operationId, safe='') + '.json')
    data = _read_evidence(path, save.kind, save.entityKey)
    if data is None:
        data = {'schemaVersion': 1, 'kind': save.kind, 'entityKey': save.entityKey,
                'operationId': save.operationId, 'attempts': []}
    attempt = {'submitted': save.submitted}
    if save.submitted_base is not MISSING:
        attempt['base'] = save.submitted_base
    if displaced is not MISSING:
        attempt['displaced'] = displaced
    if attempt not in data['attempts']:
        data['attempts'].append(attempt)
        mark_files.publish(path, (json.dumps(data, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))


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
#   id=opc-marks@save_note,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=The ordered C8 decision under the existing owning store lock: equality then unchanged base then retry then displacement. Durable exact recovery precedes the owner's canonical write; sidecars never authorize replay or an old-ID reapplication.,
# ]
def save(request, current, recovery_root):
    """Prepare a note result; the owner must publish changed current before returning a successful ACK.

    No I/O exception is converted to success. In particular the owner's replace/read-back may fail after
    recovery landed; the result then never escapes as an ACK and retry follows actual current bytes.
    """
    if request.text == current:
        return {'outcome': 'applied', 'current': current}
    if request.base is not MISSING and request.base == current:
        return {'outcome': 'applied', 'current': request.text}
    if request.retry:
        _keep(recovery_root, request)
        return {'outcome': 'keptBoth', 'current': current, 'keptVersionId': version_id(request.submitted)}
    _keep(recovery_root, request, displaced=current)
    merged = merge_lines(request.base, current, request.text) if request.base is not MISSING else None
    return {'outcome': 'merged' if merged is not None else 'keptBoth',
            'current': merged if merged is not None else request.text, 'keptVersionId': version_id(current)}


def attach(reply, results, snapshot):
    """Add C8 results only after the owning store's verified publication and locked snapshot."""
    if not results:
        return reply
    results = {key: {**result, 'snapshotRevision': result.get('snapshotRevision', snapshot)}
               for key, result in results.items()}
    if len(results) == 1:
        return {**reply, **next(iter(results.values()))}
    return {**reply, 'noteSaves': results, 'snapshotRevision': snapshot}


# @beacon[
#   id=opc-marks@note_versions,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=On-demand exact distinct current submitted displaced and base versions plus their evidence; the caller supplies the canonical text and revision under its existing store lock. No loader expiry polling or replay authority.,
# ]
def versions(root, kind, key, current, snapshot):
    """Read exact evidence on demand, including after restart; identical strings count only once."""
    found = {version_id(current): current}
    evidence = []
    folder = _folder(root, kind, key)
    # iterdir, unlike glob, propagates an unreadable directory rather than claiming there are no versions.
    try:
        paths = sorted(folder.iterdir())
    except FileNotFoundError:
        paths = []
    for path in paths:
        if path.suffix != '.json':
            continue
        data = _read_evidence(path, kind, key)
        if data is None:
            raise OSError(f'note recovery disappeared while reading: {path}')
        evidence.append(data)
        for attempt in data['attempts']:
            for field in ('submitted', 'displaced', 'base'):
                if field in attempt:
                    found[version_id(attempt[field])] = attempt[field]
    return {'schemaVersion': 1, 'kind': kind, 'entityKey': key, 'current': current,
            'snapshotRevision': snapshot, 'versionCount': len(found),
            'versions': [{'id': ident, 'text': text} for ident, text in found.items()], 'evidence': evidence}
