"""The one permanent-key item reader (U15).

``locate_item``, ``read_item`` and ``read_row`` are the only whole-span, relocation
and exact-row reads. Refs and positions are hints. Every returned part is checked
against the stamped key. A whole read follows the reader's own continuations,
including parts earlier than a near-end hint, and proves both ends from reader
evidence or labels the result partial (with a reason) or preview. The end is a
later different item key or source exhaustion: a keyless row, or this message's
own tool row, is not the end. An empty indexing or validating answer is asked
again, with no count, until the reader returns rows or a terminal status. It is
not absence and not proof the span ended. No page-count cap, no timeout, no
second cache, no star written here.
"""
from __future__ import annotations

import item_keys

# A still-indexing or still-validating reader is asked again, as locate_item does,
# with no count. An unchanged sourceProgress is not a stop: the native reader
# re-checks a grown prefix one chunk per request and reports the same progress
# until that chunk finishes. Two empty answers are not a boundary.
_INDEXING = ('indexing', 'validating')


class ItemReadError(Exception):
    """The item could not be read. ``status`` ``changed`` means no reader holds the key."""

    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


def _partial(reason):
    return {'status': 'partial', 'reason': reason}


def _carries(row, key):
    if not isinstance(row, dict):
        return False
    star = row.get('star')
    if isinstance(star, dict) and star.get('key') == key:
        return True
    return any(isinstance(call, dict) and isinstance(call.get('star'), dict) and call['star'].get('key') == key
               for call in row.get('calls') or [])


def _call_of(row, key):
    for call in row.get('calls') or []:
        if isinstance(call, dict) and isinstance(call.get('star'), dict) and call['star'].get('key') == key:
            return call
    return None


def _page_rows(page):
    if not isinstance(page, dict):
        return []
    return [row for row in [*(page.get('events') or []), *(page.get('eventUpdates') or [])]
            if isinstance(row, dict) and type(row.get('seq')) is int]


def _rows_exhausted(backend, page):
    """No further rows, by this source's own end facts.

    History's ``rowsAhead`` is always 0, even mid-conversation: only ``hasMore``
    ends it. Claude's ``hasMore`` includes metadata; ``rowsAhead`` does not.
    OpenCode's ``rowsAhead`` equals ``hasMore``. A page that names none of these
    (a one-page test double) is exhausted.
    """
    if not isinstance(page, dict):
        return True
    if backend == 'history':
        return not page.get('hasMore')
    if backend == 'claude':
        ahead = page.get('rowsAhead')
        if ahead is False or ahead == 0:
            return True
        if ahead is True:
            return False
        return not page.get('hasMore') and not page.get('indexingContinuation')
    if page.get('hasMore') or page.get('rowsAhead'):
        return False
    if 'hasMore' in page or 'rowsAhead' in page:
        return True
    return not page.get('nextCursor') and not page.get('indexingContinuation')


def _continue(page):
    """The reader's own next step: a continuation cursor, or an indexing re-ask. None when the source has stopped."""
    if not isinstance(page, dict):
        return None
    cursor = page.get('nextCursor') if page.get('hasMore') else None
    cursor = cursor or page.get('indexingContinuation')
    if cursor:
        return ('cursor', cursor, page.get('fileEpoch'))
    if page.get('status') in _INDEXING:
        return ('reask', None, page.get('fileEpoch'))
    return None


def _ask(read_page, backend, address, start, cursor=None, epoch=None):
    if cursor:
        return read_page(backend, address, None, cursor=cursor, file_epoch=epoch)
    return read_page(backend, address, 0 if start is None else start)


def _relocate(error):
    """An expired handle, a changed epoch or a missing address: try the next reader. Not a neighbour."""
    if type(error).__name__ == 'HistoryRequestGone':
        return True
    code, status = getattr(error, 'code', None), getattr(error, 'status', None)
    return code in (404, 409) or status in ('stale', 'stale-epoch', 'changed', 'missing', 'gone')


def _ingest(page, rows, pages):
    added = 0
    for row in _page_rows(page):
        seq = row['seq']
        if seq not in rows:
            added += 1
        rows[seq] = row
        pages[seq] = page
    return added


def _end_by_neighbour(rows, key, matches):
    """A later row proves the end only when it carries a different item key.

    A keyless row (reasoning, thinking, meta, a still-partial row) and a row
    whose calls are all keyed under this message (``key/…``) never prove the
    end. The walk follows the reader past them. Source exhaustion is a separate
    proof, applied by the caller, not here.
    """
    last = max(matches)
    prefix = key + '/'
    for seq in sorted(seq for seq in rows if seq > last):
        row = rows[seq]
        if not isinstance(row, dict) or _carries(row, key):
            continue
        star = row.get('star')
        other = star.get('key') if isinstance(star, dict) else None
        if isinstance(other, str) and other and other != key and not other.startswith(prefix):
            return True
        for call in row.get('calls') or []:
            if not isinstance(call, dict):
                continue
            cstar = call.get('star')
            other = cstar.get('key') if isinstance(cstar, dict) else None
            if isinstance(other, str) and other and other != key and not other.startswith(prefix):
                return True
    return False


def _indexing_hold(page):
    """An indexing or validating answer with no rows and no forward cursor.

    Not source exhaustion and not an end. The native envelope has no
    ``rowsAhead``, so ``_rows_exhausted`` would otherwise say the source ended.
    A page that already names a forward cursor is a continuation, not a hold.
    """
    if not isinstance(page, dict) or page.get('status') not in _INDEXING:
        return False
    if _page_rows(page):
        return False
    return not (page.get('hasMore') and page.get('nextCursor'))


def _hold_cursor(page, asked):
    """The step to ask again after an indexing hold. None means the position read.

    ``indexingContinuation``, else ``deltaCursor`` (the native reader hands back
    the same cursor), else the cursor this answer was asked with. Repeating it
    is not a stalled forward cursor. A position read is asked again from the
    source start, as ``locate_item`` does.
    """
    if not isinstance(page, dict):
        return asked
    return page.get('indexingContinuation') or page.get('deltaCursor') or asked


def _start_proven(rows, key, matches, began_at_source):
    """A different key before the first part, or the source start itself (the walk began at seq 0)."""
    first = min(matches)
    earlier = [seq for seq in rows if seq < first]
    if earlier:
        return not _carries(rows[max(earlier)], key)
    return began_at_source


# @beacon[
#   id=opc-pane@item_reader.locate_item,
#   slice_labels=opc-pane,opc-conversation,
#   kind=ast,
#   comment=Finds a stamped key in each candidate reader in order (live, then History): the first page through every continuation, including cold indexing, with no page or time cutoff. Returns each reached reader's address and completeness; a saved position is not a hint and a neighbour is never a hit.,
# ]
def locate_item(key, read_page, candidates):
    """``[{reader, address, seq, fileEpoch, complete, completeness}]`` for candidates in order.

    Stops at the first reader that holds the key. One destination (Show) is a one-element list.
    ``complete`` is the existing scan flag: an index limit is not proof the item is absent.
    """
    item_keys.parse(key)
    found = []
    for backend, address in candidates:
        page = _ask(read_page, backend, address, 0)
        seen = set()
        while True:
            matches = [row['seq'] for row in _page_rows(page) if _carries(row, key)]
            if matches:
                found.append({'reader': backend, 'address': list(address), 'seq': min(matches),
                              'fileEpoch': page.get('fileEpoch'), 'complete': True, 'completeness': 'full'})
                return found
            step = _continue(page)
            if step and step[0] == 'cursor' and step[1] not in seen:
                seen.add(step[1])
                page = _ask(read_page, backend, address, None, cursor=step[1], epoch=step[2])
                continue
            if step and step[0] == 'reask':
                page = _ask(read_page, backend, address, 0)
                continue
            complete = page.get('status') in (None, 'complete', 'incomplete-tail', 'empty') and not page.get('indexLimit')
            reason = 'index-limit' if page.get('indexLimit') else ('indexing' if page.get('status') in _INDEXING else None)
            found.append({'reader': backend, 'address': list(address), 'seq': None,
                          'fileEpoch': page.get('fileEpoch'), 'complete': bool(complete),
                          'completeness': _partial(reason) if reason else 'full'})
            break
    return found


def _walk(key, backend, address, read_page):
    """Every row of this reader from the source start until the key's span ends, or the source stops.

    Begins at seq 0 so parts earlier than a near-end hint are found by following the reader,
    not by a fixed look-back. Follows every continuation, including a byte-short page's cursor.
    A keyless row or this message's own tool row does not end the span. An empty indexing or
    validating answer is asked again — the same cursor, or the position read when there is
    none — with no count, until rows or a terminal status. That repeat is not a stalled cursor,
    and an unchanged sourceProgress is not a stop.
    """
    rows, pages = {}, {}
    seen = set()
    reason = None
    asked = None
    last = _ask(read_page, backend, address, 0)
    while True:
        _ingest(last, rows, pages)
        matches = [seq for seq, row in rows.items() if _carries(row, key)]
        if matches and _end_by_neighbour(rows, key, matches):
            break
        if last.get('indexLimit') and not (matches and _end_by_neighbour(rows, key, matches)):
            reason = 'index-limit'
            break
        if _indexing_hold(last):
            cursor = _hold_cursor(last, asked)
            epoch = last.get('fileEpoch') if isinstance(last, dict) else None
            try:
                if cursor:
                    last = _ask(read_page, backend, address, None, cursor=cursor, epoch=epoch)
                else:
                    last = _ask(read_page, backend, address, 0)
            except Exception as error:
                if _relocate(error) and not matches:
                    raise
                reason = 'page-failed: ' + str(error)
                break
            asked = cursor
            continue
        indexing = isinstance(last, dict) and last.get('status') in _INDEXING
        exhausted = _rows_exhausted(backend, last)
        step = None if exhausted and not indexing else _continue(last)
        if exhausted and not indexing:
            step = None
        if step is None:
            if matches and not _end_by_neighbour(rows, key, matches) and not exhausted:
                reason = reason or 'unproven-end'
            break
        if step[0] == 'cursor':
            if step[1] in seen:
                reason = reason or 'cursor-stalled'
                break
            seen.add(step[1])
            try:
                last = _ask(read_page, backend, address, None, cursor=step[1], epoch=step[2])
            except Exception as error:
                if _relocate(error) and not matches:
                    raise
                reason = 'page-failed: ' + str(error)
                break
            asked = step[1]
            continue
        # Still indexing, with no forward cursor, and the page was not an empty hold
        # (those already continued). Ask the position again, as locate_item does. No count.
        try:
            last = _ask(read_page, backend, address, 0)
        except Exception as error:
            if _relocate(error) and not matches:
                raise
            reason = 'page-failed: ' + str(error)
            break
        asked = None
    return rows, pages, reason, last


def _message(key, backend, address, rows, pages, reason, last):
    """The stamped text rows of one message. Full only when both ends are proved.

    The end is a later different item key, or exhaustion of a terminal page. An
    indexing or validating page is not that exhaustion. A missing end is partial.
    """
    matches = sorted(seq for seq, row in rows.items() if (row.get('star') or {}).get('key') == key)
    if not matches:
        return None
    parts = [rows[seq] for seq in matches]
    texts = [row['text'] for row in parts if isinstance(row.get('text'), str)]
    oversize = len(texts) != len(parts)
    start_ok = _start_proven(rows, key, matches, True)
    terminal = not (isinstance(last, dict) and last.get('status') in _INDEXING)
    end_ok = _end_by_neighbour(rows, key, matches) or (_rows_exhausted(backend, last) and not reason and terminal)
    if oversize:
        reason = reason or 'oversize'
    if not start_ok:
        reason = reason or 'unproven-start'
    if not end_ok:
        reason = reason or 'unproven-end'
    first = parts[0]
    completeness = 'full' if reason is None and start_ok and end_ok else _partial(reason or 'unproven-end')
    availability = 'oversize' if oversize else ('full' if completeness == 'full' else 'partial')
    return {'itemKey': key, 'kind': 'message', 'rows': parts, 'text': '\n\n'.join(texts),
            'completeness': completeness, 'availability': availability,
            'source': {'backend': backend, 'address': list(address), 'seq': first['seq'],
                       'fileEpoch': (pages.get(first['seq']) or {}).get('fileEpoch')},
            'role': first.get('kind'), 'time': first.get('time'), 'model': first.get('model'),
            'effort': first.get('effort'), 'textBytes': sum(row.get('textBytes') or 0 for row in parts),
            'parts': len(parts)}


def _finish_call(key, backend, address, row, page, read_snapshot, message):
    call = _call_of(row, key)
    availability, completeness, snapshot = 'preview', 'preview', None
    if read_snapshot is not None:
        try:
            snapshot = read_snapshot(backend, address, page, call)
        except Exception as error:
            if getattr(error, 'status', None) == 'body-limit' or getattr(error, 'code', None) == 413:
                availability, completeness = 'oversize', _partial('oversize')
                snapshot = None
            elif _relocate(error):
                raise
            else:
                raise
        else:
            if snapshot is None:
                availability, completeness = 'preview', 'preview'
            else:
                availability, completeness = 'full', 'full'
                if not isinstance(snapshot.get('output'), str) or snapshot.get('inputFinal') is False:
                    availability, completeness = 'partial', _partial('still-running')
    names = ('input', 'output', 'diff', 'inputBytes', 'outputBytes', 'status', 'inputAvailability',
             'outputAvailability', 'inputFinal', 'time', 'resultTime', 'provenance')
    snapshot_fields = {name: snapshot[name] for name in names if isinstance(snapshot, dict) and name in snapshot}
    call_facts = {name: call.get(name) for name in ('name', 'status', 'previewData', 'inputBytes', 'outputBytes', 'time', 'resultTime')}
    text = snapshot.get('input') if isinstance(snapshot, dict) and isinstance(snapshot.get('input'), str) else ''
    if not text and isinstance(row.get('text'), str):
        text = row['text']
    return {'itemKey': key, 'kind': 'call', 'rows': [row], 'text': text, 'call': call, 'page': page,
            'snapshot': snapshot, 'snapshotFields': snapshot_fields, 'callFacts': call_facts, 'message': message,
            'completeness': completeness, 'availability': availability,
            'source': {'backend': backend, 'address': list(address), 'seq': row['seq'],
                       'fileEpoch': page.get('fileEpoch') if isinstance(page, dict) else None}}


def _read_one(key, call_id, backend, address, read_page, read_snapshot):
    if call_id:
        located = locate_item(key, read_page, [(backend, address)])
        hit = located[0]
        if hit['seq'] is None:
            if hit['completeness'] != 'full':
                raise ItemReadError(409, hit['completeness']['reason'] if isinstance(hit['completeness'], dict) else 'indexing',
                                    'that conversation is still being read; the item was not found there yet')
            return None
        # The call's own row, not the message span. read_row is the exact-row read.
        got = read_row(item_keys.make_ref(backend, address, hit['seq']), read_page)
        row = got.get('row')
        if row is None or _call_of(row, key) is None:
            return None
        return _finish_call(key, backend, address, row, got.get('page') or {}, read_snapshot,
                            item_keys.parse(key)[1])
    try:
        rows, pages, reason, last = _walk(key, backend, address, read_page)
    except Exception as error:
        if _relocate(error):
            raise
        raise
    item = _message(key, backend, address, rows, pages, reason, last)
    if item is None and reason in ('indexing', 'index-limit'):
        raise ItemReadError(409, reason, 'that conversation is still being read; the item was not found there yet')
    return item


# @beacon[
#   id=opc-pane@item_reader.read_item,
#   slice_labels=opc-pane,opc-conversation,
#   kind=ast,
#   comment=Reads one exact item span through existing candidate readers. A single no-hint walk returns 404 only on complete absence; changed hints remain 409, and incomplete/index-limited/erroring reads remain failures. Existing span, call, continuation and relocation owners are reused, with no second absence scan or neighbour substitution.,
# ]
def read_item(key, read_page, *, hint=None, candidates=None, read_snapshot=None):
    """Read the stamped key once per candidate; no-hint proven absence is 404, changed hints stay 409.

    Existing span/call owners still supply completeness, availability and source. No failure is proof of absence.
    """
    session, message, call_id = item_keys.parse(key)
    order = []
    has_hint = isinstance(hint, str) and bool(hint)
    if has_hint:
        backend, address, _seq = item_keys.read_ref(hint)
        order.append((backend, address))
    for candidate in candidates or []:
        backend, address = candidate[0], candidate[1]
        if (backend, tuple(address)) not in {(b, tuple(a)) for b, a in order}:
            order.append((backend, address))
    if not order:
        raise ItemReadError(400, 'schema', 'an item read needs a ref or a reader')
    last_error = None
    for backend, address in order:
        try:
            if has_hint:
                item = _read_one(key, call_id, backend, address, read_page, read_snapshot)
            elif call_id:
                # Use the existing call locator once, then its exact row, as _read_one does.
                hit = locate_item(key, read_page, [(backend, address)])[0]
                if hit['seq'] is None:
                    if not hit['complete']:
                        reason = hit['completeness']
                        raise ItemReadError(409, reason.get('reason', 'incomplete') if isinstance(reason, dict) else 'incomplete',
                                            'that conversation has not proved the item absent')
                    item = None
                else:
                    try:
                        got = read_row(item_keys.make_ref(backend, address, hit['seq']), read_page)
                    except Exception as error:
                        if _relocate(error):
                            raise ItemReadError(409, 'changed', 'the located item changed before its row was read') from error
                        raise
                    row = got.get('row')
                    if row is None or _call_of(row, key) is None:
                        raise ItemReadError(409, 'changed', 'the located item changed before its row was read')
                    item = _finish_call(key, backend, address, row, got.get('page') or {}, read_snapshot, message)
            else:
                # Retain the existing walk's witness instead of collapsing it and rewalking after a 409.
                rows, pages, reason, last = _walk(key, backend, address, read_page)
                item = _message(key, backend, address, rows, pages, reason, last)
                if item is None:
                    complete = (reason is None and _rows_exhausted(backend, last)
                                and last.get('status') in (None, 'complete', 'incomplete-tail', 'empty')
                                and not last.get('indexLimit'))
                    if not complete:
                        raise ItemReadError(409, reason or 'incomplete',
                                            'that conversation has not proved the item absent')
        except ItemReadError as error:
            last_error = error
            # Indexing is not proof the item is absent, so it is not a reason to read a later copy instead.
            raise
        except Exception as error:
            if _relocate(error):
                # A typed 404 means this candidate copy does not exist, not an incomplete reached copy.
                # Stale/cancelled reads remain failures if no later candidate supplies the exact item.
                if has_hint or getattr(error, 'code', None) != 404:
                    last_error = error
                continue
            raise
        if item is not None:
            return item
    if isinstance(last_error, ItemReadError):
        raise last_error
    if not has_hint:
        if last_error is not None:
            raise last_error
        raise ItemReadError(404, 'missing', 'no item for that key')
    raise ItemReadError(409, 'changed',
                        'that item is no longer where it was; open the conversation and star it again')


# @beacon[
#   id=opc-pane@item_reader.read_row,
#   slice_labels=opc-pane,opc-conversation,
#   kind=ast,
#   comment=Reads one row by its ref and returns that row and its text. A different row at a nearby position is not a substitute. This is the exact Copy, hold and row Read Aloud read; it is not a whole-item span.,
# ]
def read_row(ref, read_page):
    """``{row, text, source}`` for the ref's own seq. ``row`` is None when that seq is not on the page."""
    backend, address, seq = item_keys.read_ref(ref)
    page = _ask(read_page, backend, address, seq)
    for row in _page_rows(page):
        if row.get('seq') == seq:
            text = row.get('text') if isinstance(row.get('text'), str) else ''
            return {'row': row, 'text': text, 'page': page,
                    'source': {'backend': backend, 'address': list(address), 'seq': seq}}
    return {'row': None, 'text': '', 'page': page, 'missing': True,
            'source': {'backend': backend, 'address': list(address), 'seq': seq}}


def span(key, backend, address, read_page, hint=None):
    """``(first, last)`` seq of the key in this one reader, or None. The hint is not a window.

    A reader failure propagates (the caller says why). Only a completed read that does not
    hold the key is a miss. Relocation across readers belongs to ``read_item``, not here.
    """
    _session, _message, call_id = item_keys.parse(key)
    try:
        item = _read_one(key, call_id, backend, address, read_page, None)
    except ItemReadError:
        return None
    if item is None:
        return None
    seqs = [row['seq'] for row in item.get('rows') or [] if type(row.get('seq')) is int]
    return (min(seqs), max(seqs)) if seqs else None
