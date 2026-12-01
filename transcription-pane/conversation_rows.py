"""The one owner of the conversation row's common semantic facts (MasterSpec §4.2 C2; unit U12).

Four server readers build conversation rows -- the Claude host facade (``claude_live.ClaudeFacade``),
the native Claude transcript reader (``claude_reader.ClaudeReader``), the 📦 History archive
(``history_archive``) and OpenCode (``opencode_conversation``). Each keeps its own native parsing;
this module owns what they share, so it is defined once:

* ``has_genuine_prose`` -- the genuine-prose predicate: user/assistant words (or a body too large
  to send), never a notice, metadata or tool-only row. ``item_keys.stamp_row`` admits rows through
  it, so the ☆ key rule, the rounds rule and the browser's later projection read one predicate.
* ``context_prose`` -- the one admission rule every Refine context path uses: genuine
  user/assistant prose through ``has_genuine_prose``, settled (never a still-streaming row) and
  stored (an unavailable body cannot be sent), as a ``(label, text)`` pair or None. A refused row
  is skipped and never ends a budget walk; it is never a new refusal.
* ``semantic_kind`` -- the native kind → semantic kind mapping (``user | assistant | toolCarrier |
  receipt | task | meta | system | shell | unknown``). An unknown native kind is never rejected; it
  reads ``unknown``.
* ``make_row_record`` -- the RowRecord's semantic facts for one completed reader row, merged beside
  the row's legacy wire fields while browser callers migrate: ``rowId`` (the row's own native
  identity, never a new id), ``aliases`` when the source records a second stable name for the same
  event (a stored native id; never a fabricated one), ``semanticKind``, and
  ``prose {availability, hasProse}``. The body itself stays the row's single legacy
  ``text``/``textBytes`` pair and the stamped ``star`` stays the item fact, so nothing doubles on
  the wire.
* ``limit_row`` -- the one oversized-row substitution: every available identity, scope, time,
  model, item, call and boundary fact (uuid, recordRef, kind, scope, time, star of the row and its
  calls, receipt, runId, turnEnd, partial) stays; only the unavailable bodies go (text, call
  previews and inputs, thinking text), each leaving its byte count behind.

No cap, refusal, retry or timeout lives here: the existing page and body bounds are unchanged.
"""

SEMANTIC_KINDS = ('user', 'assistant', 'toolCarrier', 'receipt', 'task', 'meta', 'system', 'shell',
                  'unknown')
PROSE_AVAILABILITIES = ('stored', 'unavailable')

# Native kinds that carry a role's words; only these can hold genuine prose.
_PROSE_ROLE_KINDS = ('user', 'assistant')
# Native kinds that are their own semantic kind, unchanged.
_SELF_NAMED_KINDS = ('task', 'system', 'shell')
# Native kinds that are recorded facts or notices, not prose: an OpenCode synthetic notice, a
# Claude transcript attachment/metadata/replay/diagnostic record.
_META_KINDS = ('synthetic', 'attachment', 'metadata', 'replay', 'diagnostic')
_KIND_MAP = {'result': 'receipt', **{kind: 'meta' for kind in _META_KINDS}}
# A call's body fields: what a limit substitution drops, leaving the call's identity and counts.
_CALL_BODY_FIELDS = ('previewData', 'preview', 'input', 'output')


# @beacon[
#   id=opc-conversation@semantic_kind,
#   slice_labels=opc-conversation,opc-pane,
#   kind=ast,
#   comment=The one native→semantic kind mapping (user|assistant|toolCarrier|receipt|task|meta|system|shell|unknown): metadata is never a prose role, a role row with no prose of its own but calls is a toolCarrier, a body too large to send keeps its role, and an unknown native kind reads unknown, never rejected.,
# ]
def semantic_kind(native_kind, *, is_meta=False, text=None, text_bytes=None, has_calls=False):
    """Map one native row kind onto the shared semantic kind.

    ``is_meta`` demotes a user/assistant record the source itself labelled metadata (U09's rule:
    metadata never reads as genuine prose). A role row whose prose is known-empty and which
    carries calls is a ``toolCarrier`` -- known-empty is ``text_bytes`` 0 (the byte count survives
    a limit substitution), or an empty ``text``; a role row whose body is merely unavailable
    (``text`` None with ``text_bytes`` > 0, or no count at all) keeps its role: unavailable
    genuine prose is still prose, never a carrier's absence.
    """
    kind = native_kind if isinstance(native_kind, str) and native_kind else 'unknown'
    if kind in _PROSE_ROLE_KINDS:
        if is_meta:
            return 'meta'
        empty = (type(text_bytes) is int and text_bytes <= 0 and
                 (text is None or not text.strip()))
        if not empty and text is not None and not isinstance(text_bytes, int):
            size = len(text.encode('utf-8', 'surrogatepass'))
            empty = size <= 0 and not text.strip()
        if empty and has_calls:
            return 'toolCarrier'
        return kind
    if kind in _SELF_NAMED_KINDS:
        return kind
    return _KIND_MAP.get(kind, 'unknown')


# @beacon[
#   id=opc-conversation@has_genuine_prose,
#   slice_labels=opc-conversation,opc-pane,
#   kind=ast,
#   comment=The one genuine-prose predicate (formerly item_keys.has_prose): user/assistant words a person reads, never meta, notices or tool rows; a text:null body with textBytes>0 is still prose (unavailable ≠ none). item_keys.stamp_row admits ☆ keys through it.,
# ]
def has_genuine_prose(event):
    """A row Dan reads as a message: user/assistant text (or text too large to send), never a
    notice or meta row. Unavailable genuine prose (``text`` null with ``textBytes`` > 0) is still
    prose: it is never confused with no prose."""
    if event.get('kind') not in _PROSE_ROLE_KINDS or event.get('isMeta') is True:
        return False
    text = event.get('text')
    if isinstance(text, str):
        return bool(text.strip())
    return text is None and type(event.get('textBytes')) is int and event['textBytes'] > 0


# @beacon[
#   id=opc-conversation@context_prose,
#   slice_labels=opc-conversation,opc-pane,
#   kind=ast,
#   comment=The one rule a Refine context admits prose by: genuine user/assistant words (has_genuine_prose), a settled row (partial falsy -- a row still streaming has no words to send), and a body actually stored (text a string -- an unavailable body is genuine prose that cannot be sent); (label, text) or None, with no other condition; every server context loop and the note/Reply context read through it.,
# ]
def context_prose(event):
    """(label, text) for a user or assistant row a Refine context carries, else None.

    The one admission rule every context path uses: ``has_genuine_prose`` (genuine user/assistant
    words, never meta, a notice or a tool-only row), settled (``partial`` falsy -- a row still
    streaming has no words a job may send, the rule ``item_keys.stamp_row`` already uses), and a
    body that is here (``text`` a string; an unavailable body is genuine prose that cannot be
    sent). A refused row is skipped, never ends a budget walk, and is never a new refusal.
    """
    if not has_genuine_prose(event) or event.get('partial'):
        return None
    text = event.get('text')
    if not isinstance(text, str):
        return None
    return ('[USER]' if event.get('kind') == 'user' else '[ASSISTANT]'), text


# @beacon[
#   id=opc-conversation@make_row_record,
#   slice_labels=opc-conversation,opc-pane,
#   kind=ast,
#   comment=The RowRecord's semantic facts for one completed reader row -- rowId (the row's own uuid), a stored native id as aliases, semanticKind, prose {availability, hasProse} -- merged beside the legacy wire fields; the body keeps its single text/textBytes pair and the stamped star stays the item fact, so nothing doubles on the wire.,
# ]
def make_row_record(row, *, alias=None):
    """The RowRecord's semantic facts for one completed reader row, as they merge onto the wire
    beside its legacy fields.

    ``alias`` is a second stable native name the source recorded for the same event (History's
    stored turn id); it is forwarded, never invented. The record adds facts only: the body keeps
    its single legacy carrier (``text``/``textBytes``) and the stamped ``star`` remains the item
    fact, so a page never carries a second copy of a large body or key.
    """
    record = {
        'rowId': row.get('uuid'),
        'semanticKind': semantic_kind(row.get('kind'), is_meta=row.get('isMeta') is True,
                                      text=row.get('text'), text_bytes=row.get('textBytes'),
                                      has_calls=bool(row.get('calls'))),
        'prose': {
            'availability': 'stored' if isinstance(row.get('text'), str) else 'unavailable',
            'hasProse': has_genuine_prose(row),
        },
    }
    aliases = [alias] if alias and alias != record['rowId'] else None
    if aliases is None and isinstance(row.get('aliases'), list) and row['aliases']:
        aliases = list(row['aliases'])
    if aliases is not None:
        record['aliases'] = aliases
    return record


# @beacon[
#   id=opc-conversation@limit_row,
#   slice_labels=opc-conversation,opc-pane,
#   kind=ast,
#   comment=The one oversized-row substitution (status response-limit, bodyBytes/limitBytes naming the bound that was hit): every available identity and boundary fact stays (uuid, refs, kind, scope, time, model/effort, isMeta, partial, the row's and each call's star, receipt, runId, turnEnd); only the bodies go -- text (its byte count stays), each call's previews/inputs, each thinking block's text -- and the semantic facts are recomputed on what remains.,
# ]
def limit_row(row, *, body_bytes, limit_bytes):
    """Substitute one row whose serialized size exceeds the page's existing bound.

    Keeps every available identity and fact; removes only the unavailable bodies. ``body_bytes``
    is the measured size of the original row, ``limit_bytes`` the existing bound it exceeded (no
    new cap: both come from the caller's unchanged limits).
    """
    result = dict(row)
    result['status'] = 'response-limit'
    result['text'] = None
    result['bodyBytes'] = body_bytes
    result['limitBytes'] = limit_bytes
    calls = []
    for call in row.get('calls') or []:
        if isinstance(call, dict):
            calls.append({key: value for key, value in call.items() if key not in _CALL_BODY_FIELDS})
        else:
            calls.append(call)
    result['calls'] = calls
    thinking = []
    for block in row.get('thinking') or []:
        if isinstance(block, dict):
            kept = dict(block)
            if isinstance(kept.get('text'), str):
                kept['text'] = ''
                if kept.get('availability') == 'stored':
                    kept['availability'] = 'body-limit'
            thinking.append(kept)
        else:
            thinking.append(block)
    result['thinking'] = thinking
    result['thinkingStatus'] = 'response-limit'
    result['thinkingBlocks'] = len(row.get('thinking') or [])
    result.update(make_row_record(result))
    return result
