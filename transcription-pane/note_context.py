"""A note's Refine context, for the Edit Note window (GET /api/item-stars/note-context): a starred item's, or a session's.

The noted item comes from the star's own saved copy (``ItemStars.body``); its neighbours from the item's OWN
conversation, never the current Manager's, read through the same events readers star capture and Show in conversation
use (``Handler._item_read_page``): the live copy first, else its 📦 History copy, the key located by scanning that reader
(``item_stars.locate_item``) unless the saved position still holds it. So it works alike for live OpenCode, live Claude
(Managers, Conductors, workers, native subagents) and History. A session's note (``session``) reads that session's
whole conversation through the same readers, as the main Refine sends its own: no item, nothing after it.

Sizes are cut here, server-side, so a phone never downloads a huge tool output to throw most of it away:

- the conversation before the item: Refine's own history choice (``whole``, or ``budgeted`` with 80% of the one Refine
  context budget, newest turns first back from the item, the oldest partial turn keeping its tail), in Refine's own
  ``[USER]`` / ``[ASSISTANT]`` serialization (``HistoryBlocks``), user and assistant prose only, no tools;
- what followed: 20% of the budget, at most 10 KiB, oldest first, the last partial turn keeping its head;
- a noted message whole up to 32 KiB, else 20 KiB head + 8 KiB tail; a tool call's input whole up to 8 KiB (6 + 2) and
  its output up to 16 KiB (10 + 6); each cut with one marked line, ``[… 41 KB omitted from the middle …]``, never
  splitting a character. A star that kept only a preview (or a part) sends what it kept and says so.

A reply (``whole``) asks for the very turn it answers, so a message comes whole, however long, beside the same history
and what followed; it never counts against the budget, which only shapes the conversation around it.
"""
from __future__ import annotations

from claude_reader import HISTORY_SEPARATOR, HistoryBlocks, ReaderError, utf8_tail
import item_stars

MESSAGE = (32 * 1024, 20 * 1024, 8 * 1024)   # whole up to, else head + tail (UTF-8 bytes)
INPUT = (8 * 1024, 6 * 1024, 2 * 1024)
OUTPUT = (16 * 1024, 10 * 1024, 6 * 1024)
BEFORE_SHARE, AFTER_SHARE, AFTER_LIMIT = 0.8, 0.2, 10 * 1024
WINDOW = 200          # rows read per step back from the item for a budgeted history
AFTER_ROWS = 400      # rows scanned forward at most for what followed (tool rows carry no prose)
MAX_PAGES = 2000      # a guard against a reader that never ends; a whole history follows every page
SUMMARY_LIMIT = 300
LABELS = {'user': '[USER]', 'assistant': '[ASSISTANT]'}
KEPT = {'preview': 'only its one-line preview was kept (archived), so its input and output are not here',
        'oversize': 'it was too large to save whole: what the reader allowed is here',
        'partial': 'it was starred while it ran: its output (or input) was not final yet'}


def utf8_head(text, size):
    return text.encode('utf-8')[:size].decode('utf-8', errors='ignore') if size > 0 else ''


def size_label(size):
    return f'{size} bytes' if size < 1024 else f'{round(size / 1024)} KB'


def elide_middle(text, limits):
    """``text`` whole up to limits[0] UTF-8 bytes, else its first limits[1] and last limits[2] bytes (whole characters)
    with one marked line between. Returns (text, cut)."""
    whole, head, tail = limits
    data = text.encode('utf-8')
    if len(data) <= whole:
        return text, False
    start, end = utf8_head(text, head), utf8_tail(text, tail)
    omitted = len(data) - len(start.encode('utf-8')) - len(end.encode('utf-8'))
    return f'{start}\n[… {size_label(omitted)} omitted from the middle …]\n{end}', True


def call_summary(preview):
    """A tool call's short summary from its previewData descriptor: its top-level scalar arguments, one line."""
    if not isinstance(preview, dict) or preview.get('kind') != 'object':
        return ''
    parts = []
    for entry in preview.get('entries') or []:
        if not (isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str) and isinstance(entry[1], dict)):
            continue
        value = entry[1]
        if value.get('kind') == 'string' and isinstance(value.get('head'), str):
            text = value['head'].strip().splitlines()[0] if value['head'].strip() else ''
            if value.get('characters', 0) > len(value['head']) or len(value['head'].strip().splitlines()) > 1:
                text += ' …'
        elif value.get('kind') == 'number':
            text = str(value.get('lexeme', ''))
        elif value.get('kind') in ('true', 'false', 'null'):
            text = value['kind']
        else:
            continue
        parts.append(f'{entry[0]}: {text}')
    line = ' · '.join(parts)
    return line if len(line) <= SUMMARY_LIMIT else line[:SUMMARY_LIMIT - 1] + '…'


# @beacon[
#   id=opc-pane@note_item_text,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The noted item as a note's Refine reads it, from the star's saved copy: a message's author and text (whole up to 32 KiB, else 20 KiB head + 8 KiB tail with one marked middle line; whole: always whole, the reply view's subject), or a tool call's name, status and short summary (its previewData's scalar arguments), then its input (8 KiB: 6 + 2) and output (16 KiB: 10 + 6) cut the same way; a star that kept only a preview, a part or an oversize copy says so.,
# ]
def item_text(entry, body, whole=False):
    """(text, cut): the noted item, cut head and tail where it is long; ``whole`` keeps a message whole."""
    body = body if isinstance(body, dict) else {}
    availability = entry.get('availability') or 'full'
    if body.get('kind') != 'call':
        role = body.get('role') or entry.get('role')
        who = 'the user' if role == 'user' else 'the assistant' + (
            ' (' + entry['label']['role'] + ')' if isinstance((entry.get('label') or {}).get('role'), str) else '')
        text = body.get('text') if isinstance(body.get('text'), str) else ''
        text, cut = (text, False) if whole else elide_middle(text, MESSAGE)
        head = 'A message from ' + who + (' · ' + KEPT['oversize'] if availability == 'oversize' else '') + ':'
        return head + '\n' + text, cut
    name = body.get('name') or entry.get('tool') or 'tool'
    status = body.get('status') or entry.get('status')
    lines = ['A tool call: ' + str(name) + (' · ' + str(status) if status else '')]
    summary = call_summary(body.get('previewData'))
    if summary:
        lines.append('Summary: ' + summary)
    if availability in KEPT:
        lines.append('(' + KEPT[availability] + ')')
    cut = False
    for field, label, limits in (('input', 'Input', INPUT), ('output', 'Output', OUTPUT)):
        if isinstance(body.get(field), str):
            text, part_cut = elide_middle(body[field], limits)
            cut = cut or part_cut
            lines += ['', label + ':', text]
    return '\n'.join(lines), cut


def _carries(row, key):
    return ((row.get('star') or {}).get('key') == key
            or any((call.get('star') or {}).get('key') == key for call in row.get('calls') or [] if isinstance(call, dict)))


def _prose(row):
    """(label, text) for a user or assistant row with prose; None for tools, thinking-only rows and notices."""
    label, text = LABELS.get(row.get('kind')), row.get('text')
    if label is None or row.get('isMeta') or not isinstance(text, str) or not text.strip():
        return None
    return label, text


def _rows(read_page, backend, address, start, stop=None, limit=None):
    """Rows with start <= seq (< stop), in order, following the reader's cursors; at most ``limit`` rows.

    A native transcript still indexing (cold, or re-verifying a grown prefix: the reader indexes in bounded steps, one
    per request) answers no rows yet; that page is asked again (or its indexingContinuation), as locate_item does,
    within the same page guard."""
    def ask(cursor, epoch):
        return read_page(backend, address, None, cursor=cursor, file_epoch=epoch) if cursor else read_page(backend, address, start)
    rows, seen, cursors, asked = [], set(), set(), None
    page = ask(None, None)
    for _ in range(MAX_PAGES):
        events = [row for row in page.get('events') or [] if isinstance(row, dict) and type(row.get('seq')) is int]
        for row in events:
            if row['seq'] >= start and (stop is None or row['seq'] < stop) and row['seq'] not in seen:
                seen.add(row['seq'])
                rows.append(row)
        if not events and not page.get('hasMore') and page.get('status') in ('indexing', 'validating'):
            asked = page.get('indexingContinuation') or asked
            page = ask(asked, page.get('fileEpoch') if asked else None)
            continue
        cursor = page.get('nextCursor') if page.get('hasMore') else None
        if (not events or cursor is None or cursor in cursors or (stop is not None and max(r['seq'] for r in events) >= stop - 1)
                or (limit is not None and len(rows) >= limit)):
            break
        cursors.add(cursor)
        asked = cursor
        page = ask(cursor, page.get('fileEpoch'))
    rows.sort(key=lambda row: row['seq'])
    return rows[:limit] if limit is not None else rows


def find(key, backend, address, read_page, hint=None):
    """(first, last) seq of the rows carrying ``key`` in this reader, or None. The saved position is only a hint, used
    when that reader still holds the key there; otherwise the whole conversation is scanned (locate_item)."""
    def span(start):
        seqs = [row['seq'] for row in _rows(read_page, backend, address, start, limit=item_stars.LOOK_BACK * 3)
                if _carries(row, key)]
        return (min(seqs), max(seqs)) if seqs else None
    if type(hint) is int and hint >= 0:
        found = span(max(0, hint - item_stars.LOOK_BACK))
        if found:
            return found
    seq = item_stars.locate_item(key, backend, address, read_page)['seq']
    return (seq, (span(seq) or (seq, seq))[1]) if seq is not None else None


def _admit(history, rows):
    """Admit rows' prose newest first; True once the budget is spent."""
    for row in reversed(rows):
        prose = _prose(row)
        if prose is None:
            continue
        status = history.add(row.get('uuid') or row.get('recordRef') or 'seq:' + str(row['seq']), *prose)
        if status != 'dropped':
            history.users += prose[0] == '[USER]'
        if status != 'fits':
            return True
    return False


def before(read_page, backend, address, first, mode, budget):
    """The conversation before the item, newest first back from it (``first`` None: the whole conversation, to its
    end, for a session's note): (text, boundaries, users)."""
    history, stop = HistoryBlocks(mode, budget), first
    if first is None:
        _admit(history, _rows(read_page, backend, address, 0))
    while stop is not None and stop > 0:
        start = 0 if mode == 'whole' else max(0, stop - WINDOW)
        if _admit(history, _rows(read_page, backend, address, start, stop)):
            break
        stop = start
    text, boundaries = history.finish()
    return text, boundaries, history.users


def after(read_page, backend, address, last, budget):
    """A little of what followed the item, oldest first, within ``budget`` bytes: (text, turns)."""
    blocks, used = [], 0
    for row in _rows(read_page, backend, address, last + 1, limit=AFTER_ROWS):
        prose = _prose(row)
        if prose is None:
            continue
        label, text = prose
        block, separator = label + '\n' + text, len(HISTORY_SEPARATOR.encode('utf-8')) if blocks else 0
        room = budget - used - separator
        if len(block.encode('utf-8')) > room:
            keep = room - len((label + '\n…').encode('utf-8'))
            if keep > 0:
                blocks.append(label + '\n' + utf8_head(text, keep) + '…')
            break
        blocks.append(block)
        used += separator + len(block.encode('utf-8'))
    return HISTORY_SEPARATOR.join(blocks), len(blocks)


# @beacon[
#   id=opc-pane@note_context,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Builds a starred item's note context: the item from its saved copy (item_text, cut head and tail, or whole for a reply), then its own conversation from the first reader candidate (live, then 📦 History) that holds its key (find: the saved position as a checked hint, else a whole scan): the history before it by Refine's choice (whole, or budgeted at 80% of the budget, newest first, Refine's [USER]/[ASSISTANT] serialization with UTF-16 boundaries) and what followed (20% of the budget, at most 10 KiB, oldest first). A reader that fails or lacks the key leaves the item alone, with unavailable saying why.,
# ]
def build(key, entry, body, candidates, read_page, mode, budget, whole=False):
    """The note-context reply's fields for one starred item; ``candidates`` are (backend, address) readers to try."""
    item, cut = item_text(entry, body, whole)
    reply = {'kind': 'call' if (body or {}).get('kind') == 'call' else 'message', 'item': item,
             'itemBytes': len(item.encode('utf-8')), 'itemCut': cut, 'availability': entry.get('availability') or 'full',
             'history': '', 'historyBoundaries': [], 'historyTurns': 0, 'historyBytes': 0, 'users': 0, 'historyMode': mode,
             'after': '', 'afterTurns': 0, 'afterBytes': 0, 'conversation': None, 'unavailable': None}
    reasons = []
    for backend, address in candidates:
        try:
            span = find(key, backend, address, read_page, entry.get('seq') if entry.get('backend') == backend else None)
            if span is None:
                reasons.append(backend + ': the item is not in it')
                continue
            text, boundaries, users = before(read_page, backend, address, span[0], mode, int(budget * BEFORE_SHARE))
            following, turns = after(read_page, backend, address, span[1], min(int(budget * AFTER_SHARE), AFTER_LIMIT))
        except ReaderError as error:
            reasons.append(backend + ': ' + str(error))
            continue
        reply.update(history=text, historyBoundaries=boundaries, historyTurns=len(boundaries),
                     historyBytes=len(text.encode('utf-8')), users=users, after=following, afterTurns=turns,
                     afterBytes=len(following.encode('utf-8')), conversation={'backend': backend, 'seq': span[0]})
        return reply
    reply['unavailable'] = '; '.join(reasons) or 'no copy of its conversation'
    return reply


# @beacon[
#   id=opc-pane@note_session_context,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=A session note's context: the session's WHOLE conversation, as the main Refine sends its own (user and assistant prose only, no tools or thinking, Refine's [USER]/[ASSISTANT] serialization with UTF-16 boundaries; whole, or budgeted newest first with the whole one budget), from the first reader candidate that reads (live, then 📦 History). No item and nothing after it; a reader that fails leaves the note alone, with unavailable saying why.,
# ]
def session(candidates, read_page, mode, budget):
    """The note-context reply's fields for a session's note; ``candidates`` are (backend, address) readers to try."""
    reply = {'kind': 'session', 'item': '', 'itemBytes': 0, 'itemCut': False, 'availability': None,
             'history': '', 'historyBoundaries': [], 'historyTurns': 0, 'historyBytes': 0, 'users': 0, 'historyMode': mode,
             'after': '', 'afterTurns': 0, 'afterBytes': 0, 'conversation': None, 'unavailable': None}
    reasons = []
    for backend, address in candidates:
        try:
            text, boundaries, users = before(read_page, backend, address, None, mode, budget)
        except ReaderError as error:
            reasons.append(backend + ': ' + str(error))
            continue
        reply.update(history=text, historyBoundaries=boundaries, historyTurns=len(boundaries),
                     historyBytes=len(text.encode('utf-8')), users=users, conversation={'backend': backend, 'seq': None})
        return reply
    reply['unavailable'] = '; '.join(reasons) or 'no copy of its conversation'
    return reply
