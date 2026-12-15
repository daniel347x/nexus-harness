"""Local host IPC: wait only before connect; never replay a possibly written request."""
import asyncio
import errno
import json
import os
import socket
import struct
import sys
import time
from pathlib import Path

from .errors import (INVALID_LIST_CURSOR, OPERATION_FAILED, READER_UNAVAILABLE, decode_error, error_code, error_object,
                     is_reader_unavailable_reply)
from . import host as _host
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
    """The caller label this process's packets carry: the entry script's stem, or None when absent.

    It only names the caller in the host's counters: the host never trusts it as authority and reads no ambient env.
    """
    return (Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else None) or None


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
    def __init__(self, socket_path=None):
        self.socket_path = str(_host.SOCKET_PATH if socket_path is None else socket_path)

    async def context(self, execution_id, generation):
        """Operator read; MCP uses its launch capability instead, never caller-selected identity."""
        return await self.acall('get_context_usage', execution_id=execution_id, generation=generation)

    def call(self, method, **params):
        return self.request(method, **params)

    # @beacon[
    #   id=opc@Client.request,
    #   slice_labels=opc-claude-restart,opc-claude-seats,opc-host-core,
    #   kind=ast,
    #   comment=One packet after connect carrying the entry script stem caller label; a required call (connect_wait) refused ReaderUnavailable retries under connect-wait backoff, while observers make one attempt and never resend after a possible write.,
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

def required_call(client, method, **params):
    """Opt a raw operator Client into waiting; existing pane/injected call adapters own their policy.

    This delegates to the same single-packet transport, never another connect or replay loop.
    """
    if isinstance(client, Client):
        return client.request(method, connect_wait=True, **params)
    return client.call(method, **params)
