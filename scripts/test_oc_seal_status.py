"""Room-only status scan, cache-only root reads and fail-closed unsealed listing (tmp_path/injected only)."""
import asyncio
import json

import pytest

import oc_seal_status as st


class NodeCache:
    """Cache-only node.scry(depth=0) client over {handle: (name, note, parent_id, archived)}."""

    def __init__(self, nodes):
        self.nodes, self.calls = nodes, []

    async def call(self, family, verb, params):
        assert (family, verb) == ('node', 'scry')
        assert params['depth'] == 0 and params['size_limit'] == 1 and params['allow_anchor_dock'] is True
        handle = params['root_handle']
        self.calls.append(handle)
        if handle not in self.nodes:
            return json.dumps({'success': False, 'error': {'code': 'not_found',
                               'message': f'{handle} did not resolve in Workflowy'}})
        name, note, parent, archived = self.nodes[handle]
        body = {'success': True, 'root': {'id': handle, 'name': name, 'note': note, 'parent_id': parent}}
        if archived:
            body['archived'] = [{'handle': handle, 'uuid': handle,
                                 'archive_file': f'E:\\Library\\workflowy\\{handle}.json',
                                 'archive_root': handle}]
        return json.dumps(body)


class NodeCacheReply:
    """Direct reply/exception fake for read_root unit checks."""

    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.calls = reply, exc, []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if self.exc is not None:
            raise self.exc
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply)


class FakeRoom:
    """Read-only Room collaborator: paginated programs keyed by id plus unchanged-sealed filtering."""

    def __init__(self, programs):
        self.programs_rows = list(programs)
        self.calls = []

    def programs(self, *, limit=100, cursor=None, include_sealed=False, live=True, **kwargs):
        self.calls.append({'limit': limit, 'cursor': cursor, 'include_sealed': include_sealed, 'live': live})
        rows = [p for p in self.programs_rows if include_sealed or p.get('lifecycle') != 'sealed']
        start = int(cursor) if cursor else 0
        page = rows[start:start + limit]
        more = start + limit < len(rows)
        return {'ok': True, 'error': None, 'items': page, 'has_more': more,
                'next_cursor': str(start + limit) if more else None}


def test_classify_error_uses_typed_not_found_not_prose():
    from workflowy_invocation import WorkflowyToolError
    assert st.classify_error({'success': False, 'error': {'code': 'not_found', 'message': 'absent'}}) == 'unreadable'
    assert st.classify_error(WorkflowyToolError('x', error={'code': 'not_found', 'message': 'x'})) == 'unreadable'
    assert st.classify_error({'success': False, 'error': {'code': 'operation_failed',
                                                          'message': 'handle did not resolve'}}) == 'transient'
    assert st.classify_error('handle did not resolve') == 'transient'


def test_read_root_is_cache_only_scry_and_classifies_errors():
    from workflowy_invocation import WorkflowyToolError
    live = NodeCacheReply({'success': True,
                           'root': {'id': 'u1', 'name': 'N &amp; M', 'note': 'body', 'parent_id': 'p'}})
    got = asyncio.run(st.read_root(live, '[ap:LIVE01]'))
    assert live.calls == [('node', 'scry', {'root_handle': '[ap:LIVE01]', 'depth': 0,
                                            'size_limit': 1, 'allow_anchor_dock': True})]
    assert (got['archived'], got['error'], got['name'], got['note'], got['parent_id'], got['id']) == (
        False, None, 'N &amp; M', 'body', 'p', 'u1')
    assert st.unescape(got['name']) == 'N & M' and st.unescape(None) == ''

    not_found = asyncio.run(st.read_root(
        NodeCacheReply({'success': False, 'error': {'code': 'not_found', 'message': 'absent'}}), '[ap:GONE01]'))
    assert not_found['error'] == 'unreadable' and not_found['archived'] is None and not_found['detail']

    transient = asyncio.run(st.read_root(
        NodeCacheReply({'success': False, 'error': {'code': 'operation_failed', 'message': 'boom'}}), '[ap:X]'))
    assert transient['error'] == 'transient' and transient['archived'] is None

    raised_nf = asyncio.run(st.read_root(
        NodeCacheReply(exc=WorkflowyToolError('x', error={'code': 'not_found', 'message': 'x'})), '[ap:X]'))
    assert raised_nf['error'] == 'unreadable'
    raised_op = asyncio.run(st.read_root(NodeCacheReply(exc=RuntimeError('socket closed')), '[ap:X]'))
    assert raised_op['error'] == 'transient' and 'socket closed' in raised_op['detail']
    bad_json = asyncio.run(st.read_root(NodeCacheReply(reply='not json'), '[ap:X]'))
    assert bad_json['error'] == 'transient'


def test_scan_carries_room_fields_and_archived_flag():
    programs = {
        'DONE01': {'id': '[ap:DONE01]', 'title': 'Done one', 'lifecycle': 'sealed', 'kind': 'quick',
                   'paused_until': None, 'stance': None, 'shows': 'idle', 'lead': None,
                   'sealed_at': 80.0},
        'FULL01': {'id': '[ap:FULL01]', 'title': None, 'lifecycle': 'open', 'kind': 'full',
                   'paused_until': '2027-01-15T08:00:00Z', 'stance': 'hold', 'shows': 'paused',
                   'lead': 'ses_lead', 'sealed_at': None},
    }
    wf = NodeCache({'[ap:DONE01]': ('[ap:DONE01] ⚡ QUICK PROGRAM · Done one', '&quot;d&quot;', 'S1', True),
                    '[ap:FULL01]': ('[ap:FULL01] Program title', '', 'S1', False)})
    rows = {r['core']: r for r in asyncio.run(st.scan(['DONE01', 'FULL01', 'GONE01'], wf,
                                                       programs=programs, clock=lambda: 42.0))}
    done = rows['DONE01']
    assert (done['root'], done['title'], done['lifecycle'], done['kind'], done['sealed_at']) == (
        '[ap:DONE01]', 'Done one', 'sealed', 'quick', 80.0)
    assert done['archived'] is True and done['archive_file'].endswith('[ap:DONE01].json')
    assert done['archive_root'] == '[ap:DONE01]' and done['parent_id'] == 'S1' and done['as_of'] == 42.0
    full = rows['FULL01']
    assert (full['title'], full['paused_until'], full['stance'], full['shows'], full['lead']) == (
        'Program title', '2027-01-15T08:00:00Z', 'hold', 'paused', 'ses_lead')
    assert full['archived'] is False and full['error'] is None
    gone = rows['GONE01']
    assert gone['error'] == 'unreadable' and gone['archived'] is None and gone['title'] == 'GONE01'
    without_cache = asyncio.run(st.scan(['DONE01'], None, programs=programs, clock=lambda: 1.0))[0]
    assert without_cache['id'] is None and without_cache['archived'] is None and without_cache['parent_id'] is None


def test_sealed_now_reads_room_program_live_false_and_ignores_legacy_args():
    calls = []

    class Room:
        def program(self, handle, *, live=True, **kwargs):
            calls.append((handle, live))
            return {'ok': True, 'error': None, 'data': {'lifecycle': 'sealed', 'sealed_at': 123.0}}

    assert asyncio.run(st.sealed_now('AAA001', 'legacy note', None, room=Room())) == (
        'sealed', 'sealed at 123.0')
    assert calls == [('[ap:AAA001]', False)]

    class OpenRoom:
        def program(self, handle, *, live=True, **kwargs):
            return {'ok': True, 'error': None, 'data': {'lifecycle': 'open'}}

    assert asyncio.run(st.sealed_now('BBB001', room=OpenRoom())) == ('open', 'Room reads lifecycle open')

    class UnrecordedRoom:
        def program(self, handle, *, live=True, **kwargs):
            return {'ok': True, 'error': None, 'data': {'lifecycle': None}}

    state, detail = asyncio.run(st.sealed_now('CCC001', room=UnrecordedRoom()))
    assert state == 'unknown' and 'not recorded' in detail


@pytest.mark.parametrize('answer', [
    {'ok': False, 'error': {'code': 'unknown_coverage', 'message': 'Workflowy coverage is unreadable'}},
    {'ok': True, 'error': {'code': 'unknown_coverage', 'message': 'unreadable'}, 'data': None},
    {'ok': True, 'error': None, 'data': None},
    {'ok': True, 'error': None, 'data': 'not-a-dict'},
    {'ok': True, 'error': None, 'data': {'lifecycle': 'unexpected'}},
])
def test_sealed_now_rejects_each_unreadable_room_signal(answer):
    class Room:
        def program(self, handle, *, live=True, **kwargs):
            return answer

    state, detail = asyncio.run(st.sealed_now('PROG01', room=Room()))
    assert state == 'unknown'
    assert 'Room could not answer lifecycle' in detail or 'not recorded' in detail


def test_sealed_now_rejects_a_raising_room_and_non_dict_answer():
    class RaiseRoom:
        def program(self, handle, *, live=True, **kwargs):
            raise RuntimeError('The Room store is unreadable.')

    state, detail = asyncio.run(st.sealed_now('PROG01', room=RaiseRoom()))
    assert state == 'unknown' and 'unreadable' in detail

    class NonDictRoom:
        def program(self, handle, *, live=True, **kwargs):
            return 'bad reply'

    assert asyncio.run(st.sealed_now('PROG01', room=NonDictRoom()))[0] == 'unknown'


def test_sealed_now_opens_room_when_none_injected_and_closes_it(monkeypatch):
    from engine.room import Room
    from types import SimpleNamespace
    closed = []
    fake = SimpleNamespace(program=lambda handle, **kw: {'ok': True, 'error': None,
                                                         'data': {'lifecycle': 'open'}},
                           store=SimpleNamespace(close=lambda: closed.append(True)))
    monkeypatch.setattr(Room, 'open', classmethod(lambda cls: fake))
    assert asyncio.run(st.sealed_now('BBB001')) == ('open', 'Room reads lifecycle open')
    assert closed == [True]


def test_unsealed_listing_under_a_block_warns_about_the_seals_dock():
    programs = [
        {'id': '[ap:INSIDE]', 'title': 'Inside', 'lifecycle': 'open', 'kind': 'quick', 'shows': 'idle'},
        {'id': '[ap:OUTSDE]', 'title': 'Outside', 'lifecycle': 'open', 'kind': 'full', 'shows': 'idle'},
    ]
    wf = NodeCache({'[ap:INSIDE]': ('[ap:INSIDE] Inside', '', 'SESS250', True),
                    '[ap:OUTSDE]': ('[ap:OUTSDE] Outside', '', 'SESS300', False),
                    'SESS250': ('Manager-Session-250', '', 'BLOCK', False),
                    'SESS300': ('s', '', 'ROOT', False),
                    'BLOCK': ('Manager Sessions 200-299', '', 'ROOT', False),
                    'ROOT': ('r', '', None, False),
                    'DOCK': ('🔒 Seals of archived programs', '', 'BLOCK', False)})
    data = asyncio.run(st.unsealed(wf, ['BLOCK'], seals_dock='DOCK', room=FakeRoom(programs)))
    assert data['ok'] is True
    assert [r['core'] for r in data['programs']] == ['INSIDE']
    assert data['programs'][0]['archived'] is True and data['programs'][0]['shows'] == 'idle'
    assert any('Seals of archived programs' in w for w in data['warnings'])
    outside = asyncio.run(st.unsealed(wf, ['SESS300'], seals_dock='DOCK', room=FakeRoom(programs)))
    assert [r['core'] for r in outside['programs']] == ['OUTSDE']
    assert not outside['warnings']


def test_unsealed_walks_every_room_page_and_carries_room_fields():
    programs = []
    for n in range(106):
        programs.append({
            'id': f'[ap:P{n:05d}]', 'kind': 'quick', 'title': f'Program {n}',
            'lifecycle': 'sealed' if n == 105 else 'open',
            'paused_until': '2027-01-15T08:00:00Z' if n == 0 else None,
            'stance': 'hold' if n == 0 else None, 'stance_note': None, 'stance_until': None,
            'stance_at': None, 'stance_by': None, 'sealed_at': 80.0 if n == 105 else None,
            'lead': 'ses_lead' if n == 0 else None, 'shows': 'paused' if n == 0 else 'idle',
            'started_at': 1.0, 'started_by': 'ses_init', 'excluded_families': None,
            'pause_why': 'the trial' if n == 0 else None, 'pause_ref': None,
            'notes_ap': None, 'skyview': None, 'brief': None, 'project_map': None,
            'lead_state': None, 'lifecycle_not_recorded': False,
        })
    room = FakeRoom(programs)
    wf = NodeCache({f'[ap:P{n:05d}]': (f'Root {n}', '', None, False) for n in range(106)})
    answer = asyncio.run(st.unsealed(wf, room=room))
    rows = {r['core']: r for r in answer['programs']}
    assert len(rows) == 105 and 'P00105' not in rows
    assert len(room.calls) == 2
    assert all(call['limit'] == 100 and call['include_sealed'] is False and call['live'] is False
               for call in room.calls)
    assert room.calls[1]['cursor'] is not None
    assert rows['P00000']['paused_until'] == '2027-01-15T08:00:00Z'
    assert rows['P00000']['shows'] == 'paused' and rows['P00000']['lead'] == 'ses_lead'
    assert rows['P00000']['title'] == 'Program 0'
    assert len(wf.calls) == 105


def test_joined_unsealed_unreadable_room_preserves_the_failed_listing_envelope(tmp_path, monkeypatch):
    import io
    from contextlib import asynccontextmanager
    import oc_seal
    from engine.room import Room

    def unavailable(cls):
        raise OSError("The fixture Room store is unreadable.")
    monkeypatch.setattr(Room, "open", classmethod(unavailable))
    wf = NodeCache({})

    @asynccontextmanager
    async def connected():
        yield wf

    monkeypatch.setattr(oc_seal, "connected", connected)
    out = io.StringIO()
    assert asyncio.run(oc_seal.run_unsealed(oc_seal.parser().parse_args(["--unsealed", "--json"]), out)) == 1
    answer = json.loads(out.getvalue())
    assert answer["ok"] is False and answer["programs"] is None and answer["warnings"]
    assert wf.calls == [] and not list(tmp_path.iterdir())
