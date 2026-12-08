"""The front door (contract rev 1 [ap:HHYXMF] §6, as amended by DECISION [ap:QEPPTB]; line B): one public socket, and
a Reader verb's connection handed to the Reader with one non-blocking send.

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
- **The door** (DECISION [ap:QEPPTB]): while the Reader is on, a door process (``claude-door``, a child of the fork
  parent like every Reader process: :func:`door_main`, the core's side ``reader.DoorLink``) accepts beside the core on
  the same listening socket, which :meth:`FrontDoor.listen` sends it once bound (and again to every new door). Each
  connection goes to whichever of the two accepts it first; the idle door takes nearly all of them, so a read never
  meets the core's busy loop, and the core accepts whatever the door does not (stopped, frozen, slow or crashing).
  The door admits a connection exactly as the core's accept does (:func:`first_packet`: the uid check, exactly one
  packet), waiting up to ``DOOR_WAIT`` for a packet not all there yet. A Reader verb goes straight to the Reader's
  front over a channel the core brokers, in the core's own hand-off format (a Catalog verb while the core's Catalog
  serves, with the context the door computes from the core's anchors); every other verb goes to the core with one
  ``send_fds`` and its packet already read (:meth:`FrontDoor.door_passed`, into ``Host.connection``'s pre-read
  entry), as does any verb while the door has no channel to the front. Its refusals are its own: ``one request per
  connection``, and ``ReaderUnavailable`` when the front cannot take a hand-off now. It runs no verb, awaits nothing
  and holds no session, lock or store. A stopped, frozen or dead door strands only the connections it holds at that
  instant (``health.reader.door``: ``held`` now, ``stranded`` once it ended). At ``Host.begin_shutdown`` the shared
  listening socket is shut down, refusing every new connect at once whatever the door's state, and the door told to
  close its copy (:meth:`FrontDoor.stop_accepting`); at the core's end-of-file the door closes it first thing, and the
  fork parent kills a door that cannot (frozen) by its pidfd, so a next host's probe finds the path free.
- ``reader_switch`` (``to: on | off | status``; ``claude_host.sh reader on|off|status``) is answered here, inside the
  core: the operator's switch, stored through the Catalog and applied at once (ruling 30). Nothing switches by itself.
- With the Reader on, every Reader verb of §6's table is handed off, also while the core is stopping; ``list``,
  ``state``, ``program_activity`` and the six questions only while the core's Catalog serves (every record has its
  card: ``host.catalog.serving()``, the test ``Host.dispatch`` makes). Before that (a store's first build) the core
  answers them exactly as with the Reader off, since cards are not yet the whole answer. A Catalog verb goes with the
  core's own ``host.catalog.context()`` (its clocks and cursor scope at that moment), so the Reader's answer is the
  core's. The core commits each card touch by the end of the step that made it (term 1 of the DECISION), so the
  committed cards are the whole answer at every step's end: the door hands off with no flush, and the core's own
  hand-off's ``host.catalog.flush()`` finds nothing pending but after a rolled-back batch. Bytes beyond the first
  packet are refused ``one request per connection`` and nothing is forwarded; a Reader that cannot take the
  connection now (stopped, starting, frozen, gone) gets ``ReaderUnavailable`` at once, never a fallback onto the core.
- A handed-off connection stays with the Reader for its life: a later packet on it, for a Reader verb or a core verb
  alike, is refused ``one request per connection`` and the connection closed (the client library never sends one).
- Each hand-off carries its two stamps (``take`` began, or the door's routing; a core-routed Catalog verb's touches
  written), from which the Reader times the request's stages (``health.reader.stages``, ``reader.STAGES``);
  ``health.reader.accepted`` counts how the core's own listener took connections (read in the accept's pass, handed
  off in it, or read later by today's path), ``health.reader.door`` the door's.
"""
import asyncio
import collections
import errno
import json
import os
import selectors
import socket
import struct
import sys
import time

from . import reader as _reader
from .errors import INVALID_REQUEST
from .wire import IPC_LIMIT

PEEK_MAX = 1 << 20       # a first packet up to this size is read in the accept's own pass when it is all there
ACCEPTS_PER_PASS = 100   # asyncio's own bound on accepts in one pass (start_unix_server's backlog)
ACCEPT_RETRY = 1.0       # asyncio's own pause on EMFILE, ENFILE, ENOBUFS, ENOMEM before the listener is read again
STREAM_LIMIT = 2 ** 16   # start_unix_server's own StreamReader limit
# The door (DECISION [ap:QEPPTB]).
DOOR_PEEK_MAX = 64 * 1024  # a first packet up to this size is read by the door; a larger one (a Send's, a launch's:
                           # core verbs) goes to the core unread, at once, and is read there by today's path
DOOR_WAIT = 1.0            # a connection whose packet is not all there is held this long, then goes to the core
DOOR_RETRY = 0.002         # a packet partly there is looked at again this often (its bytes are never spun on)
DOOR_ACCEPTS = 64          # accepts in one pass before the door looks at its other sockets again
DOOR_TICK = 0.25           # the door's heartbeat, CPU and memory into its page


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


def _invalid_method_reply(packet, peer_pid=None):
    """One warning line and the typed refusal of a first packet whose ``method`` is not a string.

    A packet read off the wire is only checked for being a JSON object; a ``method`` that is a dict, a list, a number
    or None used to reach a membership test (``method in READER_VERBS``) and raise ``TypeError: unhashable type``.
    The door, the core's one-pass accept and the core's slow path all answer this typed ``invalid_request`` instead."""
    caller = packet.get('caller') if isinstance(packet, dict) else None
    method = packet.get('method') if isinstance(packet, dict) else None
    method_type = type(method).__name__
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} front door: invalid method caller={caller!r} "
          f"method_type={method_type} peer_pid={peer_pid!r}", file=sys.stderr, flush=True)
    return _reader.reply_bytes({'ok': False, 'error': 'ValueError',
        'message': f"invalid request: 'method' must be a string, got {method_type}",
        'code': INVALID_REQUEST})


# @beacon[
#   id=opc@frontdoor.first_packet,
#   slice_labels=opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=The admission the core's one-pass accept and the door share (DECISION [ap:QEPPTB]), never waiting: the peer's pid and uid read as Host.connection reads them and a foreign uid dropped, then the first packet read exactly when it is all there (what follows stays in the socket for its own answer, and whether anything follows is said); else how much is there; what read_packet refuses (a foreign uid, an oversize length, a packet that is not a JSON object) is dropped unanswered, as today; a packet whose 'method' is not a string is its own 'invalid_method' answer carrying the packet and peer pid, never a TypeError in a caller's membership test.,
# ]
def first_packet(conn, peek_max=PEEK_MAX, check_uid=True):
    """One accepted connection's admission, never waiting (the core's one-pass accept and the door both call it).

    The peer's uid is checked (as ``Host.connection`` checks it; ``check_uid=False`` for a connection already checked),
    then the first packet read exactly when it is all there and at most ``peek_max`` bytes with its header. Answers
    ``(kind, value)``: ``'packet'`` with ``(packet, raw, trailing)`` (``raw`` its JSON bytes, ``trailing`` whether
    bytes already follow it); ``'later'`` with ``(length, seen)`` when it is not all there or larger than ``peek_max``
    (``length`` None while fewer than 8 bytes are there; ``seen`` the bytes there now); ``'partial'`` with what a short
    read took off the socket; ``'drop'`` for what ``read_packet`` refuses (a foreign uid, an oversize length, a packet
    that is not a JSON object: closed unanswered, as today); ``'closed'`` for a hang-up before a byte."""
    conn.setblocking(False)
    peer_pid = None
    if check_uid:
        peer_pid, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid():
            return 'drop', None
    try:
        head = conn.recv(peek_max, socket.MSG_PEEK)
    except (BlockingIOError, InterruptedError):
        return 'later', (None, 0)  # nothing sent yet
    except OSError:
        return 'closed', None
    if head == b'':
        return 'closed', None
    if len(head) < 8:
        return 'later', (None, len(head))
    length = struct.unpack('!Q', head[:8])[0]
    if length > IPC_LIMIT:
        return 'drop', None
    if len(head) < 8 + length:
        return 'later', (length, len(head))
    data = conn.recv(8 + length)  # all there (the peek saw it): exactly this packet, never what follows it
    if len(data) != 8 + length:
        return 'partial', data
    try:
        packet = json.loads(data[8:].decode('utf-8'))
    except ValueError:
        packet = None
    if not isinstance(packet, dict):
        return 'drop', None
    if not isinstance(packet.get('method'), str):
        return 'invalid_method', (packet, peer_pid)
    return 'packet', (packet, data[8:], len(head) > 8 + length)


class FrontDoor:
    def __init__(self, host):
        self.host = host
        self.loop = self.server = self.make = None
        self.listening = False  # the one-pass accept is in place (an asyncio without its shapes keeps today's)
        self.listeners = []     # the core's listening sockets (its asyncio server's): what the door is sent
        self.stopping = False   # begin_shutdown shut them down: no new connect is admitted, no door is sent one
        self.accepted = {'in_pass': 0, 'handed_in_pass': 0, 'read_later': 0}  # health.reader.accepted
        self.from_door = 0      # connections the door passed to the core
        self.tasks = set()      # connection loops this listener started: held while they run

    # @beacon[
    #   id=opc@frontdoor.FrontDoor.take,
    #   slice_labels=opc-claude-restart,
    #   kind=ast,
    #   comment=K0's hook in Host.connection, synchronous and never awaited: route()'s one decision for a connection's first packet (reader_switch answered inside the core; with the Reader on a Reader verb handed off by one non-blocking send_fds, the Catalog's verbs only while the core's Catalog serves, with its context, stamped for its stages; bytes beyond the first packet refused one request per connection; ReaderUnavailable at once when the Reader cannot take it). Core verbs, and every verb while the Reader is off, go to dispatch as today.,
    # ]
    def take(self, packet, reader, writer):
        took = time.monotonic()  # the request's first stamp in the core (reader.STAGES: door, flush, total)
        if not isinstance(packet.get('method'), str):
            writer.write(_invalid_method_reply(packet))
            return True  # answered here: never a membership test on an unhashable method
        answer = self.route(packet, bool(reader._buffer), writer.get_extra_info('socket').fileno(), took)
        if answer is None:
            return False
        if answer:
            writer.write(answer)
        return True  # Host.connection's finally closes the core's copy; the Reader's stays connected

    # @beacon[
    #   id=opc@FrontDoor.route,
    #   slice_labels=opc-host-core,
    #   kind=ast,
    #   comment=Chooses Reader handoff by reader.reader_bound (the Reader verbs, and antigravity's stored reads: part 1 R4) and Catalog readiness, answers the Reader switch locally, answers a first packet whose 'method' is not a string with the typed invalid_request (never a TypeError), and leaves all other requests (Neon mutations and native boundaries included) on the core; unavailable handoffs are refused rather than executed here.,
    # ]
    def route(self, packet, trailing, fd, took):
        """The front door's one decision for a connection's first packet (``trailing``: bytes already sent after it;
        ``fd``: the connection; ``took``: when the decision began): None to let the core dispatch it, ``b''`` once it
        was handed off, else the reply to write at once (``reader_switch``'s, or a refusal)."""
        method = packet.get('method')
        if not isinstance(method, str):
            return _invalid_method_reply(packet)
        if method == 'reader_switch':
            return _reader.reply_bytes(self.switch(packet))
        link = self.host.reader
        if link is None or not link.handing_off() or not _reader.reader_bound(packet):
            return None
        cards = getattr(self.host, 'catalog', None) if method in _reader.CATALOG_VERBS else None
        if method in _reader.CATALOG_VERBS and (cards is None or not cards.serving()):
            return None  # cards are not the whole answer yet: the core answers, exactly as with the Reader off
        if trailing:  # what the client sent after its first packet: refused, never forwarded
            link.counts['refused_one_request'] += 1
            return _reader.reply_bytes(_reader.ONE_REQUEST)
        context = flushed = None
        if cards is not None:
            cards.flush()  # only after a rolled-back batch is anything pending: every touch commits within its step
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
    #   slice_labels=opc-claude-restart,opc-host-core,
    #   kind=ast,
    #   comment=Clarification 133: the core accepts every connection in one pass of its loop. Takes over the reader of the core's asyncio listening socket (the server keeps its bind, close and serving): each connection accepted, its uid checked and, when its whole first packet is already there, that packet read exactly and routed in the same pass (handed off, answered at once, or Host.connection started with it read: a core verb dispatched next pass); a packet not there yet takes today's path. The bound socket is also what the door is sent (DECISION [ap:QEPPTB]), now and by every new door. An asyncio without these shapes keeps today's server untouched.,
    # ]
    def listen(self, server):
        """Take over the reader of ``server``'s listening socket (``Host.serve``'s asyncio Unix server, which keeps
        the socket's bind, close and serving) with :meth:`_accept`, and send the bound socket to the door (the
        Reader's ``DoorLink``; every new door is sent it too). Answers whether it did: an asyncio without the shapes
        this needs (its server's sockets, the loop's socket transport) leaves the server exactly as it was."""
        try:
            listeners = list(server._sockets)
            loop = asyncio.get_running_loop()
            make = loop._make_socket_transport
        except (AttributeError, TypeError, RuntimeError):
            return False
        self.loop, self.server, self.make, self.listeners = loop, server, make, listeners
        for listener in listeners:
            loop.add_reader(listener.fileno(), self._accept, listener)  # replaces asyncio's own accept handle
        self.listening = True
        door = getattr(getattr(self.host, 'reader', None), 'door', None)
        if door is not None:
            door.listening()
        return True

    # @beacon[
    #   id=opc@frontdoor.FrontDoor.stop_accepting,
    #   slice_labels=opc-claude-restart,
    #   kind=ast,
    #   comment=Host.begin_shutdown's door line (DECISION [ap:QEPPTB]): shut the shared listening socket down, so every new connect is refused at once whatever the door's state (frozen included: shutdown acts on the one open file description the core and the door both hold), and tell the door to close its copy; server.close() then closes the core's own, as before.,
    # ]
    def stop_accepting(self):
        """``Host.begin_shutdown``'s door line, before ``server.close()``: shut the shared listening socket down, so
        every new connect is refused at once (``ECONNREFUSED``: a next host's probe finds the path free) whatever the
        door's state, a frozen door included (a shutdown acts on the socket both processes hold, not on one copy), and
        tell the door to close its copy. Connections already queued are still accepted by whichever takes them."""
        self.stopping = True
        for listener in self.listeners:
            try:
                listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        door = getattr(getattr(self.host, 'reader', None), 'door', None)
        if door is not None:
            door.stop_accepting()

    def door_passed(self, conn, packet=None, trailing=False, took=None, prefix=b''):
        """A connection the door passed to the core (one ``send_fds``; ``reader.DoorLink`` reads it in one pass): with
        its first packet read, routed as the accept routes one (a core verb dispatched by ``Host.connection``'s
        pre-read entry in the next pass); a bare one (its packet not all there in time, or larger than the door reads)
        admitted as the core's own accept admits it, or, with bytes the door already took, read on by today's path."""
        self.from_door += 1
        conn.setblocking(False)
        if packet is not None:
            self._routed(conn, '', packet, trailing, took if type(took) in (int, float) else time.monotonic(),
                         count=False)
        elif prefix:
            self._stream(conn, '', prefix=prefix)
        else:
            self._admit(conn, '', count=False)

    def _accept(self, listener):
        """The listener is readable: every connection waiting (at most ``ACCEPTS_PER_PASS``), each admitted now."""
        for _ in range(ACCEPTS_PER_PASS):
            try:
                conn, address = listener.accept()
            except (BlockingIOError, InterruptedError, ConnectionAbortedError):
                return
            except OSError as error:
                if error.errno == errno.EINVAL:  # shut down (stop_accepting): server.close() follows at once
                    self.loop.remove_reader(listener.fileno())
                    return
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

    def _admit(self, conn, address='', count=True):
        """One accepted connection, in the accept's own pass (:func:`first_packet`, the admission the door shares):
        its first packet routed now when it is all there; else today's path, which reads it. What ``read_packet``
        would refuse closes the connection unanswered, as today. ``count``: the core's own listener took it
        (``health.reader.accepted``), not the door."""
        kind, value = first_packet(conn)
        if kind == 'drop':
            _drop(conn)
        elif kind == 'closed':
            conn.close()
        elif kind == 'invalid_method':
            if count:
                self.accepted['in_pass'] += 1  # its packet was read in this pass; it is answered, never a TypeError
            self._reply(conn, _invalid_method_reply(*value))
        elif kind in ('later', 'partial'):
            if count:
                self.accepted['read_later'] += 1
            self._stream(conn, address, prefix=value if kind == 'partial' else b'')
        else:
            if count:
                self.accepted['in_pass'] += 1
            packet, _, trailing = value
            self._routed(conn, address, packet, trailing, time.monotonic(), count)

    def _routed(self, conn, address, packet, trailing, took, count=True):
        """Act on :meth:`route`'s decision for a connection whose first packet is read: the core dispatches it (its
        ordinary loop started with the packet), its reply written at once, or it was handed off (the core's copy
        closed: the Reader's stays connected, never a shutdown)."""
        answer = self.route(packet, trailing, conn.fileno(), took)
        if answer is None:
            self._stream(conn, address, first=packet)  # the core dispatches it, its packet already read
        elif answer:
            self._reply(conn, answer)
        else:
            if count:
                self.accepted['handed_in_pass'] += 1
            conn.close()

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


# ------------------------------------------------------------------------------------------- the door process

# @beacon[
#   id=opc@frontdoor.door_main,
#   slice_labels=opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=The door process (claude-door; DECISION [ap:QEPPTB]), forked from the fork parent with the core's own code: accepts beside the core on the one listening socket the core sends it, admits each connection as the core's accept does (first_packet: the uid check, exactly one packet; one not all there waited for up to DOOR_WAIT), hands a Reader verb straight to the Reader's front over the channel the core brokers (the core's own hand-off format; a Catalog verb with the context computed from the core's anchors while its Catalog serves), passes every other verb to the core with one send_fds and its packet read, refuses one request per connection and ReaderUnavailable itself; runs no verb, awaits nothing, holds no session, lock or store; its numbers in a page of shared memory; closes its listener first at the core's end-of-file or stop.,
# ]
def door_main(sock, config):
    """The door process, in a fresh fork of the fork parent (``reader.ChildLink``'s calling shape ``function(sock,
    config)``): one thread and a selector over its socket to the core, the listening socket the core sends it, its
    channel to the Reader's front and the connections it holds (:class:`_Door`). It ends on the core's end-of-file."""
    _Door(sock).run()


class _Door:
    """The door's one thread. What it holds at any instant (``held`` in its page): connections accepted and not yet
    sent on (waiting for their packet, or for the core's socket to take them). Everything else is gone from it at once:
    handed to the front, passed to the core, answered (a refusal) or closed."""

    def __init__(self, core):
        self.core = core
        self.core.setblocking(False)
        self.selector = selectors.DefaultSelector()
        self.selector.register(core, selectors.EVENT_READ, 'core')
        self.page = _reader.DoorPage(None)  # this process's own until the core's hello brings the shared one
        self.listener = self.front = None
        self.front_handed = self.front_taken = 0
        self.pending = {}                    # fd -> [conn, deadline, partly there]: its packet awaited
        self.backlog = collections.deque()   # (message, conn, descriptors): passes the core's socket has not taken yet
        self.writing = False                 # waiting for the core's socket to take the backlog
        self.context, self.real, self.anchor, self.serving = None, True, None, False
        self.stopped = False                 # begin_shutdown: this door never listens again
        self.paused = None                   # the listener paused (EMFILE and the like) until then
        self.last_tick = 0.0

    def run(self):
        _reader._tell(self.core, {'op': 'ready', 'pid': os.getpid()})
        while True:
            events = self.selector.select(self._timeout())
            events.sort(key=lambda event: event[0].data != 'core')  # the core's end-of-file before any accept
            for key, mask in events:
                what = key.data
                if what == 'core':
                    if mask & selectors.EVENT_READ and not self._from_core():
                        self._end()
                        return
                    if mask & selectors.EVENT_WRITE:
                        self._flush_backlog()
                elif what == 'listener':
                    if self.listener is not None and key.fileobj is self.listener:
                        self._accept()
                elif what == 'front':
                    if key.fileobj is self.front:
                        self._from_front()
                elif key.fileobj.fileno() in self.pending:
                    self._admit(key.fileobj, check_uid=False)  # its packet arrived (or the caller went)
            self._due(time.monotonic())

    def _timeout(self):
        now = time.monotonic()
        due = self.last_tick + DOOR_TICK
        for _, deadline, partly in self.pending.values():
            due = min(due, deadline, now + DOOR_RETRY if partly else deadline)
        if self.paused is not None:
            due = min(due, self.paused)
        return max(0.0, due - now)

    def _due(self, now):
        for fd, (conn, deadline, partly) in list(self.pending.items()):
            if partly and fd in self.pending:
                self._admit(conn, check_uid=False)  # a packet partly there: looked at again, never spun on
            if fd in self.pending and now >= deadline:
                self._unpend(conn)
                self.page.add('late')
                self._to_core(conn)  # not all there in time: the core reads it by today's path
        if self.paused is not None and now >= self.paused and self.listener is not None:
            self.paused = None
            self.selector.register(self.listener, selectors.EVENT_READ, 'listener')
        if now - self.last_tick >= DOOR_TICK:
            self.last_tick = now
            usage = _reader._usage()
            self.page.set('beat_ms', now * 1000)
            self.page.set('cpu_ms', usage['cpu_s'] * 1000)
            self.page.set('rss_kb', (usage['rss_mb'] or 0) * 1024)

    # the core's socket ---------------------------------------------------------------------------------------------
    def _from_core(self):
        while True:
            try:
                data, fds, _, _ = socket.recv_fds(self.core, 65536, 4, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                return True
            except OSError:
                return False
            if not data and not fds:
                return False  # the core is gone: so is the door
            try:
                message = json.loads(data)
            except ValueError:
                message = None
            op = message.get('op') if isinstance(message, dict) else None
            if op == 'hello' and fds:
                self._take_page(fds.pop(0))
            if op in ('hello', 'context'):
                self.context, self.serving = message.get('context'), bool(message.get('serving'))
                self.real, self.anchor = bool(message.get('real', True)), message.get('anchor')
            elif op == 'listener' and fds and not self.stopped:
                self._take_listener(fds.pop(0))
            elif op == 'front' and fds:
                self._take_front(fds.pop(0))
            elif op == 'stop':
                self.stopped = True
                self._close_listener()
            for fd in fds:
                os.close(fd)

    def _take_page(self, fd):
        try:
            page = _reader.DoorPage(fd)
        except (OSError, ValueError):
            return
        finally:
            os.close(fd)
        counts = self.page.read()
        for field in ('accepted', 'held', 'dropped'):  # anything counted before it came (normally nothing)
            if counts[field]:
                page.add(field, counts[field])
        self.page = page

    def _take_listener(self, fd):
        self._close_listener()
        try:
            listener = socket.socket(fileno=fd)
        except OSError:
            os.close(fd)
            return
        listener.setblocking(False)  # already so: the one open file description the core's asyncio made
        self.listener = listener
        self.selector.register(listener, selectors.EVENT_READ, 'listener')
        self.page.set('listening', 1)

    def _close_listener(self):
        """Never listen on this socket again (the core is stopping, gone, or sent a newer one): the core's own stays."""
        if self.listener is None:
            return
        try:
            self.selector.unregister(self.listener)
        except (KeyError, ValueError):
            pass
        self.listener.close()
        self.listener, self.paused = None, None
        self.page.set('listening', 0)

    def _take_front(self, fd):
        self._drop_front()
        try:
            front = socket.socket(fileno=fd)
        except OSError:
            os.close(fd)
            return
        front.setblocking(False)
        self.front, self.front_handed, self.front_taken = front, 0, 0
        self.selector.register(front, selectors.EVENT_READ, 'front')
        self.page.set('in_flight', 0)

    def _drop_front(self):
        """The front is gone (or replaced): Reader verbs go to the core until the next front's channel comes."""
        if self.front is None:
            return
        try:
            self.selector.unregister(self.front)
        except (KeyError, ValueError):
            pass
        self.front.close()
        self.front = None
        self.page.set('in_flight', 0)

    def _from_front(self):
        while self.front is not None:
            try:
                data = self.front.recv(4096, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data = b''
            if not data:
                self._drop_front()
                return
            try:
                message = json.loads(data)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get('op') == 'taken' and type(message.get('n')) is int:
                self.front_taken = max(self.front_taken, message['n'])
                self.page.set('in_flight', max(0, self.front_handed - self.front_taken))

    # connections ---------------------------------------------------------------------------------------------------
    def _accept(self):
        for _ in range(DOOR_ACCEPTS):
            try:
                conn, _ = self.listener.accept()
            except (BlockingIOError, InterruptedError, ConnectionAbortedError):
                return
            except OSError as error:
                if error.errno in (errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM):
                    self.selector.unregister(self.listener)  # asyncio's own answer; the core accepts meanwhile
                    self.paused = time.monotonic() + ACCEPT_RETRY
                else:
                    self._close_listener()  # shut down (the core is stopping) or broken: the core's own stays
                return
            self.page.add('accepted')
            self.page.add('held')
            try:
                self._admit(conn)
            except Exception:
                self._unpend(conn)
                self._release(conn)  # one connection never stops the door

    def _admit(self, conn, check_uid=True):
        """One connection the door holds: :func:`first_packet` (the core's own admission), then route it, wait for
        its packet, or pass it to the core unread when it is larger than the door reads."""
        kind, value = first_packet(conn, DOOR_PEEK_MAX, check_uid)
        if kind == 'later' and (value[0] is None or 8 + value[0] <= DOOR_PEEK_MAX):
            self._pend(conn, partly=value[1] > 0)
            return
        self._unpend(conn)
        if kind == 'packet':
            packet, raw, trailing = value
            self._route(conn, packet, raw, trailing, time.monotonic())
        elif kind == 'invalid_method':
            self._answer(conn, _invalid_method_reply(*value))
        elif kind in ('later', 'partial'):
            self._to_core(conn, prefix=value if kind == 'partial' else b'')
        else:
            if kind == 'drop':
                self.page.add('dropped')
                _drain(conn)
            self._release(conn)

    def _pend(self, conn, partly):
        """Hold a connection until its packet is all there (at most ``DOOR_WAIT``): a silent one waits on its
        readability, one partly there is looked at again every ``DOOR_RETRY`` (a level-triggered read on bytes it
        leaves unread would spin)."""
        fd = conn.fileno()
        entry = self.pending.get(fd)
        if entry is None:
            entry = self.pending[fd] = [conn, time.monotonic() + DOOR_WAIT, partly]
        entry[2] = partly
        registered = fd in self.selector.get_map()
        if partly and registered:
            self.selector.unregister(conn)
        elif not partly and not registered:
            self.selector.register(conn, selectors.EVENT_READ, 'conn')

    def _unpend(self, conn):
        try:
            fd = conn.fileno()
        except OSError:
            return
        if self.pending.pop(fd, None) is not None and fd in self.selector.get_map():
            self.selector.unregister(conn)

    def _route(self, conn, packet, raw, trailing, took):
        """The door's decision, the core's own (``FrontDoor.route``) for what it can know: what ``reader_bound`` names
        (a Reader verb, or a stored Neon read) to the front (a Catalog verb only while the core's Catalog serves),
        everything else, and anything while it has no channel to the front, to the core with its packet read."""
        method = packet.get('method')
        if not isinstance(method, str):
            self._answer(conn, _invalid_method_reply(packet))
            return
        catalog = method in _reader.CATALOG_VERBS
        if (not _reader.reader_bound(packet) or self.front is None
                or (catalog and not (self.serving and self.context is not None))):
            self._to_core(conn, raw=raw, trailing=trailing, took=took)
            return
        if trailing:  # what the client sent after its first packet: refused, never forwarded
            self.page.add('refused_one_request')
            self._answer(conn, _reader.reply_bytes(_reader.ONE_REQUEST))
            return
        refusal = self._hand_off(conn, packet, self._context() if catalog else None, took)
        if refusal is not None:
            self._answer(conn, _reader.reply_bytes(_reader.unavailable(refusal)))

    def _context(self):
        """The core's ``Cards.context()`` at this moment: its wall clock, its settled clock (anchored at the Catalog's
        attach) and its cursor scope, computed here from the anchors it sent; a core whose clocks are not the machine's
        (a test's) sent its readings, which are used as they are."""
        if not self.real or not self.anchor:
            return dict(self.context)
        wall, mono = self.anchor
        return {'now': time.time(), 'cursor_scope': self.context.get('cursor_scope'),
                'settled_now': wall + (time.monotonic() - mono)}

    def _hand_off(self, conn, packet, context, took):
        """One non-blocking ``send_fds`` of the request (the core's hand-off format, stamped) and the connection to the
        front; None once sent, else the ``ReaderUnavailable`` message to answer at once."""
        if self.front_handed - self.front_taken >= _reader.IN_FLIGHT_MAX:
            self.page.add('refused_not_answering')
            return 'the read process is not taking requests'
        try:
            data, extra = _reader._handoff_message(packet, context, took, None, via='door')
        except (OSError, ValueError, TypeError):
            self.page.add('refused_not_answering')
            return 'the read process is not taking requests'
        self.page.add('to_reader')  # counted before the send: health never trails what the Reader may answer
        try:
            socket.send_fds(self.front, [data], [conn.fileno(), *extra], socket.MSG_DONTWAIT)
        except OSError as error:
            self.page.add('to_reader', -1)
            self.page.add('refused_not_answering')
            if not isinstance(error, (BlockingIOError, InterruptedError)):
                self._drop_front()  # its end is gone: the next front's channel comes from the core
            return 'the read process is not taking requests'
        finally:
            for memfd in extra:
                os.close(memfd)
        self.front_handed += 1
        self.page.set('in_flight', max(0, self.front_handed - self.front_taken))
        self._release(conn)  # the Reader's copy stays connected: never a shutdown
        return None

    def _to_core(self, conn, raw=None, trailing=False, took=None, prefix=b''):
        """Pass one connection to the core (``reader.DoorLink`` reads it into ``FrontDoor.door_passed``): its first
        packet read (``raw``), or bare (``prefix``: bytes of it already taken off the socket). Sent in order; what
        the core's socket cannot take now waits for it, still held here."""
        header = {'op': 'conn', 'read': raw is not None, 'trailing': bool(trailing), 'took': took}
        try:
            data, extra = _reader._pack(header, bytes(raw) if raw is not None else prefix)
        except OSError:
            self._release(conn)
            return
        self.page.add('to_core')
        self.backlog.append((b'C' + data, conn, extra))
        self._flush_backlog()

    def _flush_backlog(self):
        while self.backlog:
            data, conn, extra = self.backlog[0]
            try:
                socket.send_fds(self.core, [data], [conn.fileno(), *extra], socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                if not self.writing:
                    self.writing = True
                    self.selector.modify(self.core, selectors.EVENT_READ | selectors.EVENT_WRITE, 'core')
                return
            except OSError:
                return  # the core is gone: its end-of-file ends the door
            self.backlog.popleft()
            for fd in extra:
                os.close(fd)
            self._release(conn)
        if self.writing:
            self.writing = False
            self.selector.modify(self.core, selectors.EVENT_READ, 'core')

    def _answer(self, conn, data):
        """A refusal the door gives itself, at once: what the caller sent is read first (so it sees end-of-file after
        the reply, never a reset), then the reply (a few bytes, which an empty socket always takes), then close."""
        _drain(conn)
        try:
            conn.send(data)
        except OSError:
            pass
        self._release(conn)

    def _release(self, conn):
        """The connection is no longer the door's: its copy closed, and it no longer counts as held."""
        try:
            conn.close()
        except OSError:
            pass
        self.page.add('held', -1)

    def _end(self):
        """The core is gone: the listener first (a next host's probe must find the path free), then everything held
        (stranded: nobody is left to pass it to)."""
        self._close_listener()
        for conn, _, _ in list(self.pending.values()):
            self._unpend(conn)
            self._release(conn)
        while self.backlog:
            _, conn, extra = self.backlog.popleft()
            for fd in extra:
                os.close(fd)
            self._release(conn)
        self._drop_front()
