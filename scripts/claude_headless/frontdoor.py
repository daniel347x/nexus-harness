"""The front door (contract rev 1 [ap:HHYXMF] §6; line B): one public socket, and a Reader verb's connection handed to
the Reader with one non-blocking send.

Hook shape the core calls (``Host.connection``, right after the first packet is read): ``attach(host)`` answers None
or an object whose ``take(packet, reader, writer)`` answers True when it took the connection (handed off or answered;
the core then returns without dispatching) and False to let the core dispatch as today. ``take`` is synchronous: it
never awaits, never runs a verb, never reads a second packet. Its one decision is :meth:`FrontDoor.route`.

- A host with no fork parent (every in-process ``Host(...)``) attaches no front door: it behaves exactly as before.
- **One pass per connection** ([ap:BQKQDF] 133): ``Host.serve`` hands the front door its listening socket
  (:meth:`FrontDoor.listen`). Each connection is accepted, its peer's uid checked and, when its whole first packet is
  already there, that packet read (exactly: what follows stays unread) and routed in the accept's own pass of the
  core's loop: handed off or answered at once, or the connection's ordinary loop (``Host.connection``) started with
  the packet already read, so a core verb is dispatched in the next pass. A packet not all there yet takes today's
  path, which reads it. asyncio's own server path took five passes before ``take``; on a busy loop each one waits
  behind everything queued ahead of it.
- ``reader_switch`` (``to: on | off | status``; ``claude_host.sh reader on|off|status``) is answered here, inside the
  core: the operator's switch, stored through the Catalog and applied at once (ruling 30). Nothing switches by itself.
- With the Reader on, every Reader verb of §6's table is handed off, also while the core is stopping; ``list``,
  ``state``, ``program_activity`` and the six questions only while the core's Catalog serves (every record has its
  card: ``host.catalog.serving()``, the test ``Host.dispatch`` makes). Before that (a store's first build) the core
  answers them exactly as with the Reader off, since cards are not yet the whole answer. A Catalog verb goes with the
  core's own ``host.catalog.context()`` (its clocks and cursor scope at that moment), after the core's pending card
  touches are written (``host.catalog.flush()``, as ``Cards.answer`` does first), so the Reader's answer is the core's.
  Bytes beyond the first packet are refused ``one request per connection`` and nothing is forwarded; a Reader that
  cannot take the connection now (stopped, starting, frozen, gone) gets ``ReaderUnavailable`` at once, never a
  fallback onto the core.
- A handed-off connection stays with the Reader for its life: a later packet on it, for a Reader verb or a core verb
  alike, is refused ``one request per connection`` and the connection closed (the client library never sends one).
- Each hand-off carries the front door's two stamps (``take`` began; a Catalog verb's touches written), from which
  the Reader times the request's stages (``health.reader.stages``, ``reader.STAGES``); ``health.reader.accepted``
  counts how connections came in (read in the accept's pass, handed off in it, or read later by today's path).
"""
import asyncio
import errno
import json
import os
import socket
import struct
import time

from . import reader as _reader
from .wire import IPC_LIMIT

PEEK_MAX = 1 << 20       # a first packet up to this size is read in the accept's own pass when it is all there
ACCEPTS_PER_PASS = 100   # asyncio's own bound on accepts in one pass (start_unix_server's backlog)
ACCEPT_RETRY = 1.0       # asyncio's own pause on EMFILE, ENFILE, ENOBUFS, ENOMEM before the listener is read again
STREAM_LIMIT = 2 ** 16   # start_unix_server's own StreamReader limit


def attach(host):
    """A front door only for a core that started a fork parent (``claude_host.py serve``, the rig); else None."""
    return FrontDoor(host) if _reader.registered() else None


def _drain(conn):
    """Read and drop what the caller already sent (at most ``PEEK_MAX``), never waiting: a Unix socket closed with
    input unread tells its caller ECONNRESET, where today's reader, which had read it, gave end-of-file."""
    taken = 0
    try:
        while taken < PEEK_MAX:
            chunk = conn.recv(1 << 16)
            if not chunk:
                return
            taken += len(chunk)
    except OSError:
        pass  # nothing more there now, or the caller went


def _drop(conn):
    """Close a connection unanswered (what ``read_packet`` refuses, or a foreign uid), as today: end-of-file."""
    _drain(conn)
    conn.close()


class FrontDoor:
    def __init__(self, host):
        self.host = host
        self.loop = self.server = self.make = None
        self.listening = False  # the one-pass accept is in place (an asyncio without its shapes keeps today's)
        self.accepted = {'in_pass': 0, 'handed_in_pass': 0, 'read_later': 0}  # health.reader.accepted
        self.tasks = set()      # connection loops this listener started: held while they run

    # @beacon[
    #   id=opc@frontdoor.FrontDoor.take,
    #   slice_labels=opc-claude-restart,
    #   kind=ast,
    #   comment=K0's hook in Host.connection, synchronous and never awaited: route()'s one decision for a connection's first packet (reader_switch answered inside the core; with the Reader on a Reader verb handed off by one non-blocking send_fds, the Catalog's verbs only while the core's Catalog serves, with its pending touches written and its context, stamped for its stages; bytes beyond the first packet refused one request per connection; ReaderUnavailable at once when the Reader cannot take it). Core verbs, and every verb while the Reader is off, go to dispatch as today.,
    # ]
    def take(self, packet, reader, writer):
        took = time.monotonic()  # the request's first stamp in the core (reader.STAGES: door, flush, total)
        answer = self.route(packet, bool(reader._buffer), writer.get_extra_info('socket').fileno(), took)
        if answer is None:
            return False
        if answer:
            writer.write(answer)
        return True  # Host.connection's finally closes the core's copy; the Reader's stays connected

    def route(self, packet, trailing, fd, took):
        """The front door's one decision for a connection's first packet (``trailing``: bytes already sent after it;
        ``fd``: the connection; ``took``: when the decision began): None to let the core dispatch it, ``b''`` once it
        was handed off, else the reply to write at once (``reader_switch``'s, or a refusal)."""
        method = packet.get('method')
        if method == 'reader_switch':
            return _reader.reply_bytes(self.switch(packet))
        link = self.host.reader
        if link is None or not link.handing_off() or method not in _reader.READER_VERBS:
            return None
        cards = getattr(self.host, 'catalog', None) if method in _reader.CATALOG_VERBS else None
        if method in _reader.CATALOG_VERBS and (cards is None or not cards.serving()):
            return None  # cards are not the whole answer yet: the core answers, exactly as with the Reader off
        if trailing:  # what the client sent after its first packet: refused, never forwarded
            link.counts['refused_one_request'] += 1
            return _reader.reply_bytes(_reader.ONE_REQUEST)
        context = flushed = None
        if cards is not None:
            cards.flush()  # the core's pending touches first, as Cards.answer writes them first (one small commit)
            flushed = time.monotonic()
            if not cards.serving():
                return None
            context = cards.context()
        refusal = link.hand_off(packet, fd, context, took=took, flushed=flushed)
        return b'' if refusal is None else _reader.reply_bytes(_reader.unavailable(refusal))

    def switch(self, packet):
        """``reader_switch``'s reply: the switch's state after the change, in the core's envelope."""
        params = packet.get('params', {})
        try:
            if not isinstance(params, dict) or set(params) != {'to'} or params['to'] not in ('on', 'off', 'status'):
                raise ValueError('reader_switch takes exactly to: on | off | status')
            if self.host.reader is None:
                raise RuntimeError('this host has no Reader attached')
            return {'ok': True, 'result': self.host.reader.switch(params['to'])}
        except Exception as error:
            return _reader.envelope(error)

    # the one-pass accept ([ap:BQKQDF] 133) ----------------------------------------------------------------------
    # @beacon[
    #   id=opc@frontdoor.FrontDoor.listen,
    #   slice_labels=opc-claude-restart,
    #   kind=ast,
    #   comment=Clarification 133: the core accepts every connection in one pass of its loop. Takes over the reader of the core's asyncio listening socket (the server keeps its bind, close and serving): each connection accepted, its uid checked and, when its whole first packet is already there, that packet read exactly and routed in the same pass (handed off, answered at once, or Host.connection started with it read: a core verb dispatched next pass); a packet not there yet takes today's path. An asyncio without these shapes keeps today's server untouched.,
    # ]
    def listen(self, server):
        """Take over the reader of ``server``'s listening socket (``Host.serve``'s asyncio Unix server, which keeps
        the socket's bind, close and serving) with :meth:`_accept`. Answers whether it did: an asyncio without the
        shapes this needs (its server's sockets, the loop's socket transport) leaves the server exactly as it was."""
        try:
            listeners = list(server._sockets)
            loop = asyncio.get_running_loop()
            make = loop._make_socket_transport
        except (AttributeError, TypeError, RuntimeError):
            return False
        self.loop, self.server, self.make = loop, server, make
        for listener in listeners:
            loop.add_reader(listener.fileno(), self._accept, listener)  # replaces asyncio's own accept handle
        self.listening = True
        return True

    def _accept(self, listener):
        """The listener is readable: every connection waiting (at most ``ACCEPTS_PER_PASS``), each admitted now."""
        for _ in range(ACCEPTS_PER_PASS):
            try:
                conn, address = listener.accept()
            except (BlockingIOError, InterruptedError, ConnectionAbortedError):
                return
            except OSError as error:
                if error.errno not in (errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM):
                    raise  # the loop logs it, as asyncio's own accept does
                self.loop.call_exception_handler({'message': 'socket.accept() out of system resource',
                                                  'exception': error})
                self.loop.remove_reader(listener.fileno())  # asyncio's own answer: pause, then read it again
                self.loop.call_later(ACCEPT_RETRY, self._resume, listener)
                return
            try:
                self._admit(conn, address)
            except Exception as error:  # one connection never stops the listener
                try:
                    conn.close()
                except OSError:
                    pass
                self.loop.call_exception_handler({'message': 'the front door could not admit a connection',
                                                  'exception': error})

    def _resume(self, listener):
        if self.server is not None and self.server.is_serving() and listener.fileno() != -1:
            self.loop.add_reader(listener.fileno(), self._accept, listener)

    def _admit(self, conn, address=''):
        """One accepted connection, in the accept's own pass: the uid check (as ``Host.connection`` makes it), then
        its first packet when it is all there, read exactly (what follows stays for its own answer) and routed now;
        else today's path, which reads it. A refusal ``read_packet`` would make (a hang-up before a byte, an oversize
        length, a packet that is not a JSON object) closes the connection unanswered, as today."""
        conn.setblocking(False)
        _, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid():
            _drop(conn)
            return
        try:
            head = conn.recv(PEEK_MAX, socket.MSG_PEEK)
        except (BlockingIOError, InterruptedError):
            head = None  # nothing sent yet
        except OSError:
            conn.close()
            return
        if head == b'':
            conn.close()
            return
        length = struct.unpack('!Q', head[:8])[0] if head is not None and len(head) >= 8 else None
        if length is not None and length > IPC_LIMIT:
            _drop(conn)
            return
        if length is None or len(head) < 8 + length:
            self.accepted['read_later'] += 1
            self._stream(conn, address)
            return
        data = conn.recv(8 + length)  # all there (the peek saw it): exactly this packet, never what follows it
        if len(data) != 8 + length:
            self.accepted['read_later'] += 1
            self._stream(conn, address, prefix=data)
            return
        try:
            packet = json.loads(data[8:].decode('utf-8'))
        except ValueError:
            packet = None
        if not isinstance(packet, dict):
            _drop(conn)
            return
        self.accepted['in_pass'] += 1
        answer = self.route(packet, len(head) > 8 + length, conn.fileno(), time.monotonic())
        if answer is None:
            self._stream(conn, address, first=packet)  # the core dispatches it, its packet already read
        elif answer:
            self._reply(conn, answer)
        else:
            self.accepted['handed_in_pass'] += 1
            conn.close()  # handed off: the core's copy goes, the Reader's stays connected (never a shutdown)

    def _stream(self, conn, address, first=None, prefix=b''):
        """The connection's ordinary loop, ``Host.connection(reader, writer, first)``, on a transport made in this
        pass for the core's server (it counts the connection, as asyncio's own accept does): ``first`` is the packet
        this pass read, ``prefix`` bytes of it already taken off the socket; with neither, it reads its packet."""
        loop = self.loop
        reader = asyncio.StreamReader(limit=STREAM_LIMIT, loop=loop)
        if prefix:
            reader.feed_data(prefix)
        protocol = asyncio.StreamReaderProtocol(reader, loop=loop)
        transport = self.make(conn, protocol, None, extra={'peername': address}, server=self.server)
        writer = asyncio.StreamWriter(transport, protocol, reader, loop)
        task = loop.create_task(self.host.connection(reader, writer, first))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _reply(self, conn, data):
        """A reply the front door gives at once (``reader_switch``'s, or a refusal): written now, and what the socket
        does not take at once by a transport that closes once it is written. What the caller already sent after its
        packet is read and dropped first (:func:`_drain`), as today's reader had read it."""
        _drain(conn)
        try:
            sent = conn.send(data)
        except (BlockingIOError, InterruptedError):
            sent = 0
        except OSError:
            conn.close()
            return
        if sent >= len(data):
            conn.close()
            return
        transport = self.make(conn, asyncio.Protocol(), None, server=self.server)
        transport.write(data[sent:])
        transport.close()
