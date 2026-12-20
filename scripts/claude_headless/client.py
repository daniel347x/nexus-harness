"""Local host IPC: one connect and one request; never replay a possibly written request."""
import asyncio
import json
import socket
import struct
import time

from .errors import INVALID_LIST_CURSOR, OPERATION_FAILED, decode_error, error_code, error_object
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
    """Connect failed: no request byte was written."""
    def __init__(self, cause):
        super().__init__(getattr(cause, 'errno', None), str(cause))
        self.cause = cause


class HostReplyLost(HostError):
    """A request may have been written. Query its original receipt/UUID; never resend."""


def host_packet(method, params):
    """One explicit request, with no environment or argv-derived attribution."""
    return {'method': method, 'params': params}


# @beacon[
#   id=opc@connect_host_socket,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=One local connect shared by CLI and pane, returning the socket and false gap evidence or raising HostNotSent immediately. The legacy wait keyword is unused; no polling or retry.,
# ]
def connect_host_socket(socket_path, *, wait=False, deadline=None, timeout=None):
    """Return (socket, False) after one connect. The legacy wait keyword is unused.

    Every failed socket is closed. Ctrl-C propagates. A caller owns the returned socket and
    must distinguish ALL failures after its first write attempt from this not-sent outcome.
    """
    remaining = None if deadline is None else deadline - time.monotonic()
    if remaining is not None and remaining <= 0:
        raise HostNotSent(TimeoutError('host connect observer budget elapsed'))
    connection = socket.socket(socket.AF_UNIX)
    try:
        connect_timeout = (timeout if remaining is None else remaining if timeout is None
                           else min(timeout, remaining))
        if connect_timeout is not None:
            connection.settimeout(connect_timeout)
        connection.connect(str(socket_path))
        return connection, False
    except OSError as error:
        connection.close()
        raise HostNotSent(error) from error
    except BaseException:
        connection.close()
        raise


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
#   comment=One connect and one local request on a fresh socket with explicit not-sent versus possible-send loss, no ambient caller attribution and no retry or implicit resend. Existing caller-supplied observation budgets remain explicit.,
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
    #   comment=Writes one explicit method/params packet after one connect and reads one reply. Connect failures raise HostNotSent, possible-write loss or an oversized reply raises HostReplyLost without a resend remedy, and host refusals remain named errors; legacy connect_wait and on_reconnect are unused.,
    # ]
    def request(self, method, *, connect_wait=False, deadline=None, on_reconnect=None, **params):
        """One request with no retry, including an oversized reply. Legacy connect_wait/on_reconnect keywords are unused."""
        data = json.dumps(host_packet(method, params), ensure_ascii=False).encode('utf-8')
        if len(data) > IPC_LIMIT:
            raise ValueError('IPC request exceeds 64 MiB')
        connection, _ = connect_host_socket(self.socket_path, deadline=deadline)
        with connection:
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
                    raise HostReplyLost('IPC response lost: oversize response; never resend')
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
    """Call the supplied adapter once; no connection wait or implicit replay."""
    return client.call(method, **params)
