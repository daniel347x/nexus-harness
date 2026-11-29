"""The front door (contract rev 1 [ap:HHYXMF] §6; line B): one public socket, and a Reader verb's connection handed to
the Reader with one non-blocking send.

Hook shape the core calls (``Host.connection``, right after the first packet is read): ``attach(host)`` answers None
or an object whose ``take(packet, reader, writer)`` answers True when it took the connection (handed off or answered;
the core then returns without dispatching) and False to let the core dispatch as today. ``take`` is synchronous: it
never awaits, never runs a verb, never reads a second packet.

- A host with no fork parent (every in-process ``Host(...)``) attaches no front door: it behaves exactly as before.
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
  the Reader times the request's stages (``health.reader.stages``, ``reader.STAGES``).
"""
import time

from . import reader as _reader


def attach(host):
    """A front door only for a core that started a fork parent (``claude_host.py serve``, the rig); else None."""
    return FrontDoor(host) if _reader.registered() else None


class FrontDoor:
    def __init__(self, host):
        self.host = host

    # @beacon[
    #   id=opc@frontdoor.FrontDoor.take,
    #   slice_labels=opc-claude-restart,
    #   kind=ast,
    #   comment=Synchronous, never awaited: answers reader_switch inside the core; with the Reader on hands a Reader verb's connection off by one non-blocking send_fds (the Catalog's verbs only while the core's Catalog serves, with its pending touches written and its context: clocks and cursor scope), stamped for its stages (took, and flushed after the touches: health.reader.stages' door and flush), refuses bytes beyond the first packet (one request per connection) and answers ReaderUnavailable at once when the Reader cannot take it. Core verbs, and every verb while the Reader is off, go to dispatch as today.,
    # ]
    def take(self, packet, reader, writer):
        took = time.monotonic()  # the request's first stamp in the core (reader.STAGES: door, flush, total)
        method = packet.get('method')
        if method == 'reader_switch':
            writer.write(_reader.reply_bytes(self.switch(packet)))
            return True
        link = self.host.reader
        if link is None or not link.handing_off() or method not in _reader.READER_VERBS:
            return False
        cards = getattr(self.host, 'catalog', None) if method in _reader.CATALOG_VERBS else None
        if method in _reader.CATALOG_VERBS and (cards is None or not cards.serving()):
            return False  # cards are not the whole answer yet: the core answers, exactly as with the Reader off
        if reader._buffer:  # what the client sent after its first packet: refused, never forwarded
            link.counts['refused_one_request'] += 1
            writer.write(_reader.reply_bytes(_reader.ONE_REQUEST))
            return True
        context = flushed = None
        if cards is not None:
            cards.flush()  # the core's pending touches first, as Cards.answer writes them first (one small commit)
            flushed = time.monotonic()
            if not cards.serving():
                return False
            context = cards.context()
        refusal = link.hand_off(packet, writer.get_extra_info('socket').fileno(), context, took=took, flushed=flushed)
        if refusal is not None:
            writer.write(_reader.reply_bytes(_reader.unavailable(refusal)))
        return True  # Host.connection's finally closes the core's copy; the Reader's stays connected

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
