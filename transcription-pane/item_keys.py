"""The one ☆ item-key grammar: every conversation reader stamps `star: {key, ref}` through this module.

    item:<session key>@<message>            one user or assistant message
    item:<session key>@<message>/<call>     one tool call inside it

<session key> is the canonical key SessionPins and the archive use: `claude:cc-<uuid>[/agent-<id>]`,
`antigravity:agy-<uuid>`, or `opencode:ses_…`. <message> is a Claude assistant message's provider message id (one API message, however many
transcript records or host blocks it spans), a Claude user message's record uuid, an Antigravity stored row uuid, or an OpenCode `msg_…`; <call> is
`toolu_…` or `prt_…`. Reader handles, `seq`, generations, times and titles are never part of a key: the pages compare
and send the stamped keys and never build one.

`ref` is opaque to the pages: where to read the item again (the reader's own address of its conversation and the
row's position), minted once per page by `stamp_refs`. A stale ref only makes a capture fail; the key decides.
"""
from __future__ import annotations

import base64
import binascii
import json
import re

import conversation_rows

_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
SESSION = re.compile(
    r'(?:claude:cc-' + _UUID + r'(?:/agent-[A-Za-z0-9_-]{1,256})?'
    + r'|antigravity:agy-' + _UUID
    + r'|opencode:ses_[A-Za-z0-9]{8,64})\Z'
)
_PART = r'[A-Za-z0-9_-]{1,256}'
KEY = re.compile(r'item:([^@]{1,400})@(' + _PART + r')(?:/(' + _PART + r'))?\Z')
PART = re.compile(_PART + r'\Z')
BACKENDS = ('claude', 'antigravity', 'opencode', 'history')
SAFE_INTEGER = 2**53 - 1


def claude_session(uuid, agent=None):
    """`claude:cc-<uuid>[/agent-<id>]` from the exact engine session UUID (Room's `engine_session_id`), or None.

    The caller passes the provider's own bare UUID: this module never strips or guesses a id prefix, so a
    `cc-…` session id is refused rather than silently reinterpreted.
    """
    if not isinstance(uuid, str):
        return None
    value = 'claude:cc-' + uuid + ('/agent-' + agent if agent else '')
    return value if SESSION.fullmatch(value) else None


def antigravity_session(uuid):
    """`antigravity:agy-<uuid>` from the exact Antigravity session UUID, or None.

    The caller passes Antigravity's own bare UUID; an `agy-…` id is refused, never stripped.
    """
    if not isinstance(uuid, str):
        return None
    value = 'antigravity:agy-' + uuid
    return value if SESSION.fullmatch(value) else None


def opencode_session(sid):
    value = 'opencode:' + sid if isinstance(sid, str) else ''
    return value if SESSION.fullmatch(value) else None


def message_key(session, message):
    if not (isinstance(session, str) and SESSION.fullmatch(session) and isinstance(message, str) and PART.fullmatch(message)):
        return None
    return 'item:' + session + '@' + message


def call_key(session, message, call):
    base = message_key(session, message)
    return base + '/' + call if base and isinstance(call, str) and PART.fullmatch(call) else None


def parse(key):
    """(session key, message, call or None); ValueError for anything that is not a key of this grammar."""
    found = KEY.fullmatch(key) if isinstance(key, str) else None
    if not found or not SESSION.fullmatch(found[1]):
        raise ValueError('an item:<session key>@<message>[/<call>] key is required')
    return found[1], found[2], found[3]


def valid(key):
    try:
        parse(key)
        return True
    except ValueError:
        return False


def has_prose(event):
    """Thin delegate: the genuine-prose rule has one owner, ``conversation_rows.has_genuine_prose``
    (U12); this name stays for every existing caller of the ☆ stamper."""
    return conversation_rows.has_genuine_prose(event)


# @beacon[
#   id=opc-pane@item_keys.stamp_row,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The one item-key builder every reader calls on its own rows: a settled prose row (admitted by conversation_rows.has_genuine_prose, the shared predicate: user/assistant text or an unavailable body with bytes, never partial, meta, thinking-only or a notice) gets star {key} for its message; each call whose input is final gets star {key} for message + native call id. No star = not starrable; stamp_refs adds the page's ref.,
# ]
def stamp_row(event, session, message, call_ids=None, call_message=None):
    """Stamp `star: {key}` on one reader row and its calls, in place (no star = not starrable).

    `message` is the row's message identity, `call_message` its calls' (default: the same); `call_ids` lists each
    call's native id when the row's own `id` field is not it (History). A row still streaming has no star (the phone's
    `speakable` rule); a call is starrable once its input is final, running or not.
    """
    if session and message and not event.get('partial') and has_prose(event):
        key = message_key(session, message)
        if key:
            event['star'] = {'key': key}
    calls = event.get('calls') or []
    owner = call_message if call_message is not None else message
    for i, call in enumerate(calls):
        native = call_ids[i] if call_ids is not None and i < len(call_ids) else call.get('id')
        if session and owner and call.get('status') != 'not-final-fragment':
            key = call_key(session, owner, native)
            if key:
                call['star'] = {'key': key}
    return event


def _b64u(data):
    return base64.urlsafe_b64encode(data).decode('ascii').rstrip('=')


def make_ref(backend, address, seq):
    return 'r1.' + _b64u(json.dumps([backend, list(address), seq], separators=(',', ':')).encode('utf-8'))


def read_ref(ref):
    """(backend, address list, seq); ValueError for anything this module did not mint."""
    try:
        if not isinstance(ref, str) or not ref.startswith('r1.') or len(ref) > 12000:
            raise ValueError()
        token = ref[3:]
        value = json.loads(base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)))
        backend, address, seq = value
        if (backend not in BACKENDS or not isinstance(address, list) or not 1 <= len(address) <= 2
                or any(not isinstance(a, str) or not a or len(a) > 4096 for a in address)
                or type(seq) is not int or not 0 <= seq <= SAFE_INTEGER):
            raise ValueError()
        return backend, address, seq
    except (ValueError, TypeError, binascii.Error, UnicodeError):
        raise ValueError('not an item ref minted by this pane') from None


def stamp_refs(page, backend, address):
    """Give every stamped star on one events page (its rows and resident updates) the page's ref, in place."""
    for row in list(page.get('events') or []) + list(page.get('eventUpdates') or []):
        seq = row.get('seq')
        if type(seq) is not int:
            continue
        ref = None
        for holder in [row, *(row.get('calls') or [])]:
            star = holder.get('star')
            if isinstance(star, dict) and star.get('key'):
                ref = ref or make_ref(backend, address, seq)
                star['ref'] = ref
    return page
