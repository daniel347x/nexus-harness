"""Request-local, read-only attribution for View's 'Find the conversation that wrote this'.

Seat records, not socket names, decide ownership. No store, background work or
conversation-engine state is introduced; a selection returns an existing showTurn input.
"""
from __future__ import annotations

import datetime
import json
import re

import item_keys
import pane_room
from claude_reader import ReaderError
from item_stars import locate_item

UUID = r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
AP = re.compile(r'\[ap:([A-Za-z0-9]+)\]')
MANAGER = re.compile(r'(?<![\w-])Manager-Session-(\d+)(?:-([a-z]))?(?![\w-])')
MATCH_LIMIT = 50


def ancestor_nodes(markdown):
    """Read F2 identities from leading AP-IDs and Manager Dock marker suffixes, not title mentions."""
    if not isinstance(markdown, str):
        raise ValueError('Workflowy ancestors did not return Markdown')
    nodes, pending = [], None
    for line in markdown.splitlines():
        heading = re.match(r'^#{1,}\s+(?:⦿|⦁|•)?\s*(.+)', line)
        if heading:
            pending = heading[1]
        elif pending and (uuid := re.fullmatch(r'`(' + UUID + r')`', line.strip())):
            ap = AP.match(pending)
            # F2's right-side marker run follows the heading's title/tags/metrics.
            markers = re.search(r'(?:\s(?:⚓|⭐|Ⓛ|✓|🗺️|📄))+\s*$', pending)
            manager_dock = bool(markers and '⚓' in markers[0].split() and MANAGER.match(pending))
            nodes.append({'uuid': uuid[1].lower(), 'handle': ap[0] if ap else uuid[1].lower(),
                          'name': pending, 'manager_dock': manager_dock})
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


def _backend_of(sid: str) -> str:
    if sid.startswith('cc-'):
        return 'claude'
    if sid.startswith('agy-'):
        return 'antigravity'
    return 'opencode'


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


class WriterSources:
    """Adapters to existing owners; all inventories/indexes here die with this request.

    The Claude host is asked narrowly, never for its whole inventory: one session by its exact id,
    and the Managers by role (v1 ``list`` selectors, answered from the host's indexes)."""

    def __init__(self, claude=None, archive=None):
        self.claude, self.archive = claude, archive
        self._sessions = None
        self._records = {}
        self._managers = None
        self._indexes = {}
        self._copies = {}
        self.warnings = []

    def sessions(self):
        if self._sessions is None:
            from oc_client import oc_sessions
            try:
                self._sessions = oc_sessions()
            except (OSError, RuntimeError, ValueError):
                self._sessions = []
                self.warnings.append('OpenCode inventory unavailable')
        return self._sessions

    def seats(self, node):
        if AP.fullmatch(node['handle']):
            room = pane_room.open_room()
            try:
                items, ans = pane_room.drain_socket(room, node['handle']) if room is not None else ([], None)
            finally:
                pane_room.close_room(room)
            if pane_room.drain_ok(ans):
                if not items:
                    return []
                rows = {}
                for item in items:
                    sid = item['id']
                    row = {
                        'id': sid,
                        'backend': item.get('backend') or _backend_of(sid),
                        'created': _seconds(item.get('created')),
                        'title': item.get('title') or sid,
                    }
                    if (item.get('end_reason') in ('trimmed', 'forgotten', 'archived')
                            or (item.get('state') in ('closed', 'ended')
                                and self.history_copy(row) is not None)):
                        row['archived'] = True
                    rows[sid] = row
                return sorted(rows.values(), key=lambda r: r['created'], reverse=True)
        from oc_seat import socket_rows
        sessions = self.sessions()
        # AP form is canonical in the seat records. Also ask any UUID spelling
        # actually present in OpenCode metadata, without enumerating histories.
        handles = [node['handle']]
        handles += sorted({(s.get('metadata') or {}).get('socket') for s in sessions
                           if (s.get('metadata') or {}).get('socket') in _aliases(node)} - set(handles))
        if not AP.fullmatch(node['handle']):
            handles = list(dict.fromkeys(handles + [node['uuid'][:8]]))
        rows = {}
        for handle in handles:
            for created, sid, status, _, title in socket_rows(handle, sessions, False, {}):
                rows[sid] = {'id': sid, 'backend': _backend_of(sid),
                             'created': created / 1000, 'title': title}  # socket_rows' documented milliseconds
                if status == 'trimmed into 📦 History':
                    rows[sid]['archived'] = True
        return sorted(rows.values(), key=lambda r: r['created'], reverse=True)

    def host_record(self, sid):
        """One Claude session's summary by its exact id, any age; {} when the host holds none."""
        if sid not in self._records:
            records = self.claude._inventory_call('list', execution_ids=[sid], summary=True) if self.claude else []
            # An older host may ignore the selector and answer more: the exact id still decides.
            self._records[sid] = next((s for s in records if s.get('execution_id') == sid), {})
        return self._records[sid]

    def host_managers(self):
        """The Claude Managers' summaries at any age, as the host narrows by role (an older host ignores
        ``role`` and answers more, so managers keeps its own role test)."""
        if self._managers is None:
            self._managers = (self.claude._inventory_call('list', role='Manager', all_records=True, summary=True)
                              if self.claude else [])
        return self._managers

    @staticmethod
    def _claude_candidate(sid, record):
        return {'backend': 'claude', 'id': sid, 'title': (record.get('labels') or {}).get('title') or record.get('label') or sid,
                'created': _seconds(record.get('first_launched_at') or record.get('created_at')),
                **({'archived': True} if record.get('archived') else {})}

    def candidate(self, backend, sid):
        room = pane_room.open_room()
        try:
            res = room.session(sid, index_only=True) if room is not None else None
        finally:
            pane_room.close_room(room)
        if (isinstance(res, dict) and res.get('ok')
                and (res.get('coverage') or {}).get('store') != 'silent'
                and isinstance(res.get('data'), dict)
                and isinstance(res['data'].get('id'), str)):
            data = res['data']
            resolved_backend = data.get('backend') or backend or _backend_of(sid)
            title = data.get('title') or ''
            created = _seconds(data.get('created'))
            cand = {'backend': resolved_backend, 'id': sid, 'title': title or sid, 'created': created}
            if resolved_backend == 'opencode' and (not title or not created):
                record = next((s for s in self.sessions() if s.get('id') == sid), {})
                if record:
                    if not title:
                        cand['title'] = record.get('title') or sid
                    if not created:
                        cand['created'] = _seconds((record.get('time') or {}).get('created'))
            elif resolved_backend == 'claude' and self.claude and (not title or not created):
                try:
                    record = self.host_record(sid)
                except (OSError, RuntimeError, ValueError, ReaderError):
                    record = {}
                if record:
                    if not title:
                        cand['title'] = (record.get('labels') or {}).get('title') or record.get('label') or sid
                    if not created:
                        cand['created'] = _seconds(record.get('first_launched_at') or record.get('created_at'))
                    if record.get('archived'):
                        cand['archived'] = True
            if (data.get('end_reason') in ('trimmed', 'forgotten', 'archived')
                    or (data.get('state') in ('closed', 'ended')
                        and self.history_copy(cand) is not None)):
                cand['archived'] = True
            return cand
        if backend == 'opencode':
            record = next((s for s in self.sessions() if s.get('id') == sid), {})
            candidate = {'backend': backend, 'id': sid, 'title': record.get('title') or sid,
                         'created': _seconds((record.get('time') or {}).get('created'))}
            if not record and (copy := self.history_copy(candidate)):
                candidate.update(title=copy.get('title') or sid, created=copy.get('createdAt') or copy.get('created') or 0, archived=True)
            return candidate
        if backend == 'antigravity':
            cand = {'backend': 'antigravity', 'id': sid, 'title': sid, 'created': 0}
            if copy := self.history_copy(cand):
                cand.update(title=copy.get('title') or sid,
                            created=_seconds(copy.get('createdAt') or copy.get('created')),
                            archived=True)
            return cand
        record = self.host_record(sid)
        candidate = self._claude_candidate(sid, record)
        if not record and (copy := self.history_copy(candidate)):
            candidate.update(title=copy.get('title') or sid, created=copy.get('createdAt') or 0, archived=True)
        return candidate

    def history_copy(self, candidate):
        """An exact recorded session's existing History row, not an archive-wide ownership search."""
        key = candidate['backend'] + ':' + candidate['id']
        if key not in self._copies:
            self._copies[key] = None
            if self.archive:
                try:
                    page = self.archive.sessions(keys=[key])
                    self._copies[key] = next(
                        (r for r in page.get('claude', []) + page.get('opencode', []) + page.get('antigravity', [])
                         if (r.get('archived') or {}).get('key') == key),
                        None,
                    )
                except (OSError, RuntimeError, ValueError, ReaderError):
                    self.warnings.append('History copy unavailable for ' + candidate['id'])
        return self._copies[key]

    # @beacon[
    #   id=opc-pane@WriterSources.managers,
    #   slice_labels=opc-pane,opc-view,opc-room-api,
    #   kind=ast,
    #   comment=Find the Manager sessions whose exact Manager-Session number (and optional letter) matches a dock name: one narrow read-only Room.sessions(kind='manager', limit=200) page, more only while has_more, never the whole session inventory and never a Claude-host fallback; an unreadable Room answers no matches.,
    # ]
    def managers(self, name):
        matches = []
        token = MANAGER.search(name)
        wanted = (int(token[1]), token[2]) if token else None

        def same(title):
            m = MANAGER.search(title or '')
            return m and (int(m[1]), m[2]) == wanted

        items = []
        ok = False
        room = pane_room.open_room()
        try:
            if room is not None:
                cursor = None
                seen_cursors = set()
                while True:
                    ans = room.sessions(kind='manager', limit=200, cursor=cursor)
                    if not isinstance(ans, dict) or not ans.get('ok'):
                        ok = False
                        items = []
                        break
                    ok = True
                    items.extend(ans.get('items') or ())
                    if not ans.get('has_more'):
                        break
                    nxt = ans.get('next_cursor')
                    if not nxt or nxt in seen_cursors:
                        break
                    seen_cursors.add(nxt)
                    cursor = nxt
        finally:
            pane_room.close_room(room)
        if not ok:
            return []
        for item in items:
            if same(item.get('title')):
                sid = item['id']
                matches.append(self.candidate(item.get('backend') or _backend_of(sid), sid))
        matches.sort(key=lambda r: r['created'], reverse=True)
        return list({c['id']: c for c in matches}.values())

    def index(self, candidate):
        sid = candidate['id']
        if sid not in self._indexes:
            from opencode_conversation import OpenCodeConversation
            # One existing reader projection, fresh on this click; never a new persistent index.
            self._indexes[sid] = OpenCodeConversation()._refresh(sid)
        return self._indexes[sid]

    def writing(self, candidate, node):
        if candidate['backend'] != 'opencode' or candidate.get('archived'):
            return []  # host associations are not assumed; History only stores tool previews
        from opencode_programs import Unavailable

        def _native_writing():
            index = self.index(candidate)
            messages = [dict(m.data, sessionID=candidate['id']) for m in index.messages]
            writes = writing_call(messages, node, ((index.session.get('time') or {}).get('created') or 0) / 1000)
            # Use the conversation reader's own byte counts and timestamps, never a second size rule.
            facts = {c['star']['key']: c for r in index.rows for c in r.get('calls', []) if c.get('star')}
            for write in writes:
                call = facts.get(write['key'], {})
                write.update(time=call.get('time'), inputBytes=call.get('inputBytes'), outputBytes=call.get('outputBytes'))
                if call.get('time') is not None:
                    write['writtenAt'] = call['time']
            return sorted(writes, key=lambda w: w['writtenAt'], reverse=True)

        room = pane_room.open_room()
        try:
            if room is None:
                return _native_writing()
            items, ans = pane_room.drain_turns(
                room, candidate['id'], page_size=200, body=True, include_tool_bodies=True,
            )
        finally:
            pane_room.close_room(room)

        err = ans.get('error') if isinstance(ans, dict) and isinstance(ans.get('error'), dict) else None
        if err and err.get('code') == 'copy_unavailable':
            msg = err.get('message') or 'copy unavailable'
            self.warnings.append(f'copy_unavailable: {msg}')
            raise RuntimeError(f'copy_unavailable: {msg}')
        if pane_room.drain_ok(ans):
            messages = [
                {
                    'id': it['message_id'],
                    'sessionID': candidate['id'],
                    'type': it['role'],
                    'time': {'created': int(round((it.get('ts') or 0) * 1000))},
                    'content': list(it.get('tools') or ()),
                }
                for it in items
            ]
            writes = writing_call(messages, node, candidate.get('created') or 0)
            try:
                idx = self.index(candidate)
            except (OSError, Unavailable, ReaderError, ValueError, RuntimeError):
                idx = None
            if idx is not None:
                facts = {c['star']['key']: c for r in idx.rows for c in r.get('calls', []) if c.get('star')}
                for write in writes:
                    call = facts.get(write['key'], {})
                    write.update(time=call.get('time'), inputBytes=call.get('inputBytes'), outputBytes=call.get('outputBytes'))
                    if call.get('time') is not None:
                        write['writtenAt'] = call['time']
            return sorted(writes, key=lambda w: w['writtenAt'], reverse=True)
        code = (err.get('code') if err else None) or (
            'unknown_coverage' if isinstance(ans, dict) and ans.get('ok') else 'room_error'
        )
        msg = (err.get('message') if err else None) or 'Room turns unavailable'
        self.warnings.append(f'{code}: {msg}')
        if code in ('not_found', 'unknown_coverage'):
            try:
                return _native_writing()
            except (OSError, Unavailable, ReaderError, ValueError, RuntimeError):
                raise RuntimeError(f'{code}: {msg}') from None
        raise RuntimeError(f'{code}: {msg}')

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
            index = self.index(candidate)
            descriptor = {'backend': backend, 'id': sid, 'identity': 'opencode:' + sid}
            rows, epoch = index.rows, index.epoch
            if write:
                # locate_item remains the only key -> position rule. These are this
                # reader's freshly projected rows, not an archived/saved seq.
                located = locate_item(write['key'], backend, [sid],
                                      lambda *_: {'events': rows, 'fileEpoch': epoch, 'hasMore': False})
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
#   comment=Read-only View writer lookup over Room ownership (nearest recorded socket, then every cursor page of the program's Room tenures and Conductors, then structural Manager Dock; an unavailable Room is found=False with no root-YAML fallback) and complete Room.turns drains with optional native enrichment, explicit copy_unavailable and non-copy error disclosure, and read-only Antigravity live turn descriptors. A program's tenure chain resolves to its newest Conductor by rule; an ambiguous socket or Manager list waits for a candidate selection; recorded trimmed sessions use History.,
# ]
def resolve_writer(handle, client, sources=None, candidate_id=None, call_key=None):
    """List recorded owners and cheap writing evidence; open only one candidate or an explicit selection."""
    sources = sources or WriterSources()
    answer = {'schemaVersion': 1, 'handle': handle, 'found': False, 'via': None, 'owner': None,
              'candidates': [], 'chosen': None, 'turn': None, 'ambiguous': False, 'warnings': [],
              'sources': 'Workflowy ancestry and recorded seats or Conductors or Managers; live OpenCode and Claude host records; '
                         'History copies of recorded session ids. No archive-wide transcript search. '
                         'Archived nodes depend on the daemon returning their ancestry.',
              'omittedCandidates': 0, 'omittedCalls': 0}
    nodes = ancestor_nodes(client.call('node', 'ancestors', {'node_handle': handle, 'uuids': 'every-level'}))
    target, candidates, rule = nodes[0], [], 'newest seat on nearest recorded socket'
    for node in nodes:
        candidates = sources.seats(node)
        if candidates:
            answer.update(via='socket', owner=node)
            break
    if not candidates:
        for node in nodes:
            if not re.search(r'(?:^|\s)#prog-root(?:\s|$)', node['name']):
                continue
            room = pane_room.open_room()
            tenure_rows, conductor_sids = [], []
            try:
                if room is not None:
                    # Room pages newest-first at its default 20 rows: 24 tenures only reach their older
                    # rows through the cursor, so the drain keeps page_size at that default.
                    tenures, t_ans = pane_room.drain_tenures(room, node['handle'], page_size=20, index_only=True)
                    if pane_room.drain_ok(t_ans):
                        for t in tenures:
                            sid = t.get('session')
                            if (isinstance(sid, str)
                                    and sid.startswith(('cc-', 'ses_', 'agy-'))
                                    and sid not in ('cc-', 'ses_', 'agy-')):
                                tenure_rows.append((sid, t.get('started_at')))
                    if not tenure_rows:
                        prog_data, p_items, p_ans = pane_room.drain_program_sessions(
                            room, node['handle'], index_only=True,
                        )
                        if pane_room.drain_ok(p_ans):
                            seen = set()
                            for it in p_items:
                                if isinstance(it, dict) and (it.get('kind') == 'conductor' or it.get('role') == 'conductor'):
                                    sid = it.get('id')
                                    if (isinstance(sid, str)
                                            and sid.startswith(('cc-', 'ses_', 'agy-'))
                                            and sid not in ('cc-', 'ses_', 'agy-')
                                            and sid not in seen):
                                        seen.add(sid)
                                        conductor_sids.append(sid)
                            holder = prog_data.get('holder') if isinstance(prog_data, dict) else None
                            holder_sid = holder.get('session') if isinstance(holder, dict) else None
                            if (isinstance(holder_sid, str)
                                    and holder_sid.startswith(('cc-', 'ses_', 'agy-'))
                                    and holder_sid not in ('cc-', 'ses_', 'agy-')
                                    and holder_sid not in seen):
                                seen.add(holder_sid)
                                conductor_sids.append(holder_sid)
            finally:
                pane_room.close_room(room)
            for sid, since in tenure_rows:
                cand = dict(sources.candidate(_backend_of(sid), sid))
                if not cand.get('created') and since:
                    cand['created'] = _seconds(since)
                candidates.append(cand)
            if not candidates:
                for sid in conductor_sids:
                    candidates.append(sources.candidate(_backend_of(sid), sid))
            if candidates:
                candidates.sort(key=lambda r: r['created'], reverse=True)
                answer.update(via='program', owner=node)
                header = client.call('anchor', 'point.read', {'node_handle': target['uuid'], 'size_only': True})
                created = re.search(r'^created\s+(\d+(?:\.\d+)?)', header, re.M) if isinstance(header, str) else None
                eligible = [c for c in candidates if c['created'] and created and c['created'] <= float(created[1])]
                if eligible:
                    candidates = sorted(eligible, key=lambda r: r['created'], reverse=True) + [c for c in candidates if c not in eligible]
                    rule = 'newest Conductor created by the AP creation time'
                else:
                    rule = 'newest registered Conductor; creation-time attribution unavailable'
                break
    if not candidates:
        for node in nodes:
            if node['manager_dock']:
                candidates = sources.managers(node['name'])
                if candidates:
                    answer.update(via='manager', owner=node)
                    rule = 'newest genuine Manager with this exact Manager-Session number'
                    break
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
    # A program's tenure chain names one owning Conductor by rule (the newest the AP predates), so its
    # historical candidates never require a pick; a socket or Manager list still does.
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
