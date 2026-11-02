"""Local host IPC: wait only before connect; never replay a possibly written request."""
import asyncio
import errno
import json
import socket
import struct
import sys
import time

from .host import SOCKET_PATH
from .wire import IPC_LIMIT, read_packet, write_packet


class HostError(RuntimeError):
    pass


class HostNotSent(OSError):
    """Connect failed: no request byte was written. Only this outcome may wait/reconnect."""
    def __init__(self, cause):
        super().__init__(getattr(cause, 'errno', None), str(cause))
        self.cause = cause


class HostReplyLost(HostError):
    """A request may have been written. Query its original receipt/UUID; never resend."""


def host_wait_notice(path, waited):
    print(f"⏳ Claude host unavailable at {path}; waiting ({waited:.0f}s, nothing sent). "
          "Ctrl-C stops waiting. Start: `bash scripts/claude_host.sh start`; "
          "recorded restart: `bash scripts/claude_restart.sh --recover OPERATION_ID`.", file=sys.stderr)


# @beacon[
#   id=opc@connect_host_socket,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=One connect-only wait shared by CLI and pane: ENOENT/ECONNREFUSED may wait without an elapsed cutoff; observers try once. Returns a connected socket and gap evidence or HostNotSent; never writes bytes or starts a host.,
# ]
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


def unpack(response):
    if (not isinstance(response, dict) or type(response.get('ok')) is not bool
            or (response['ok'] and 'result' not in response)
            or (not response['ok'] and not isinstance(response.get('error'), str))):
        raise HostReplyLost('IPC response lost: invalid host envelope; query exact receipt, never resend')
    if not response.get('ok'):
        raise HostError(f"{response.get('error')}: {response.get('message')}")
    return response['result']


def _list_requests(params):
    """Preserve the caller's exact selection; a successor's stale cursor restarts once."""
    cursor, seen, records, restarted = None, set(), [], False
    while True:
        try:
            reply = yield {**params, 'paged': True, 'cursor': cursor}
        except Exception as error:
            if cursor is None or restarted or 'invalid or stale list cursor' not in str(error):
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

    def request(self, method, *, connect_wait=False, deadline=None, on_reconnect=None, **params):
        """One packet after connect. A gap callback may refresh capabilities before that packet.

        Transport options never enter host params. With no deadline, there is no read or
        execution cutoff; an observer may supply its own pre-existing deadline.
        """
        data = json.dumps({'method': method, 'params': params}, ensure_ascii=False).encode('utf-8')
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
                await write_packet(writer, {'method': method, 'params': params})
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
