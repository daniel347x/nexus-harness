"""Local host IPC: wait only before connect; never replay a possibly written request."""
import asyncio
import errno
import json
import math
import os
import socket
import struct
import sys
import time
from pathlib import Path

from .errors import (EXECUTION_NOT_FOUND, INVALID_LIST_CURSOR, OPERATION_FAILED, QUESTIONS_NOT_READY,
                     QUESTION_REFUSED, READER_UNAVAILABLE, UNKNOWN_METHOD, decode_error, error_code, error_object,
                     is_reader_unavailable_reply)
from .host import SOCKET_PATH
from .wire import IPC_LIMIT, read_packet, write_packet


class HostError(RuntimeError):
    """A host refusal/failure decoded by :func:`unpack`; carries canonical ``error`` ({code, message, extra})."""
    def __init__(self, message='', *, code=None, extra=None, error=None):
        super().__init__(message)
        if isinstance(error, dict):
            self.error = error_object(error.get('code') or code or OPERATION_FAILED,
                                      error.get('message') if isinstance(error.get('message'), str) else str(message),
                                      error.get('extra') if extra is None else extra)
        else:
            self.error = error_object(code or OPERATION_FAILED, str(message), extra)
        self.code = self.error['code']
        self.extra = self.error['extra']


class HostNotSent(OSError):
    """Connect failed: no request byte was written. Only this outcome may wait/reconnect."""
    def __init__(self, cause):
        super().__init__(getattr(cause, 'errno', None), str(cause))
        self.cause = cause


class HostReplyLost(HostError):
    """A request may have been written. Query its original receipt/UUID; never resend."""


class ReaderUnavailable(HostReplyLost):
    """The host's read process could not take this read now (stopped, starting, frozen or busy): the host answered
    ``reader_unavailable`` (exact legacy 3-key ``{"ok": false, "error": "ReaderUnavailable"}`` or canonical error
    object) and read nothing (contract rev 1 §6, Contract C §1 [ap:S1WYLR]). A required call (``connect_wait=True``)
    waits and asks again under the connect-wait rules; an observer makes one attempt and reports it as a host gap.
    A HostReplyLost, so a caller not yet taught this name already reports UNKNOWN, never an error."""
    def __init__(self, message='', *, error=None):
        if isinstance(error, dict):
            err = error_object(READER_UNAVAILABLE,
                               error.get('message') if isinstance(error.get('message'), str) else str(message),
                               error.get('extra'))
        else:
            err = error_object(READER_UNAVAILABLE, str(message))
        super().__init__(message, error=err)


def host_wait_notice(path, waited):
    print(f"⏳ Claude host unavailable at {path}; waiting ({waited:.0f}s, nothing sent). "
          "Ctrl-C stops waiting. Start: `bash scripts/claude_host.sh start`; "
          "recorded restart: `bash scripts/claude_restart.sh --recover OPERATION_ID`.", file=sys.stderr)


def reader_wait_notice(path, waited):
    print(f"⏳ Claude host at {path}: its read process is not taking reads; asking again ({waited:.0f}s, nothing "
          "read). Ctrl-C stops waiting. Status: `bash scripts/claude_host.sh reader status`.", file=sys.stderr)


# @beacon[
#   id=opc@connect_host_socket,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=One connect-only wait shared by CLI and pane: ENOENT/ECONNREFUSED may wait without an elapsed cutoff; observers try once. Returns a connected socket and gap evidence or HostNotSent; never writes bytes or starts a host.,
# ]
def caller_label():
    """The caller label this process's packets carry (P1 [ap:NQ6Z23] §5.1): ``OC_HOST_CALLER``, else the entry
    script's stem (``oc_seat``, ``hook``, ``context_mcp``, …); None when neither names one. It only names the caller in
    the host's counters: the host checks it, and it refuses nothing."""
    return os.environ.get('OC_HOST_CALLER') or (Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else None) or None


def host_packet(method, params):
    """One request as it goes on the wire: method, params and, when this process has one, its caller label."""
    caller = caller_label()
    return {'method': method, 'params': params, **({'caller': caller} if caller else {})}


def connect_host_socket(socket_path, *, wait=False, deadline=None, timeout=None, on_wait=None,
                        clock=time.monotonic, sleep=time.sleep, poll=0.25):
    """Return (socket, gap_seen). ``deadline`` is only an existing caller's observation budget.

    Every failed socket is closed. Ctrl-C propagates. A caller owns the returned socket and
    must distinguish ALL failures after its first write attempt from this not-sent outcome.
    """
    start, next_notice, gap = clock(), 5.0, False
    while True:
        remaining = None if deadline is None else deadline - clock()
        if remaining is not None and remaining <= 0:
            raise HostNotSent(TimeoutError('host connect observer budget elapsed'))
        connection = socket.socket(socket.AF_UNIX)
        try:
            connect_timeout = (timeout if remaining is None else remaining if timeout is None
                               else min(timeout, remaining))
            if connect_timeout is not None:
                connection.settimeout(connect_timeout)
            connection.connect(str(socket_path))
            return connection, gap
        except OSError as error:
            connection.close()
            if not wait or error.errno not in (errno.ENOENT, errno.ECONNREFUSED):
                raise HostNotSent(error) from error
            gap = True
            now = clock()
            if deadline is not None and now >= deadline:
                raise HostNotSent(error) from error
            waited = now - start
            if waited >= next_notice:
                (on_wait or host_wait_notice)(socket_path, waited)
                next_notice = 5.0 + (int((waited - 5.0) // 30) + 1) * 30
            sleep(poll if deadline is None else min(poll, max(0.0, deadline - now)))
        except BaseException:
            connection.close()
            raise


def reader_unavailable(response):
    """True only for a well-formed ReaderUnavailable refusal (exact legacy 3-key, canonical dict error, or
    additive code); a malformed reply is never taken for "nothing happened"."""
    return is_reader_unavailable_reply(response)


def unpack(response):
    if not isinstance(response, dict) or type(response.get('ok')) is not bool:
        raise HostReplyLost('IPC response lost: invalid host envelope; query exact receipt, never resend')
    if response['ok']:
        if 'result' not in response:
            raise HostReplyLost('IPC response lost: invalid host envelope; query exact receipt, never resend')
        return response['result']
    decoded = decode_error(response)
    if decoded is None:
        raise HostReplyLost('IPC response lost: invalid host envelope; query exact receipt, never resend')
    err_obj, legacy_type = decoded
    if err_obj['code'] == READER_UNAVAILABLE:
        msg = err_obj['message'] or 'the read process is not running'
        raise ReaderUnavailable(f"ReaderUnavailable: {msg}", error=err_obj)
    display = (f"{legacy_type}: {response.get('message')}" if legacy_type is not None
               else f"{err_obj['code']}: {err_obj['message']}")
    raise HostError(display, error=err_obj)


def _list_requests(params):
    """Preserve the caller's exact selection; a successor's stale cursor restarts once."""
    cursor, seen, records, restarted = None, set(), [], False
    while True:
        try:
            reply = yield {**params, 'paged': True, 'cursor': cursor}
        except Exception as error:
            if cursor is None or restarted or error_code(error) != INVALID_LIST_CURSOR:
                raise
            # The cursor came from this walk and its selection has not changed. It is
            # read-only, so discard that incarnation's prefix and enumerate afresh once.
            cursor, seen, records, restarted = None, set(), [], True
            continue
        if isinstance(reply, list):
            if cursor is not None:
                raise HostError('list reply changed format during enumeration')
            return reply  # An old host ignores paging params and answers the complete original array.
        if (not isinstance(reply, dict) or not isinstance(reply.get('records'), list)
                or type(reply.get('has_more')) is not bool or 'cursor' not in reply
                or not all(isinstance(row, dict) for row in reply['records'])):
            raise HostError('unexpected list page shape')
        records.extend(reply['records'])
        if not reply['has_more']:
            return records
        cursor = reply['cursor']
        if not reply['records'] or not isinstance(cursor, str) or not cursor or cursor in seen:
            raise HostError('list cursor made no progress')
        seen.add(cursor)


# @beacon[
#   id=opc@list_all,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=Every page of the caller's exact selection: only explicit all=True widens to all time. Paged reads or old-host array fallback; a successor's stale cursor discards the old prefix and restarts the same selection once. No extra healthy-host calls; async alist_all shares the state machine.,
# ]
def list_all(call, **params):
    """Read every selected page through any call adapter; pass all=True for an unwindowed inventory."""
    requests = _list_requests(params)
    request = next(requests)
    while True:
        try:
            reply = call('list', **request)
        except Exception as error:
            request = requests.throw(error)
            continue
        try:
            request = requests.send(reply)
        except StopIteration as done:
            return done.value


async def alist_all(call, **params):
    """Async transport adapter for :func:`list_all`'s exact enumeration contract."""
    requests = _list_requests(params)
    request = next(requests)
    while True:
        try:
            reply = await call('list', **request)
        except Exception as error:
            request = requests.throw(error)
            continue
        try:
            request = requests.send(reply)
        except StopIteration as done:
            return done.value


# @beacon[
#   id=opc@ClaudeHostClient,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Exact local requests and durable cursors on fresh sockets: optional connect-only wait, explicit not-sent versus possible-send loss, no implicit resend or execution deadline. Raw operator/async observers stay fast by default.,
# ]
class Client:
    def __init__(self, socket_path=SOCKET_PATH):
        self.socket_path = str(socket_path)

    async def context(self, execution_id, generation):
        """Operator read; MCP uses its launch capability instead, never caller-selected identity."""
        return await self.acall('get_context_usage', execution_id=execution_id, generation=generation)

    def call(self, method, **params):
        return self.request(method, **params)

    # @beacon[
    #   id=opc@Client.request,
    #   slice_labels=opc-claude-restart,opc-claude-seats,opc-host-core,
    #   kind=ast,
    #   comment=One packet after connect, carrying this process's caller label (P1 §5.1: OC_HOST_CALLER or the entry script's stem); a required call (connect_wait) refused with the exact ReaderUnavailable envelope, which read nothing, asks again under the connect-wait rules (0.25 s to 2 s apart, a notice from 5 s, the caller's deadline); an observer makes one attempt. Never a resend after a possible write.,
    # ]
    def request(self, method, *, connect_wait=False, deadline=None, on_reconnect=None, **params):
        """One packet after connect. A gap callback may refresh capabilities before that packet.

        Transport options never enter host params. With no deadline, there is no read or
        execution cutoff; an observer may supply its own pre-existing deadline. A required call
        (``connect_wait``) refused ReaderUnavailable, which read nothing, waits and asks again.
        """
        started, notice, pause = time.monotonic(), 5.0, 0.25
        while True:
            try:
                return self._request_once(method, connect_wait=connect_wait, deadline=deadline,
                                          on_reconnect=on_reconnect, **params)
            except ReaderUnavailable:
                now = time.monotonic()
                if not connect_wait or (deadline is not None and now + pause >= deadline):
                    raise
                waited = now - started
                if waited >= notice:
                    reader_wait_notice(self.socket_path, waited)
                    notice = 5.0 + (int((waited - 5.0) // 30) + 1) * 30
                time.sleep(pause)
                pause = min(pause * 2, 2.0)

    def _request_once(self, method, *, connect_wait=False, deadline=None, on_reconnect=None, **params):
        data = json.dumps(host_packet(method, params), ensure_ascii=False).encode('utf-8')
        if len(data) > IPC_LIMIT:
            raise ValueError('IPC request exceeds 64 MiB')
        connection, gap = connect_host_socket(self.socket_path, wait=connect_wait, deadline=deadline)
        with connection:
            if gap and on_reconnect is not None:
                on_reconnect()
            def exact(length):
                result = bytearray()
                while len(result) < length:
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError('host observer deadline')
                        connection.settimeout(remaining)
                    chunk = connection.recv(min(65536, length - len(result)))
                    if not chunk:
                        raise HostReplyLost('IPC response lost: query exact receipt; NEVER repeat uncertain Send')
                    result.extend(chunk)
                return result
            try:
                connection.sendall(struct.pack('!Q', len(data)) + data)
                length = struct.unpack('!Q', exact(8))[0]
                if length > IPC_LIMIT:
                    raise HostReplyLost('IPC response lost: oversize response; use raw slices, never resend')
                response = json.loads(exact(length))
                if not isinstance(response, dict):
                    raise ValueError('host reply is not an object')
            except (OSError, ValueError) as error:
                raise HostReplyLost('IPC response lost after a possible write: query exact receipt; '
                                    'NEVER repeat uncertain Send') from error
            return unpack(response)

    async def acall(self, method, **params):
        try:
            reader, writer = await asyncio.open_unix_connection(self.socket_path)
        except OSError as error:
            raise HostNotSent(error) from error
        try:
            try:
                await write_packet(writer, host_packet(method, params))
                response = await read_packet(reader)
            except (OSError, ValueError, asyncio.IncompleteReadError) as error:
                raise HostReplyLost('IPC response lost after a possible write: query exact receipt; '
                                    'NEVER repeat uncertain Send') from error
            return unpack(response)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass  # Closing this observer must not replace its receipt/refusal with another error.

    async def subscribe(self, *, cursor=None, execution_id=None, limit=100):
        """Yield bounded durable pages. A cancelled/disconnected viewer has no execution effect."""
        while True:
            page = await self.acall('subscribe', cursor=cursor, execution_id=execution_id, limit=limit)
            cursor = page['cursor']
            yield page


def required_call(client, method, **params):
    """Opt a raw operator Client into waiting; existing pane/injected call adapters own their policy.

    This delegates to the same single-packet transport, never another connect or replay loop.
    """
    if isinstance(client, Client):
        return client.request(method, connect_wait=True, **params)
    return client.call(method, **params)


# ---------------------------------------------------------------------------------------------- the six questions
# Contract rev 1 [ap:HHYXMF] §4 and §10. K0: each helper answers the old way, through v1 (`state`, `list` by
# list_all, `recoveries`, `receipt`), in its question's answer shape, with `version: None` and `fallback: True`
# (an old host has no change number: a caller following `changes` treats such an answer as a full resync). Line B adds
# the fast path (the question itself, asked first: ruling 55). The parameters follow §4's refusal rule: an unlisted
# parameter, a missing required one or a malformed value is refused (QuestionRefused).

QUESTION_FIELDS = ('card', 'summary', 'record')
INVENTORY_KEYS = ('role', 'program', 'socket', 'parent', 'launched_by', 'title', 'ids', 'prefix', 'window', 'all',
                  'fault')  # fault: item 51's key, no value (item 66)
CHANGE_KEYS = ('role', 'program', 'socket', 'parent', 'ids')
SESSION_INCLUDES = ('recovery', 'last_receipt', 'synthetic')
_FALLBACK = {'version': None, 'fallback': True}
QUESTIONS = ('session', 'live', 'inventory', 'changes', 'quota', 'seat_facts')
_OLD_HOST = object()


# @beacon[
#   id=opc@client._ask,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=The question helpers' fast path (ruling 55): ask the question verb first, no health call and no cache; only a host answering unknown_method or questions_not_ready (item 24) sends the helper to its old way (list_all, version None, fallback True). question_refused is raised as QuestionRefused, ReaderUnavailable as it came; store and version pass through unchanged.,
# ]
def _ask(call, question, **params):
    """The question itself, first (§4, ruling 55): its answer unchanged, or ``_OLD_HOST`` on a host answering
    ``unknown_method`` or ``questions_not_ready`` (item 24). ``question_refused`` is raised as QuestionRefused;
    anything else (ReaderUnavailable included) is raised as it came, never turned into the old way."""
    try:
        return call(question, **{key: value for key, value in params.items() if value is not None})
    except Exception as error:
        if not isinstance(error, ReaderUnavailable):
            code = error_code(error)
            if code in (UNKNOWN_METHOD, QUESTIONS_NOT_READY):
                return _OLD_HOST
            if code == QUESTION_REFUSED:
                from .catalog import QuestionRefused
                msg = (getattr(error, 'error', None) or {}).get('message') or str(error)
                raise QuestionRefused(msg) from None
        raise


def _refuse(message):
    from .catalog import QuestionRefused
    raise QuestionRefused(message)


def _fields(fields):
    if fields not in QUESTION_FIELDS:
        _refuse(f"fields must be one of {', '.join(QUESTION_FIELDS)}")
    return fields


def _eid(value):
    if not isinstance(value, str) or not value.strip():
        _refuse('a session id (cc-… or the exact uuid) is required')
    value = value.strip()
    return value if value.startswith('cc-') else 'cc-' + value


def _card(record):
    from .catalog import rules
    return rules.card_of(record)


def _selected(call, fields, keep=None, newest=None, **selection):
    """One v1 selection through list_all, kept by ``keep`` (a rule over the fetched row), ``newest`` the N most recently
    active (by ``rules.recency`` of the fetched record, which is the card's own ``recency`` column; ties by id, as the
    question orders them), rendered as ``fields`` last: a card body carries only one of the stamps recency reads."""
    rows = list_all(call, **({**selection, 'summary': True} if fields == 'summary' else selection))
    if keep is not None:
        rows = [row for row in rows if keep(row)]
    if newest is not None:
        from .catalog import rules
        rows = sorted(rows, key=lambda row: (-(rules.recency(row) or 0), str(row.get('native_uuid') or '')))[:newest]
    return rows if fields != 'card' else [_card(row) for row in rows]


def _page(rows):
    return {'rows': sorted(rows, key=lambda row: str(row.get('execution_id') or row.get('id') or '')),
            'cursor': None, 'has_more': False, **_FALLBACK}


def _label(row, key):
    labels = row.get('labels') if isinstance(row.get('labels'), dict) else {}
    return labels.get(key)


# @beacon[
#   id=opc@ask_session,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The session question for callers (contract rev 1 §4): one session's row as card, summary or record, with its pending recovery, last receipt and newest background result on request and a model's measured window; K0 answers through state, recoveries, receipt and list_all (version None, fallback True); line B adds the fast path.,
# ]
def ask_session(call, id, *, fields='card', include=(), window_for=None):
    """``session``: ``{row, version, [recovery], [last_receipt], [synthetic], [window]}``; an unknown id is row None."""
    answer = _ask(call, 'session', id=id, fields=fields, include=list(include) if include else None,
                  window_for=window_for)
    if answer is not _OLD_HOST:
        return answer
    eid, fields = _eid(id), _fields(fields)
    include = tuple(include or ())
    if set(include) - set(SESSION_INCLUDES):
        _refuse(f"include takes only {', '.join(SESSION_INCLUDES)}")
    if window_for is not None and (not isinstance(window_for, str) or not window_for.strip()):
        _refuse('window_for names a model')
    try:
        record = call('state', execution_id=eid)
    except Exception as error:
        if (isinstance(error, (HostReplyLost, ReaderUnavailable)) or getattr(error, 'lost', False)
                or error_code(error) != EXECUTION_NOT_FOUND):
            raise
        record = None
    answer = {'row': None, **_FALLBACK}
    if record is not None:
        if fields == 'record':
            answer['row'] = record
        elif fields == 'summary':
            answer['row'] = next(iter(list_all(call, execution_ids=[eid], summary=True)), None)
        else:
            answer['row'] = _card(record)
    if 'recovery' in include:
        rid = (record or {}).get('pending_recovery')
        answer['recovery'] = next((r for r in call('recoveries', execution_id=eid) or []
                                   if r.get('recovery_id') == rid), None) if rid else None
    if 'last_receipt' in include:
        mid = (record or {}).get('last_input_uuid')
        answer['last_receipt'] = call('receipt', execution_id=eid, message_uuid=mid) if mid else None
    if 'synthetic' in include:
        answer['synthetic'] = (record or {}).get('last_synthetic_result')
    if window_for is not None:
        from .controls import compare_model
        answer['window'] = None
        for row in [record or {}] + list_all(call, all=True):
            found = next((window for name, window in ((row or {}).get('context_windows') or {}).items()
                          if type(window) is int and window > 0 and compare_model(window_for, name) == 'match'), None)
            if found is not None:
                answer['window'] = found
                break
    return answer


def ask_live(call, *, fields='card', role=None, cursor=None, limit=None):
    """``live``: every live record (v1 ``live: true``), optionally of one ``role``, as one page."""
    answer = _ask(call, 'live', fields=fields, role=role, cursor=cursor, limit=limit)
    if answer is not _OLD_HOST:
        return answer
    fields = _fields(fields)
    if role is not None and (not isinstance(role, str) or not role):
        _refuse('role is a launch role name')
    if cursor is not None:
        _refuse('this host answers live in one page: no cursor to continue')
    if limit is not None and (type(limit) is not int or limit < 1):
        _refuse('limit is a positive integer')
    return _page(_selected(call, fields, live=True, **({'role': role} if role else {})))


def ask_inventory(call, by, value=None, *, fields='card', cursor=None, limit=None, newest=None, purpose=None):
    """``inventory``: the sessions one key selects (§4), as one page (``newest: N``: the N most recently active)."""
    answer = _ask(call, 'inventory', by=by, value=value, fields=fields, cursor=cursor, limit=limit, newest=newest,
                  purpose=purpose)
    if answer is not _OLD_HOST:
        return answer
    from .catalog import rules
    fields = _fields(fields)
    if by not in INVENTORY_KEYS:
        _refuse(f"inventory is by exactly one of {', '.join(INVENTORY_KEYS)}")
    if cursor is not None:
        _refuse('this host answers an inventory in one page: no cursor to continue')
    if limit is not None and (type(limit) is not int or limit < 1):
        _refuse('limit is a positive integer')
    if newest is not None and (type(newest) is not int or not 1 <= newest <= 500):
        _refuse('newest is an integer 1..500')
    if by == 'fault':  # an older host keeps no fault key: only a host that answers the question selects by it
        _refuse('inventory by fault needs a host that answers the inventory question')
    if by == 'all':
        if purpose != 'maintenance' or value is not None:
            _refuse("inventory by all is the maintenance export: purpose 'maintenance', no value")
    elif purpose is not None:
        _refuse('purpose belongs to inventory by all')
    if by in ('role', 'program', 'socket', 'parent', 'launched_by', 'title') and (not isinstance(value, str) or not value):
        _refuse(f'inventory by {by} needs a text value')
    if by == 'ids' and not (isinstance(value, list) and 0 < len(value) <= 500 and all(isinstance(v, str) for v in value)):
        _refuse('inventory by ids takes a list of 1..500 ids')
    if by == 'prefix' and not (isinstance(value, str) and len(value) >= 8
                               and all(c in '0123456789abcdef' for c in value.lower())):
        _refuse('inventory by prefix takes 8 or more hex digits')
    if by == 'window' and not (type(value) in (int, float) and value > 0):
        _refuse('inventory by window takes seconds back, above 0')
    if by == 'role':
        rows = _selected(call, fields, newest=newest, all=True, role=value)
    elif by == 'program':
        rows = _selected(call, fields, newest=newest, programs=[value])
    elif by == 'socket':
        rows = _selected(call, fields, newest=newest, all=True, socket=value)
    elif by == 'ids':
        rows = _selected(call, fields, newest=newest, execution_ids=[_eid(v) for v in value])
    elif by == 'prefix':
        rows = _selected(call, fields, lambda row: str(row.get('native_uuid') or '').startswith(value.lower()),
                         newest=newest, all=True)
    elif by == 'window':
        cutoff = time.time() - value
        rows = _selected(call, fields, lambda row: not row.get('archived') and (rules.recency(row) or 0) >= cutoff,
                         newest=newest, window_days=value / 86400)
    elif by == 'all':
        rows = _selected(call, fields, newest=newest, all=True)
    else:
        rows = _selected(call, fields, (lambda row: row.get('parent') == value) if by == 'parent'
                         else (lambda row: _label(row, by) == value), newest=newest, all=True)
    if newest is not None:  # already the N most recently active, in that order (_selected)
        return {'rows': rows, 'cursor': None, 'has_more': False, **_FALLBACK}
    return _page(rows)


def ask_changes(call, since, *, fields='card', limit=None, **key):
    """``changes``: an old host keeps no change number, so every selected session is answered (a full resync)."""
    answer = _ask(call, 'changes', since=since, fields=fields, limit=limit, **key)
    if answer is not _OLD_HOST:
        return answer
    fields = _fields(fields)
    if type(since) is not int or since < 0:
        _refuse('since is a card version (an integer from an earlier answer, 0 at first)')
    if set(key) - set(CHANGE_KEYS) or len(key) > 1:
        _refuse(f"changes takes at most one of {', '.join(CHANGE_KEYS)}")
    if limit is not None and (type(limit) is not int or limit < 1):
        _refuse('limit is a positive integer')
    if not key:
        rows = _selected(call, fields, all=True)
    else:
        (by, value), = key.items()
        rows = ask_inventory(call, by, value, fields=fields)['rows']
    return {'rows': rows, 'has_more': False, **_FALLBACK}


def ask_quota(call, *, identity=None, annual=None):
    """``quota``: on an old host, the records today's quota readers read (the default window, full records) as the
    candidates, and the annual lane in §4's shape from the same records (``_annual_lane``); the choosing rule stays
    where it is (oc_backend.quota_snapshot, its annual lane), fed these."""
    answer = _ask(call, 'quota', identity=identity, annual=annual)
    if answer is not _OLD_HOST:
        return answer
    if identity is not None and not isinstance(identity, str):
        _refuse('identity is an account identity')
    if annual is not None and not (isinstance(annual, dict) and set(annual) == {'label', 'revision'}):
        _refuse('annual is {label, revision}')
    records = list_all(call)
    return {'stored': records, 'annual': _annual_lane(records, annual) if annual is not None else None, **_FALLBACK}


def _annual_lane(records, annual):
    """§4's annual answer for ``{label, revision}``, from an old host's records by the cards' own derivation
    (``rules.quota_group``, ``cards.quota_columns``: one copy of each): ``bindings``, the distinct credential bindings
    of that lane's candidates; ``any_ready``, whether one carries its own frame or is live and ready; ``frames``, the 4
    newest own-generation frames (full records, in id order, as the question orders them)."""
    from .catalog import rules
    from .catalog.cards import quota_columns
    mine = []
    for row in records:
        key = rules.quota_group(row)
        group = json.loads(key) if key else {}
        lane = group.get('annual')
        if (isinstance(lane, dict) and lane.get('label') == annual['label']
                and lane.get('revision') == annual['revision'] and (group.get('account') or {}).get('label') == annual['label']):
            mine.append((row, lane, quota_columns(row, key)))
    own = [(at, -math.inf if seq is None else seq, row) for row, _, (at, seq, ok) in mine if ok and math.isfinite(at)]
    newest = sorted(own, key=lambda item: item[:2], reverse=True)[:4]
    return {'bindings': [json.loads(text) for text in sorted({json.dumps(lane, sort_keys=True) for _, lane, _ in mine})],
            'any_ready': bool(newest) or any(ok for _, _, (_, _, ok) in mine)
            or any(rules.is_live(row) and row.get('state') == 'ready' for row, _, _ in mine),
            'frames': sorted((row for _, _, row in newest), key=lambda row: str(row.get('native_uuid') or ''))}


def ask_seat_facts(call, socket, *, title=None):
    """``seat_facts``: what a seat start asks (§4, §5), the way it asks today: busy non-Manager sessions on the
    socket and the busy seat count from the default window, a title clash at any age (at most 4), and the quota."""
    answer = _ask(call, 'seat_facts', socket=socket, title=title)
    if answer is not _OLD_HOST:
        return answer
    from .catalog import rules
    if not isinstance(socket, str) or not socket.strip():
        _refuse('seat_facts needs a socket')
    if title is not None and (not isinstance(title, str) or not title):
        _refuse('title is text')
    records = list_all(call)
    on_socket = {row.get('execution_id') for row in list_all(call, socket=socket)}
    busy = [row for row in records if rules.is_busy(row)]
    answer = {'busy_on_socket': [_card(row) for row in busy
                                 if row.get('execution_id') in on_socket and row.get('role') != 'Manager'],
              'seats_busy': sum(1 for row in busy if row.get('role') in ('worker', 'helper', 'base')),
              'title_taken': [_card(row) for row in list_all(call, all=True) if _label(row, 'title') == title][:4]
              if title is not None else [],
              'quota': ask_quota(call), **_FALLBACK}
    return answer
