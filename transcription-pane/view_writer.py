"""Request-local, read-only attribution for View's 'Find the conversation that wrote this'.

A node's ancestry is read structurally (F2's every-level reply: each level's own AP-ID or UUID, nearest first) and every
identity in it is decided by the one engine truth, at the request:

  * a session's socket, when Room.open_sessions(socket=H) lists sessions there;
  * a program, when H is one of Room's program rows: its owner is the lead seat's holder, Room.seat("program:<P>");
  * a Manager, when the primary seat's holder, Room.seat("role:primary"), records that socket.

Each candidate's engine comes from Room.session(S).engine, its title and start from that same row, and its writing
evidence from the one OpenCode reader (opencode_records.read_conversation, projected onto the App's rows). No hub, no
name or marker heuristic, no prefix guess, no second inventory. A selection returns an existing showTurn input.
"""
from __future__ import annotations

from contextlib import contextmanager
import datetime
import json
import re
import sys
from pathlib import Path

import item_keys
from claude_reader import ReaderError
from engine.room import Room
from engine.store import Store, StoreError
import opencode_records
from item_stars import locate_item
from opencode_conversation import Message, build_rows

UUID = r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
AP = re.compile(r'\[ap:([A-Za-z0-9]+)\]')
MANAGER = re.compile(r'(?<![\w-])Manager-Session-(\d+)(?:-([a-z]))?(?![\w-])')
MATCH_LIMIT = 50


def ancestors(markdown):
    """The node's structural ancestry from F2's every-level reply: itself first, then nearest parent first.

    Each level is one heading and the backticked UUID line under it; a level's identity is its own AP-ID when the
    heading carries one, else that UUID. No title, marker or tag decides anything here."""
    if not isinstance(markdown, str):
        raise ValueError('Workflowy ancestors did not return Markdown')
    nodes, pending = [], None
    for line in markdown.splitlines():
        heading = re.match(r'^#{1,}\s+(?:⦿|⦁|•)?\s*(.+)', line)
        if heading:
            pending = heading[1]
        elif pending and (uuid := re.fullmatch(r'`(' + UUID + r')`', line.strip())):
            ap = AP.match(pending)
            nodes.append({'uuid': uuid[1].lower(), 'handle': ap[0] if ap else uuid[1].lower(), 'name': pending})
            pending = None
        elif line.strip():
            pending = None
    if not nodes or len({n['uuid'] for n in nodes}) != len(nodes):
        raise ValueError('Workflowy ancestor chain has no unambiguous node identities')
    return list(reversed(nodes))  # the AP itself, then nearest parent first


def _seconds(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value / 1000 if value > 100_000_000_000 else value
    try:
        return datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0


def _aliases(node):
    return {node['handle'], node['uuid'], node['uuid'][:8]}


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def writing_call(messages, node, created=0):
    """Successful direct Workflowy writes to this node, newest first, excluding copied fork history.

    Mentions in prose, read calls, failed calls and a child's creation under this
    node are not writes to it. Capture/etch can prove a new node by returned identity.
    """
    from oc_client import msg_tools
    aliases, found = _aliases(node), []

    def created_identity(value):
        if isinstance(value, list):
            return any(created_identity(v) for v in value)
        if not isinstance(value, dict):
            return False
        return any((k in ('ap_id', 'uuid', 'node_id', 'id', 'handle') and isinstance(v, str) and v in aliases)
                   or (isinstance(v, (list, dict)) and created_identity(v)) for k, v in value.items())

    for message in messages:
        at = ((message.get('time') or {}).get('created') or 0) / 1000  # native OpenCode milliseconds
        if message.get('type') != 'assistant' or (created and at < created):
            continue
        for call in msg_tools(message):
            if call['status'] != 'completed' or call['error']:
                continue
            family = re.search(r'(?:^|[_\.])(?:workflowy_)?(node|anchor)$', call['name'])
            args = _object(call['input'])
            params, verb = _object(args.get('params')), args.get('verb')
            result = _object(call['output'])
            if not family or result.get('success') is False or result.get('isError') is True:
                continue
            direct = ((family[1] == 'node' and verb in ('edit', 'append_note', 'prepend_note')) or
                      (family[1] == 'anchor' and verb == 'point.extract')) and params.get('node_handle') in aliases
            made = ((family[1], verb) in (('anchor', 'point.capture'), ('node', 'etch')) and
                    created_identity(result))
            if direct or made:
                key = item_keys.call_key(item_keys.opencode_session(message.get('sessionID', '')), message.get('id'), call['id'])
                # sessionID is supplied by the request-local reader below, not assumed in native messages.
                if key:
                    found.append({'key': key, 'call': call['id'], 'writtenAt': at, 'verb': family[1] + '.' + verb})
    # Reverse before sorting so equally timed calls retain newest transcript position first.
    return sorted(reversed(found), key=lambda c: c['writtenAt'], reverse=True)


class RoomWriterSources:
    """Stateless adapters onto Room, the one OpenCode reader and the History archive.

    Every read opens its own read-only Room (or uses the one a caller injects) and keeps no owner state: no cached
    session row, copy, title or verdict survives a call, and the instance may live as long as its caller likes."""

    def __init__(self, claude=None, archive=None, *, room=None):
        self.claude, self.archive = claude, archive
        self._room_source = room
        self.warnings = []

    @contextmanager
    def _room(self):
        if self._room_source is not None:
            yield self._room_source() if callable(self._room_source) else self._room_source
            return
        with Store.reader() as store:
            yield Room.over(store)

    @staticmethod
    def _room_call(room, method, *args, **kwargs):
        """Invoke one declared Room read method, never an open-ended attribute lookup."""
        readers = {
            'open_sessions': lambda: room.open_sessions(*args, **kwargs),
            'program': lambda: room.program(*args, **kwargs),
            'seat': lambda: room.seat(*args, **kwargs),
            'session': lambda: room.session(*args, **kwargs),
        }
        try:
            reader = readers[method]
        except KeyError:
            raise ValueError(f'unknown Room read {method!r}') from None
        return reader()

    def _read(self, method, *args, room=None, **kwargs):
        """One Room read's data or envelope; a typed refusal is raised by name, never answered as 'nothing found'."""
        if room is None:
            with self._room() as opened:
                try:
                    answer = self._room_call(opened, method, *args, **kwargs)
                except (StoreError, OSError) as error:
                    raise RuntimeError(f'the Engine Room store is unavailable ({type(error).__name__}: {error})') from None
        else:
            try:
                answer = self._room_call(room, method, *args, **kwargs)
            except (StoreError, OSError) as error:
                raise RuntimeError(f'the Engine Room store is unavailable ({type(error).__name__}: {error})') from None
        if not isinstance(answer, dict) or not answer.get('ok'):
            raise RuntimeError(((answer or {}).get('message') or 'the Engine Room refused the read')
                               + f" [{(answer or {}).get('code') or 'room_error'}]")
        return answer['data'] if 'data' in answer else answer

    def _read_optional(self, method, *args, **kwargs):
        """One Room read's data, or None for Room's own not_found; every other refusal is raised by name."""
        try:
            return self._read(method, *args, **kwargs)
        except RuntimeError as error:
            if str(error).endswith('[not_found]'):
                return None
            raise

    def sessions_for_socket(self, handle):
        """The sessions Room records under one socket, newest start first."""
        items = self._read('open_sessions', socket=handle).get('items') or []
        return [self.candidate(row['id'], row) for row in items]

    def program_owner(self, handle):
        """A program's lead seat holder from Room.seat('program:<P>'), or None."""
        holder = (self._read('seat', f'program:{handle}') or {}).get('holder')
        return self.candidate(holder) if holder else None

    def primary_manager(self):
        """The primary seat's holder from Room.seat('role:primary'), or None."""
        holder = (self._read('seat', 'role:primary') or {}).get('holder')
        return self.candidate(holder) if holder else None

    def program_handles(self, handles):
        """The handles among these that Room records as program roots, in one snapshot."""
        found = set()
        with self._room() as room:
            for handle in handles:
                if self._read_optional('program', handle, live=False, room=room) is not None:
                    found.add(handle)
        return found

    def session(self, sid):
        """One recorded session row from Room, or None when Room has no row for it."""
        return self._read_optional('session', sid, live=False)

    def candidate(self, sid, row=None):
        """One candidate from its recorded session row: engine, title, start and socket from Room alone."""
        row = row if isinstance(row, dict) else self.session(sid)
        if row is None:
            raise RuntimeError(f'the Engine Room has no row for session {sid}')
        cand = {'backend': row.get('engine'), 'id': sid, 'socket': row.get('socket'),
                'title': row.get('label') or row.get('id') or sid, 'created': _seconds(row.get('started_at'))}
        if cand['backend'] not in ('claude', 'opencode', 'antigravity'):
            raise RuntimeError(f"session {sid} has no recorded engine ({cand['backend']!r})")
        if self.history_copy(cand) is not None:
            cand['archived'] = True
        return cand

    def history_copy(self, candidate):
        """An exact recorded session's existing History row, read per call: no archive-wide ownership search, no memo."""
        key = candidate['backend'] + ':' + candidate['id']
        if not self.archive:
            return None
        try:
            page = self.archive.sessions(keys=[key])
        except (OSError, RuntimeError, ValueError, ReaderError):
            self.warnings.append('History copy unavailable for ' + candidate['id'])
            return None
        return next(
            (r for r in page.get('claude', []) + page.get('opencode', []) + page.get('antigravity', [])
             if (r.get('archived') or {}).get('key') == key),
            None,
        )

    def conversation(self, sid):
        """(messages, rows, epoch) for one OpenCode conversation, read whole through its one reader at this request."""
        data = opencode_records.read_conversation(sid)
        messages = data.get('messages') or []
        sources = [Message(message, json.dumps(message, ensure_ascii=False)) for message in messages]
        rows = build_rows(sid, sources)
        return messages, rows, 'oc_' + str(data.get('last_message_id') or 'empty')

    def writing(self, candidate, node):
        """One live OpenCode conversation's proved writes to this node; other engines attribute none."""
        if candidate['backend'] != 'opencode' or candidate.get('archived'):
            return []  # host associations are not assumed; History only stores tool previews
        try:
            messages, rows, _epoch = self.conversation(candidate['id'])
        except (opencode_records.OpenCodeReadError, OSError, ValueError) as error:
            self.warnings.append(f'copy_unavailable: {error}')
            raise RuntimeError(f'copy_unavailable: {error}') from None
        writes = writing_call(messages, node, candidate.get('created') or 0)
        facts = {c['star']['key']: c for r in rows for c in r.get('calls', []) if c.get('star')}
        for write in writes:
            call = facts.get(write['key'], {})
            write.update(time=call.get('time'), inputBytes=call.get('inputBytes'), outputBytes=call.get('outputBytes'))
            if call.get('time') is not None:
                write['writtenAt'] = call['time']
        return sorted(writes, key=lambda w: w['writtenAt'], reverse=True)

    def turn(self, candidate, write):
        sid, backend, title = candidate['id'], candidate['backend'], candidate['title']
        if candidate.get('archived'):
            copy = self.history_copy(candidate)
            if not copy:
                raise ValueError('No History copy is available for this recorded conversation')
            key = copy['archived']['key']
            descriptor = {'backend': 'history', 'identity': 'history:' + key, 'key': key,
                          'sessionRef': copy['sessionRef'], 'scopeRef': copy['scopes'][0]['scopeRef'],
                          'scopeLabel': 'main', 'title': title}
            page = self.archive.events(key)
            rows = page.get('events') or []
        elif backend == 'opencode':
            _messages, rows, epoch = self.conversation(sid)
            descriptor = {'backend': backend, 'id': sid, 'identity': 'opencode:' + sid}
            if write:
                # locate_item remains the only key -> position rule. These are this reader's
                # freshly projected rows, not an archived/saved seq.
                def read_page(_backend, _address, start=None, *, cursor=None, file_epoch=None):
                    if file_epoch is not None and file_epoch != epoch:
                        raise ReaderError(409, 'stale-epoch', 'the conversation changed; find the writer again')
                    position = 0 if start is None else int(start)
                    return {'events': rows[position:], 'fileEpoch': epoch, 'hasMore': False, 'status': 'complete'}

                located = locate_item(write['key'], backend, [sid], read_page)
                if located['seq'] is not None:
                    return {'session': {'kind': 'viewer', 'title': title, 'descriptor': descriptor},
                            'seq': located['seq'], 'key': write['key'], 'call': write['call'],
                            'kind': 'tool', 'readOnly': True}, 'writing-call'
        elif backend == 'antigravity':
            refs = self.claude.live_address(sid[4:], backend='antigravity') if self.claude else None
            if not refs:
                raise ValueError('Antigravity conversation is not available live')
            descriptor = {'backend': 'antigravity', 'identity': 'host:' + sid, 'source': 'host',
                          'executionId': sid, 'uuid': sid[4:], 'sessionRef': refs[0], 'scopeRef': refs[1],
                          'scopeLabel': 'main'}
            page = self.claude.events(sessionRef=refs[0], scopeRef=refs[1])
            rows, epoch = page.get('events') or [], page.get('fileEpoch')
        else:
            record = next((r for r in self.claude._inventory_call('list', execution_ids=[sid], summary=True)
                           if r.get('execution_id') == sid), None) if self.claude else None
            if not record or (record.get('archived') or {}).get('by') == 'forget':
                raise ValueError('Claude conversation is not available live')
            gen = record.get('generation')
            # Mint through the facade's existing handle authority, exactly as its inventory does.
            session = self.claude._ref('session', (sid, gen))
            scope = self.claude._ref('scope', (sid, gen, 'main'))
            descriptor = {'backend': 'claude', 'identity': 'host:' + sid, 'source': 'host',
                          'executionId': sid, 'uuid': record.get('native_uuid') or sid[3:],
                          'sessionRef': session, 'scopeRef': scope, 'scopeLabel': 'main'}
            page = self.claude.events(sessionRef=session, scopeRef=scope)
            rows, epoch = page.get('events') or [], page.get('fileEpoch')
        # End-of-turn receipts have positions but are folded away by both presenters.
        last = max((r for r in rows if type(r.get('seq')) is int and r.get('kind') != 'result'), key=lambda r: r['seq'], default=None)
        return {'session': {'kind': 'viewer', 'title': title, 'descriptor': descriptor},
                'seq': last['seq'] if last else 0, 'uuid': last.get('uuid') if last else None,
                'kind': 'message', 'readOnly': True}, 'newest-row' if last else 'empty-or-indexing'


# @beacon[
#   id=opc-pane@resolve_writer,
#   slice_labels=opc-pane,opc-room-api,
#   kind=ast,
#   comment=Read-only View writer lookup: the node's structural ancestry checked against Room's own facts at the request (a socket by open_sessions(socket=H), a program by Room.program plus Room.seat('program:<P>')'s holder, the primary Manager by Room.seat('role:primary')), each candidate's engine, title and start from its recorded session row, and its writing calls from the one OpenCode reader. No hub, no marker or title heuristic, no prefix guess, no second inventory; keeps explicit copy errors, read-only live descriptors and exact History copies.,
# ]
def resolve_writer(handle, client, sources=None, candidate_id=None, call_key=None):
    """List recorded owners and cheap writing evidence; open only one candidate or an explicit selection."""
    sources = sources or RoomWriterSources()
    answer = {'schemaVersion': 1, 'handle': handle, 'found': False, 'via': None, 'owner': None,
              'candidates': [], 'chosen': None, 'turn': None, 'ambiguous': False, 'warnings': [],
              'sources': 'Workflowy ancestry, then the Engine Room\'s recorded sessions, seats, programs and the one '
                         'OpenCode reader; History copies of recorded session ids. No title, marker or prefix rule, '
                         'and no archive-wide transcript search. Archived nodes depend on the daemon returning their ancestry.',
              'omittedCandidates': 0, 'omittedCalls': 0}
    nodes = ancestors(client.call('node', 'ancestors', {'node_handle': handle, 'uuids': 'every-level'}))
    target, candidates, rule = nodes[0], [], 'newest seat on nearest recorded socket'
    ap = [node for node in nodes if node['handle'].startswith('[ap:')]  # Room keys a socket and a program by its AP-ID
    for node in ap:
        candidates = sources.sessions_for_socket(node['handle'])
        if candidates:
            answer.update(via='socket', owner=node)
            break
    if not candidates:
        programs = sources.program_handles([node['handle'] for node in ap])
        for node in ap:
            if node['handle'] not in programs:
                continue
            owner = sources.program_owner(node['handle'])
            if owner is not None:
                candidates = [owner]
                answer.update(via='program', owner=node)
                rule = "the program's lead seat holder"
                break
    if not candidates:
        primary = sources.primary_manager()
        socket = (primary or {}).get('socket')
        owner = next((node for node in nodes if socket and node['handle'] == socket), None)
        if primary is not None and owner is not None:
            candidates = [primary]
            answer.update(via='manager', owner=owner)
            rule = 'the primary Manager whose recorded socket is this ancestry'
    if not candidates:
        return {**answer, 'message': 'No writing conversation found for ' + handle + '.', 'warnings': sources.warnings}
    # Preserve candidate order and deduplicate registry bindings before the display cap.
    candidates = list({c['id']: c for c in candidates}.values())
    total = len(candidates)
    candidates = candidates[:MATCH_LIMIT]
    # Socket histories were already read here. Other ownership paths stay cheap:
    # only the sole candidate or an explicitly selected conversation needs its history.
    writes = {}
    for candidate in candidates:
        candidate['callsNote'] = (
            'History stores tool previews only; writing calls are not attributed.'
            if candidate.get('archived') else
            'Claude writing calls are not attributed; open the conversation.'
            if candidate['backend'] == 'claude' else
            'Antigravity writing calls are not attributed; open the conversation.'
            if candidate['backend'] == 'antigravity' else
            'Writing calls have not been read for this candidate.'
        )
        if answer['via'] == 'socket' or len(candidates) == 1 or candidate['id'] == candidate_id:
            try:
                calls = sources.writing(candidate, target)
                writes[candidate['id']] = calls or []
                if candidate['backend'] == 'opencode' and not candidate.get('archived'):
                    candidate['callsNote'] = '' if calls else 'No successful direct writing call was found in this conversation.'
            except (OSError, RuntimeError, ValueError, ReaderError) as error:
                candidate['callsNote'] = 'Writing calls unavailable: ' + str(error).splitlines()[0]
    if answer['via'] == 'socket' and any(writes.values()):
        candidates.sort(key=lambda c: (bool(writes.get(c['id'])), (writes.get(c['id']) or [{}])[0].get('writtenAt', 0), c['created']), reverse=True)
        rule = 'newest proved write to this AP; otherwise newest seat on nearest recorded socket'
    budget = MATCH_LIMIT - len(candidates)
    for candidate in candidates:
        calls = writes.get(candidate['id'], [])
        candidate['calls'], candidate['callCount'] = calls[:budget], len(calls)
        budget -= len(candidate['calls'])
        answer['omittedCalls'] += len(calls) - len(candidate['calls'])
    chosen = next((c for c in candidates if c['id'] == candidate_id), None) if candidate_id else candidates[0]
    # A program's lead seat names one owning session by rule, so its single candidate never requires a pick;
    # a socket or Manager list still does.
    ambiguous = total > 1 and answer['via'] != 'program'
    answer.update(found=True, candidates=candidates, chosen=chosen, ambiguous=ambiguous, rule=rule,
                  omittedCandidates=total - len(candidates), warnings=sources.warnings)
    if candidate_id and not chosen:
        return {**answer, 'message': 'That conversation is no longer among the listed candidates. Find the writer again.'}
    if ambiguous and not candidate_id:
        return {**answer, 'message': 'Several candidate conversations for ' + handle + '; choose one from the list.'}
    calls = writes.get(chosen['id'], [])
    write = next((w for w in calls if w['key'] == call_key), None) if call_key else next(iter(calls), None)
    if call_key and not write:
        return {**answer, 'message': 'That writing call is no longer available. Choose the conversation or find the writer again.'}
    try:
        turn, position = sources.turn(chosen, write)
        if call_key and position != 'writing-call':
            raise ValueError('That exact writing call could not be located')
    except (OSError, RuntimeError, ValueError, ReaderError) as error:
        return {**answer, 'message': 'Could not open a writing conversation for ' + handle + ': ' + str(error).splitlines()[0] + '.',
                'warnings': sources.warnings}
    answer.update(found=True, turn=turn, position=position, warnings=sources.warnings)
    answer['message'] = ('Opened the chosen conversation for ' + handle +
                         (' at its writing call.' if position == 'writing-call' else ' at its newest row.'))
    return answer
