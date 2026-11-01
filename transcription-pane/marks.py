"""The marks layer's kind registry: GET/POST /api/marks/<kind> is one route for every mark kind.

A kind declares how a request addresses its document, `shard_of(args)` (a GET's query fields, as a Query, or a POST's
JSON body; it answers the shard, or None for a single-document kind), `read(shard, rev)` and `write(shard, body)`
answering the reply, its GET fields and its body limit. The route (server.Handler._marks_route) owns the /m origin
guard, the method, the body bound and /api/pins' envelopes, so a later mark is a declaration in KINDS, not a hand-built
route, loader and toggler. U1 serves the sharded `round-reads`; single-document kinds (U2: 🔖, 📌, session notes, ★)
answer shard_of with None through the same interface. Pages read every kind through static/marks.js.
"""
from __future__ import annotations

import re
import threading

import item_keys
import round_reads

NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,63}\Z')


class MarkError(Exception):
    """A refused or failed mark request: the route answers {schemaVersion, status, error} with `code`."""

    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


class Query(dict):
    """A GET's single-valued query fields, so a kind can tell them from a POST body."""


class RoundReadsKind:
    """`round-reads`: Dan's explicit read/unread per round, one shard per conversation (round_reads.RoundReads)."""

    name = round_reads.KIND
    body_limit = 512 * 1024
    query_fields = frozenset({'of', 'rev'})

    def __init__(self, store=None):
        self.store = store if store is not None else round_reads.RoundReads()

    def shard_of(self, args):
        """GET ?of=<any stamped item key of the conversation>[&rev=]; POST {schemaVersion: 1, session, set}."""
        if isinstance(args, Query):
            if 'of' not in args or set(args) - self.query_fields:
                raise MarkError(400, 'schema', 'round reads take of=<item key> and an optional rev=')
            try:
                return item_keys.parse(args['of'])[0]
            except ValueError as error:
                raise MarkError(400, 'schema', str(error)) from None
        if (not isinstance(args, dict) or set(args) != {'schemaVersion', 'session', 'set'}
                or type(args['schemaVersion']) is not int or args['schemaVersion'] != 1
                or not isinstance(args['session'], str) or not item_keys.SESSION.fullmatch(args['session'])
                or not isinstance(args['set'], dict)):
            raise MarkError(400, 'schema', 'round reads take {schemaVersion: 1, session, set: {item key: true|false|null}}')
        return args['session']

    def read(self, shard, rev):
        try:
            return self.store.read(shard, rev)
        except round_reads.ReadFailure as error:
            raise MarkError(502, 'read-failure', str(error)) from None

    def write(self, shard, body):
        try:
            return self.store.write(shard, body['set'])
        except ValueError as error:
            raise MarkError(400, 'schema', str(error)) from None


KINDS = {RoundReadsKind.name: RoundReadsKind}


class Registry:
    """One instance of each declared kind, made on its first request, so a kind's store (locks, caches) is shared."""

    def __init__(self, kinds=None):
        self._made = dict(kinds or {})
        self._lock = threading.Lock()

    def kind(self, name):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise MarkError(404, 'missing', 'no such mark kind')
        with self._lock:
            if name not in self._made:
                if name not in KINDS:
                    raise MarkError(404, 'missing', f'no mark kind {name}')
                self._made[name] = KINDS[name]()
            return self._made[name]
