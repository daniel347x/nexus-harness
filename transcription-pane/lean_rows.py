"""Lean events pages: a conversation's outline for the rounds pop-up (``/api/claude/events`` and
``/api/opencode/events`` with ``lean=1``).

The rounds list (``static/seen-latest.js``) maps a whole conversation, not only the rows on the page: the browser reads
the conversation's outline in a few small pages and runs the same round code over them. This module projects one
events page AFTER its reader built it; the readers and their row builders are untouched. Every row keeps its position
and the fields the round code reads, including ``textBytes`` (a cut or unavailable body stays distinguishable from no
prose) and ``turnEnd`` (an exact round boundary survives the projection), and the server's ``semanticKind`` and
``prose``, exactly as stamped; tool inputs, outputs and previews go, thinking keeps only that it is there, long
text is cut (its end kept beside it: the list previews a message's start and its end), and the row's and each kept
call's ``star`` is copied unchanged (never computed here). The page keeps its identity and paging fields, so the
browser checks it like any page; a host page's extras (activity, context readout, source progress, diagnostics, live
state) are left out.
"""

TEXT_CUT = 2000      # the round items' own bound: m.js marks and sessions.js row facts keep 2000 characters of text
TEXT_END = 600       # a cut text's end, as textEnd: the list's preview of a message's end (seen-latest.js CLIP)
THINKING_CUT = 120   # a thinking block's text only has to say that the block is there
ROW_FIELDS = ('seq', 'uuid', 'recordRef', 'kind', 'scope', 'status', 'time', 'partial', 'isMeta', 'receipt',
              'runId', 'star', 'turnEnd', 'textBytes', 'semanticKind', 'prose')
CALL_FIELDS = ('id', 'block', 'name', 'star')
THINKING_FIELDS = ('blockIndex', 'availability', 'streaming', 'textBytes')
PAGE_FIELDS = ('schemaVersion', 'backend', 'source', 'role', 'executionId', 'generation', 'sessionRef', 'scopeRef',
               'fileEpoch', 'status', 'change', 'hasMore', 'rowsAhead', 'nextCursor')


def _cut(text, limit):
    return text[:limit] if isinstance(text, str) else text


def lean_event(row):
    """One events row as the round code reads it: kind, position, times, receipt, run id, byte count and turn-end
    marker, cut text (with its end as ``textEnd`` when it was cut), the calls by name with their ``star``, the
    thinking blocks' presence, and the row's ``star`` as stamped."""
    out = {key: row[key] for key in ROW_FIELDS if key in row}
    if 'text' in row:
        out['text'] = _cut(row['text'], TEXT_CUT)
        if isinstance(row['text'], str) and len(row['text']) > TEXT_CUT:
            out['textEnd'] = row['text'][-TEXT_END:]
    if isinstance(row.get('calls'), list):
        out['calls'] = [{key: call[key] for key in CALL_FIELDS if key in call} for call in row['calls'] if isinstance(call, dict)]
    if isinstance(row.get('thinking'), list):
        out['thinking'] = [{**{key: block[key] for key in THINKING_FIELDS if key in block}, 'text': _cut(block.get('text'), THINKING_CUT)}
                           for block in row['thinking'] if isinstance(block, dict)]
    return out


# @beacon[
#   id=opc-pane@lean_page,
#   slice_labels=opc-pane,opc-rounds,
#   kind=ast,
#   comment=The lean outline of one events page (lean=1 on the Claude and OpenCode events routes), applied after the reader returns: identity and paging fields kept, every row projected to what the rounds code reads (lean_event: position, kind, times, receipt, run id, byte count and turnEnd, the stamped semanticKind and prose, text cut to 2000 with its last 600 characters as textEnd when cut, calls by name, thinking presence) with row and call star copied unchanged, host extras left out; marked lean: true.,
# ]
def lean_page(page):
    """An events page as its lean outline: the identity and paging fields, every row projected (``lean_event``)."""
    out = {key: page[key] for key in PAGE_FIELDS if key in page}
    out['events'] = [lean_event(row) for row in page.get('events') or [] if isinstance(row, dict)]
    out['lean'] = True
    return out
