"""oc.sh html tests: live open/reuse/land acts, page checks, marked-lead conversion/sidecars,
SQLite-before-projection ordering, CAS version conflicts, MemoryWriter queuing, and CLI exit codes.

Private tmp_path SQLite stores and temporary nexus-data repositories only; zero live touches.
Deleted pre-D2 _exporter/probe/gather_words/CardsNotMigrated/#git--none/## Result scraping
coverage is retired here and explicitly asserted absent in scripts/test_oc_html_reports.py.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import shlex
import subprocess

import pytest

from engine.alloc import schema as alloc_schema
from engine.alloc.store import Allocator
from engine.operations import schema as operations_schema
from engine.prog.cards import CardsStore
from engine.prog.reports import ReportsStore
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import ProgConflict, Store
from engine.supervision import schema as supervision_schema
from memory import gitwriter
import oc_backend
import oc_client
import oc_export
import oc_export_layout as L
import oc_html as H
import oc_seal
import oc_seat
import oc_seat_posture
import phone_links_server
from oc_export_git import Repo
from program_cards import ProgramCards

T0 = 1795904842.0                       # 2026-11-28 22:27:22 UTC (17:27 Eastern)
ADDRESS = 'https://workstation1.tailnet42a.ts.net:8505/r/{}/'
PAGE = '<!doctype html><title>The design</title><h1>The design <code>[ap:{}]</code></h1>'


class Pages:
    """In-memory Workflowy collaborator implementing only live oc_html/oc_seal verbs."""

    def __init__(self):
        self.notes: dict[str, str] = {}
        self.names: dict[str, str] = {}
        self.parents: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict]] = []
        self.minted = 0
        self.refuse_handles: dict[str, str] = {}

    async def call(self, family, verb, params):
        self.calls.append((family, verb, deepcopy(params)))
        assert verb not in ('ancestors', 'scry', 'export'), f'retired tree-scan verb called: {family}.{verb}'
        if (family, verb) == ('anchor', 'point.capture'):
            assert 'record_kind' not in params and params['ap_id'] == 'auto'
            self.minted += 1
            ap = f'[ap:RPT{self.minted:03d}]'
            self.parents[ap] = params['parent_handle']
            self.names[ap] = params['name']
            self.notes[ap] = params.get('content') or ''
            return json.dumps({'success': True, 'detail': {'ap_id': ap}})
        handle = params['node_handle']
        if (family, verb) == ('node', 'read'):
            if handle not in self.notes:
                return json.dumps({'success': False, 'error': {'code': 'not_found', 'message': f'{handle} missing'}})
            return f"[name: not editable] {self.names.get(handle, handle)}\n\n{self.notes[handle]}"
        if (family, verb) == ('node', 'edit'):
            if handle in self.refuse_handles:
                code = self.refuse_handles[handle]
                return json.dumps({'success': False, 'error': {'code': code, 'message': f'{code}: {handle}'}})
            if 'note' in params:
                self.notes[handle] = params['note']
                return json.dumps({'success': True})
            search, replace = params['note_search'], params['note_replace']
            matched = search in self.notes[handle]
            if matched:
                self.notes[handle] = self.notes[handle].replace(search, replace, 1)
            return json.dumps({'success': True, 'edit_results': [{'matched': matched}]})
        if (family, verb) == ('node', 'append_note'):
            if handle in self.refuse_handles:
                code = self.refuse_handles[handle]
                return json.dumps({'success': False, 'error': {'code': code, 'message': f'{code}: {handle}'}})
            self.notes[handle] += params.get('separator', '\n') + params['text']
            return json.dumps({'success': True})
        raise AssertionError((family, verb, params))

    def writes(self, handle=None):
        return [
            p for f, v, p in self.calls
            if (f, v) in (('node', 'edit'), ('node', 'append_note'), ('anchor', 'point.capture'))
            and (handle is None or handle in (p.get('node_handle'), p.get('parent_handle')))
        ]


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = Repo(tmp_path / 'nexus-data')
    repo.init()
    for key, value in (('user.name', 'HTML test'), ('user.email', 'html-test@example.invalid')):
        subprocess.run(['git', '-C', str(repo.path), 'config', key, value], check=True)
    settings = tmp_path / 'export.json'
    settings.write_text(json.dumps({'repository': str(repo.path)}), encoding='utf-8')
    monkeypatch.setenv('OC_EXPORT_SETTINGS', str(settings))
    monkeypatch.setattr(oc_export, 'load_settings', lambda *_a, **_kw: oc_export.Settings(repository=repo.path, configured=True))
    monkeypatch.setattr(phone_links_server, 'LIVE_REMOTE_CONFIG', tmp_path / 'no-live-copy.json')
    monkeypatch.setattr(phone_links_server, 'address', lambda ident: ADDRESS.format(ident))

    engine_dir = tmp_path / 'engine'
    engine_dir.mkdir()
    monkeypatch.setenv('OC_ENGINE_DIR', str(engine_dir))
    store = Store.open(engine_dir / 'engine.sqlite3', create=True)
    state_schema.ensure(store)
    CardsStore(store)
    ReportsStore(store)
    with store.write('state') as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle, export_opt_out) "
            "VALUES ('[ap:PROGAA]', 'quick', 'A scratch program', ?, 'open', 0)",
            (T0,),
        )
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle, export_opt_out) "
            "VALUES ('[ap:OTHER1]', 'full', 'Another', ?, 'open', 0)",
            (T0,),
        )
        for sid in ('ses_taker', 'ses_writer', 'ses_second', 'ses_third', 'ses_fourth'):
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
                "VALUES (?, 'opencode', 'worker', 0, 0, 0)",
                (sid,),
            )
        tx.execute(
            "INSERT INTO sessions(id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_primary', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
        )
    prim_env = {'OPENCODE_SESSION_ID': 'ses_primary'}
    CardsStore(store).upsert_card('[ap:PROGAA]', caller='ses_primary', env=prim_env, card_ap='[ap:CARD01]', purpose_text='A scratch program.')
    CardsStore(store).upsert_card('[ap:OTHER1]', caller='ses_primary', env=prim_env, card_ap='[ap:CARD02]', purpose_text='Another.')

    pages = Pages()
    pages.notes['[ap:HUMAN1]'] = 'What changed, in plain words.\n\nFull record → [ap:SUBJ01]'
    pages.notes['[ap:CARD01]'] = ''
    pages.notes['[ap:CARD02]'] = ''
    clock = {'now': T0 + 100}
    state_dir = tmp_path / 'memory-state'
    try:
        yield {
            'store': store,
            'pages': pages,
            'repo': repo,
            'state_dir': state_dir,
            'clock': clock,
            'created_at': T0 + 100,
        }
    finally:
        store.close()


_UNSET = object()


def opened(world, *, about='[ap:SUBJ01]', name='The design', trigger='stop', brief='What the page is about.',
           program='[ap:PROGAA]', kind=_UNSET, by='ses_taker', **kw):
    if kind is _UNSET:
        eff_kind = None if kw.get('reuse') is not None else ('program' if program is not None else 'standalone')
    else:
        eff_kind = kind
    return run(H.open_report(
        world['pages'], about=about, name=name, trigger=trigger, brief=brief, kind=eff_kind,
        program=program, by=by, clock=lambda: world['clock']['now'], store=world['store'],
        repo=world['repo'], **kw))


def landed(world, ident='RPT001', by='ses_writer', **kw):
    kw.setdefault('state_dir', world['state_dir'])
    return run(H.land_report(
        world['pages'], f'[ap:{ident}]', by=by, clock=lambda: world['clock']['now'],
        store=world['store'], repo=world['repo'], **kw))


def folder(world, ident='RPT001'):
    return oc_export.artifact_dir(world['repo'].path, ident)


def note(world, handle):
    return world['pages'].notes[handle]


def report_row(world, ident='RPT001'):
    return ReportsStore.get_report(world['store'], f'[ap:{ident}]')


def write_page(world, ident='RPT001', text=None):
    (folder(world, ident) / 'index.html').write_text(text if text is not None else PAGE.format(ident), encoding='utf-8')


def prepare_lead(world, body='<p>A <b>plain</b> explanation 💡.</p>'):
    opened(world)
    write_page(world, text=PAGE.format('RPT001') + f'<section id="lead">{body}</section>')
    return folder(world) / 'lead.json'


def folder_bytes(path):
    return {file.relative_to(path).as_posix(): file.read_bytes() for file in path.rglob('*') if file.is_file()}


# ----------------------------------------------------------------------------- open & reuse

PROSE_WRITERS_RUNGS = [
    {'tier': 'preferred', 'ordinal': 0, 'agent': 'opus55-max'},
    {'tier': 'preferred', 'ordinal': 1, 'agent': 'opus55-xhigh'},
    {'tier': 'acceptable', 'ordinal': 0, 'agent': 'neon-xhigh'},
    {'tier': 'acceptable', 'ordinal': 1, 'agent': 'grok47sub-xhigh'},
    {'tier': 'acceptable', 'ordinal': 2, 'agent': 'kimi31-max'},
    {'tier': 'last_resort', 'ordinal': 0, 'agent': 'sol61-xhigh'},
]


def _prepare_seat_store(store, *, seed_prose_writers=True):
    supervision_schema.ensure(store)
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    refusals_schema.ensure(store)
    with store.write('state') as tx:
        tx.execute("UPDATE programs SET excluded_families = '[]' WHERE id = '[ap:PROGAA]'")
        tx.execute(
            "INSERT OR IGNORE INTO sessions "
            "(id, engine, program, role, seat, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_primary', 'opencode', NULL, 'manager', 'role:primary', 1, 0, 0)"
        )
    alloc = Allocator(store)
    if seed_prose_writers:
        alloc.create_ladder(
            row={
                'ladder_id': 'global:*:prose_writers',
                'scope_kind': 'global',
                'scope_key': '*',
                'ladder_name': 'prose_writers',
                'roles_json': [],
                'enabled': 1,
                'pinned': 0,
            },
            rungs=PROSE_WRITERS_RUNGS,
            caller='ses_primary',
            env={},
        )
    return alloc


class _FakeEngineHost:
    """Stub ONLY external Claude/Antigravity host RPC transport; record sessions in real Store."""

    def __init__(self, store, *, refuse_by_verb=None, tag=''):
        self.store = store
        self.refuse_by_verb = dict(refuse_by_verb or {})
        self.tag = f'{tag}-' if tag else ''
        self.calls: list[tuple[str, dict]] = []
        self._seq = 0

    def call(self, verb, **params):
        self.calls.append((verb, deepcopy(params)))
        op = params.get('operation')
        key = f'{verb}({op})' if op else verb
        if key in self.refuse_by_verb:
            code, msg = self.refuse_by_verb[key]
            raise oc_backend.SeatError(f'❌ {code}: {msg}', oc_backend.EXIT_ERROR, code=code)
        self._seq += 1
        engine = 'antigravity' if verb == 'antigravity' else 'claude'
        prefix = 'agy' if engine == 'antigravity' else 'cc'
        sid = f'{prefix}-report-{self.tag}{self._seq}'
        start_args = params.get('start_args') or {}
        row_val = start_args.get('row') if engine == 'claude' else None
        pool_val = 'neon' if engine == 'antigravity' else 'claude'
        excl = params.get('excluded_families')
        with self.store.write('state') as tx:
            tx.execute(
                "INSERT INTO sessions "
                "(id, engine, program, program_kind, socket, parent, role, requested_model, "
                " requested_ladder, requested_rung, effort, row, pool, holds_seat, covered_seq, "
                " close_on_done, excluded_families) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)",
                (
                    sid,
                    engine,
                    params.get('program'),
                    params.get('program_kind'),
                    params.get('socket_handle'),
                    params.get('parent'),
                    params.get('role'),
                    params.get('model'),
                    params.get('requested_ladder'),
                    params.get('requested_rung'),
                    params.get('effort'),
                    row_val,
                    pool_val,
                    params.get('close_on_done', 1),
                    json.dumps(excl) if excl is not None else None,
                ),
            )
        return {'session': sid}


def _set_program_policy(store, program, *, closed_families, version=1):
    with store.write('alloc') as tx:
        tx.execute(
            "INSERT INTO alloc_program_policy "
            "(program, state, closed_families, role_seats, line_summary, lines_cap, updated_by, updated_at, version) "
            "VALUES (?, 'active', ?, '{}', '', NULL, 'ses_primary', ?, ?) "
            "ON CONFLICT(program) DO UPDATE SET closed_families = excluded.closed_families, "
            "version = excluded.version, updated_at = excluded.updated_at",
            (program, json.dumps(list(closed_families)), T0 + 100 + version, version),
        )


def test_open_on_a_live_home_makes_the_page_its_folder_and_the_card_line(world):
    lines = opened(world, human=['[ap:HUMAN1]'])
    expected_rel = 'reports/programs/PROGAA--a-scratch-program/202611/RPT001'
    assert lines == [
        '🖼️ report [ap:RPT001] · The design · being written',
        f"folder   {world['repo'].path / expected_rel}",
        f"address  {ADDRESS.format('RPT001')}",
        f'start    bash {H.stable_entry("scripts/oc_seat.sh", origin=H.__file__)} quick --ladder prose_writers '
        '--socket [ap:RPT001] --key html-report:RPT001:brief:1 --program [ap:PROGAA] --no-map --row RESEARCH.explain --no-wait',
        f'land     bash {H.stable_entry("scripts/oc.sh", origin=H.__file__)} html land "[ap:RPT001]"',
    ]
    pages = world['pages']
    assert pages.parents['[ap:RPT001]'] == '[ap:PROGAA]'
    assert pages.names['[ap:RPT001]'] == '🖼️ HTML report · The design'
    head, rest = note(world, '[ap:RPT001]').split('\n\n', 1)
    assert head.split('\n') == [
        '**HTML report** · being written since 2026-11-28 17:29 · opened by ses_taker · trigger: stop',
        'About → [ap:SUBJ01]',
        'Home → [ap:PROGAA]',
        'For the human → [ap:HUMAN1]',
        f"Address → {ADDRESS.format('RPT001')}",
        f'File → {expected_rel}/index.html, in nexus-data',
        H.FOR_AGENT.format(id='RPT001', address=ADDRESS.format('RPT001')),
    ]
    assert rest.startswith('## Brief\n\nWhat the page is about.\n\n## How this page is written and landed\n\n')
    assert 'oc.sh ask "[ap:PROGAA]"' in rest
    assert 'oc.sh html land "[ap:RPT001]"' in rest
    assert (world['repo'].path / expected_rel).is_dir()
    assert report_row(world)['created_at'] == world['created_at']
    assert 'The design' in pages.notes['[ap:CARD01]']


@pytest.mark.parametrize('update', [False, True])
def test_report_start_receipt_and_printed_command_match_open_and_reuse(world, update):
    if update:
        opened(world)
    receipt = {}
    lines = opened(world, reuse='[ap:RPT001]' if update else None, receipt_out=receipt)
    argv = receipt['report']['start']
    start_line = next(line for line in lines if line.startswith('start    '))
    assert start_line == 'start    ' + ' '.join(argv)
    assert '--model' not in argv and '--variant' not in argv
    assert '--agent' not in argv and '--kind' not in argv
    assert '--ladder' in argv and argv[argv.index('--ladder') + 1] == 'prose_writers'
    assert '--socket' in argv and '[ap:RPT001]' in argv
    assert '--key' in argv and argv[argv.index('--key') + 1] == f"html-report:RPT001:brief:{2 if update else 1}"
    assert '--program' in argv and '[ap:PROGAA]' in argv
    assert '--no-map' in argv and '--row' in argv and 'RESEARCH.explain' in argv and '--no-wait' in argv
    assert receipt['root'] == '[ap:PROGAA]'
    assert receipt['socket'] == '[ap:RPT001]'


def test_open_report_emits_prose_writers_ladder_and_deletes_writer_agent(world):
    assert not hasattr(H, 'WRITER_AGENT')
    assert H.WRITER_LADDER == 'prose_writers'
    source_text = Path(H.__file__).read_text(encoding='utf-8')
    for forbidden in ('WRITER_AGENT', 'quick-sol61', 'quick-opus55', 'oc_seat_posture', 'allocator_ladders'):
        assert forbidden not in source_text, f'forbidden token {forbidden!r} still present in {H.__file__}'

    # Homed fresh, homed --reuse, and home-free all emit --ladder prose_writers without --agent/--kind.
    receipt_fresh = {}
    lines_fresh = opened(world, program='[ap:PROGAA]', receipt_out=receipt_fresh)
    receipt_reuse = {}
    lines_reuse = opened(world, program='[ap:PROGAA]', reuse='[ap:RPT001]', receipt_out=receipt_reuse)
    receipt_free = {}
    lines_free = opened(world, about='[ap:LOOSE1]', program=None, under='[ap:ELSEAA]', trigger='request', receipt_out=receipt_free)

    for lines, receipt, expected_socket, expect_homed in (
        (lines_fresh, receipt_fresh, '[ap:RPT001]', True),
        (lines_reuse, receipt_reuse, '[ap:RPT001]', True),
        (lines_free, receipt_free, '[ap:RPT002]', False),
    ):
        start_line = next(line for line in lines if line.startswith('start    '))
        argv = receipt['report']['start']
        assert shlex.split(start_line.removeprefix('start    ')) == argv
        assert '--agent' not in argv and '--kind' not in argv
        assert '--ladder' in argv and argv[argv.index('--ladder') + 1] == 'prose_writers'
        assert argv[argv.index('--socket') + 1] == expected_socket
        assert argv[argv.index('--row') + 1] == 'RESEARCH.explain'
        assert '--no-wait' in argv
        if expect_homed:
            assert '--program' in argv and argv[argv.index('--program') + 1] == '[ap:PROGAA]'
            assert '--no-map' in argv
        else:
            assert '--program' not in argv and '--no-map' not in argv


@pytest.mark.parametrize(
    'program,under,reuse,expected_program_kind,expected_no_map',
    [
        pytest.param('[ap:PROGAA]', None, False, 'program', True, id='homed_fresh'),
        pytest.param('[ap:PROGAA]', None, True, 'program', True, id='homed_reuse'),
        pytest.param(None, '[ap:ELSEAA]', False, 'freestanding', False, id='home_free'),
    ],
)
def test_emitted_start_command_parses_and_launches_through_real_oc_seat(
    world, monkeypatch, program, under, reuse, expected_program_kind, expected_no_map
):
    store = world['store']
    _prepare_seat_store(store, seed_prose_writers=True)

    if reuse:
        opened(world, program=program, under=under, trigger='request' if program is None else 'stop')

    receipt = {}
    lines = opened(
        world,
        program=program,
        under=under,
        trigger='request' if program is None else 'stop',
        reuse='[ap:RPT001]' if reuse else None,
        receipt_out=receipt,
    )
    start_line = next(line for line in lines if line.startswith('start    '))
    receipt_argv = receipt['report']['start']
    printed_argv = shlex.split(start_line.removeprefix('start    '))

    # Receipt tokens and printed tokens must be identical and invoke oc_seat.sh quick.
    assert printed_argv == receipt_argv
    assert receipt_argv[:3] == ['bash', str(H.stable_entry('scripts/oc_seat.sh', origin=H.__file__)), 'quick']

    # Real oc_seat parser check: fails red with SystemExit(2) on retired --kind tokens.
    parser = oc_seat.build_parser()
    parsed_receipt = parser.parse_args(receipt_argv[2:])
    parsed_printed = parser.parse_args(printed_argv[2:])
    assert vars(parsed_receipt) == vars(parsed_printed)
    assert '--kind' not in receipt_argv and '--kind' not in start_line
    assert '--agent' not in receipt_argv and '--agent' not in start_line
    assert parsed_printed.cmd == 'quick'
    assert parsed_printed.agent is None
    assert parsed_printed.ladder == 'prose_writers'
    assert parsed_printed.socket == '[ap:RPT001]'
    assert parsed_printed.row == 'RESEARCH.explain'
    assert parsed_printed.no_wait is True
    assert parsed_printed.program == program
    assert parsed_printed.no_map is expected_no_map

    # Real oc_seat.cmd_quick -> choose_seat -> Store/Room contract;
    # stub only external engine transport (host RPC and OpenCode HTTP).
    created_calls = []

    def fake_create_session(**kw):
        created_calls.append(kw)
        return {'id': 'ses_report_worker'}

    monkeypatch.setattr(oc_client, 'oc_create_session', fake_create_session)
    fake_host = _FakeEngineHost(store)
    room = Room.over(store)
    seat_receipt = {}
    rc = oc_seat.cmd_quick(
        parsed_printed,
        store=store,
        room=room,
        host=fake_host,
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt,
    )
    assert rc == 0
    assert created_calls == []
    assert len(fake_host.calls) == 1
    verb, rpc_params = fake_host.calls[0]
    assert verb == 'launch'
    assert rpc_params['model'] == 'anthropic/claude-opus-5-5'
    assert rpc_params['effort'] == 'max'
    assert rpc_params['start_args']['agent'] == 'quick-opus55-max'
    assert rpc_params['start_args']['row'] == 'RESEARCH.explain'
    assert rpc_params['requested_ladder'] == 'global:*:prose_writers'
    assert rpc_params['requested_rung'] == 'preferred:0'
    assert seat_receipt['session'] == 'cc-report-1'
    assert seat_receipt['socket'] == '[ap:RPT001]'
    assert seat_receipt['agent'] == 'quick-opus55-max'
    assert seat_receipt['root'] == program
    assert seat_receipt['allocation'] == 'created'

    sess_ans = room.session('cc-report-1', live=False)
    assert sess_ans['ok'] is True
    sess = sess_ans['data']
    assert sess['role'] == 'worker'
    assert sess['engine'] == 'claude'
    assert sess['program'] == program
    assert sess['program_kind'] == expected_program_kind
    assert sess['socket'] == '[ap:RPT001]'
    assert sess['parent'] == 'ses_taker'
    assert sess['requested_model'] == 'anthropic/claude-opus-5-5'
    assert sess['requested_ladder'] == 'global:*:prose_writers'
    assert sess['requested_rung'] == 'preferred:0'
    assert sess['row'] == 'RESEARCH.explain'
    assert sess['close_on_done'] is True
    assert store.read('SELECT close_on_done FROM sessions WHERE id = ?', ('cc-report-1',))[0][0] == 1

    m1_key = f"html-report:RPT001:brief:{2 if reuse else 1}"
    m1_ans = room.message_by_key(m1_key)
    assert m1_ans['ok'] is True
    assert m1_ans['data']['to'] == 'cc-report-1'
    assert m1_ans['data']['record'] == '[ap:RPT001]'


def test_emitted_start_walks_real_prose_writers_ladder_across_closures_exclusions_and_refusals(
    world, monkeypatch, capsys
):
    store = world['store']
    alloc = _prepare_seat_store(store, seed_prose_writers=True)
    room = Room.over(store)
    parser = oc_seat.build_parser()

    oc_calls: list[dict] = []
    oc_seq = {'n': 0}

    def fake_create_session(**kw):
        oc_calls.append(deepcopy(kw))
        oc_seq['n'] += 1
        return {'id': f"ses_oc_report_{oc_seq['n']}"}

    monkeypatch.setattr(oc_client, 'oc_create_session', fake_create_session)
    monkeypatch.setattr(oc_client, 'oc_put_instruction_entry', lambda *args, **kwargs: (204, None))

    def _open_and_parse(*, program='[ap:PROGAA]', under=None, extra_args=()):
        receipt = {}
        lines = opened(
            world,
            about='[ap:SUBJ01]' if program else '[ap:LOOSE1]',
            program=program,
            under=under,
            trigger='stop' if program else 'request',
            receipt_out=receipt,
        )
        start_line = next(line for line in lines if line.startswith('start    '))
        argv = receipt['report']['start']
        assert shlex.split(start_line.removeprefix('start    ')) == argv
        assert '--agent' not in argv and '--kind' not in argv
        parsed = parser.parse_args(argv[2:] + list(extra_args))
        return parsed, receipt['socket']

    # (a) closed_families=['claude'], Neon open -> antigravity quick-neon-xhigh (acceptable:0), NOT GPT Sol.
    _set_program_policy(store, '[ap:PROGAA]', closed_families=['claude'], version=1)
    host_a = _FakeEngineHost(store)
    parsed_a, sock_a = _open_and_parse()
    seat_receipt_a = {}
    rc_a = oc_seat.cmd_quick(
        parsed_a,
        store=store,
        room=room,
        host=host_a,
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_a,
    )
    assert rc_a == 0
    assert oc_calls == []
    assert len(host_a.calls) == 1
    verb_a, params_a = host_a.calls[0]
    assert verb_a == 'antigravity' and params_a['operation'] == 'launch'
    assert params_a['model'] == 'antigravity/gemini-4-neon'
    assert params_a['effort'] == 'xhigh'
    assert params_a['start_args']['agent'] == 'quick-neon-xhigh'
    assert params_a['requested_ladder'] == 'global:*:prose_writers'
    assert params_a['requested_rung'] == 'acceptable:0'
    assert seat_receipt_a['agent'] == 'quick-neon-xhigh'
    sess_a = room.session(seat_receipt_a['session'], live=False)['data']
    assert sess_a['engine'] == 'antigravity'
    assert sess_a['requested_ladder'] == 'global:*:prose_writers'
    assert sess_a['requested_rung'] == 'acceptable:0'
    assert sess_a['socket'] == sock_a
    capsys.readouterr()

    # (b) closed_families=['claude'], neon_gate closed -> walks acceptable:0 -> acceptable:1 (quick-grok47sub-xhigh).
    host_b = _FakeEngineHost(
        store,
        refuse_by_verb={'antigravity(launch)': ('neon_gate_closed', 'Neon gate closed for switch')},
    )
    parsed_b, sock_b = _open_and_parse()
    seat_receipt_b = {}
    rc_b = oc_seat.cmd_quick(
        parsed_b,
        store=store,
        room=room,
        host=host_b,
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_b,
    )
    assert rc_b == 0
    assert len(host_b.calls) == 1 and host_b.calls[0][0] == 'antigravity'
    assert len(oc_calls) == 1
    assert oc_calls[-1]['agent'] == 'quick-grok47sub-xhigh'
    assert oc_calls[-1]['model'] == {'providerID': 'xai', 'id': 'grok-4.7', 'variant': 'xhigh'}
    assert seat_receipt_b['agent'] == 'quick-grok47sub-xhigh'
    sess_b = room.session(seat_receipt_b['session'], live=False)['data']
    assert sess_b['engine'] == 'opencode'
    assert sess_b['requested_model'] == 'xai/grok-4.7'
    assert sess_b['requested_ladder'] == 'global:*:prose_writers'
    assert sess_b['requested_rung'] == 'acceptable:1'
    assert sess_b['socket'] == sock_b
    err_b = capsys.readouterr().err
    assert 'neon_gate_closed' in err_b and 'passed over' in err_b

    # (c) closed_families=['claude', 'neon', 'grok'], excluded_families=[] -> acceptable:2 quick-kimi31-max (NOT bare kimi31-max).
    _set_program_policy(store, '[ap:PROGAA]', closed_families=['claude', 'neon', 'grok'], version=2)
    host_c = _FakeEngineHost(store)
    parsed_c, _sock_c = _open_and_parse()
    seat_receipt_c = {}
    rc_c = oc_seat.cmd_quick(
        parsed_c,
        store=store,
        room=room,
        host=host_c,
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_c,
    )
    assert rc_c == 0
    assert host_c.calls == []
    assert oc_calls[-1]['agent'] == 'quick-kimi31-max'
    assert oc_calls[-1]['model'] == {'providerID': 'kimi-code-plan-global', 'id': 'k3.1-pro', 'variant': 'max'}
    assert seat_receipt_c['agent'] == 'quick-kimi31-max'
    sess_c = room.session(seat_receipt_c['session'], live=False)['data']
    assert sess_c['requested_ladder'] == 'global:*:prose_writers'
    assert sess_c['requested_rung'] == 'acceptable:2'
    capsys.readouterr()

    # (c2) Kimi at pool_at_limit (4 open opencode kimi sessions) -> pre-create F3 refuses and walks to last_resort:0 quick-sol61-xhigh.
    with store.write('state') as tx:
        for i in range(1, 5):
            # [ap:40QKKD] rev 5 §2.1/§2.2: a busy row is live_state='running'; the F3 pool gate counts Room.running_sessions
            # (sessions_open_pool_idx predicates live_state = 'running', not the retired close_requested_at IS NULL).
            tx.execute(
                "INSERT INTO sessions (id, engine, role, pool, holds_seat, covered_seq, close_on_done, live_state) "
                "VALUES (?, 'opencode', 'worker', 'kimi', 0, 0, 1, 'running')",
                (f'ses_kimi_busy_{i}',),
            )
    oc_before_c2 = len(oc_calls)
    parsed_c2, _sock_c2 = _open_and_parse()
    seat_receipt_c2 = {}
    rc_c2 = oc_seat.cmd_quick(
        parsed_c2,
        store=store,
        room=room,
        host=_FakeEngineHost(store),
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_c2,
    )
    assert rc_c2 == 0
    # Exactly one oc_create_session call (Kimi rejected pre-create before oc_create_session).
    assert len(oc_calls) == oc_before_c2 + 1
    assert oc_calls[-1]['agent'] == 'quick-sol61-xhigh'
    assert oc_calls[-1]['model'] == {'providerID': 'openai', 'id': 'gpt-6.1-sol', 'variant': 'xhigh'}
    sess_c2 = room.session(seat_receipt_c2['session'], live=False)['data']
    assert sess_c2['requested_ladder'] == 'global:*:prose_writers'
    assert sess_c2['requested_rung'] == 'last_resort:0'
    assert 'pool_at_limit' in capsys.readouterr().err
    with store.write('state') as tx:
        tx.execute("DELETE FROM sessions WHERE id LIKE 'ses_kimi_busy_%'")

    # (d) closed_families=['claude', 'neon', 'grok'], excluded_families=['rule:no_chinese'] -> skips kimi31-max, picks last_resort:0 quick-sol61-xhigh.
    with store.write('state') as tx:
        tx.execute("UPDATE programs SET excluded_families = ? WHERE id = '[ap:PROGAA]'", (json.dumps(['rule:no_chinese']),))
    parsed_d, _sock_d = _open_and_parse()
    seat_receipt_d = {}
    rc_d = oc_seat.cmd_quick(
        parsed_d,
        store=store,
        room=room,
        host=_FakeEngineHost(store),
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_d,
    )
    assert rc_d == 0
    assert oc_calls[-1]['agent'] == 'quick-sol61-xhigh'
    assert oc_calls[-1]['model'] == {'providerID': 'openai', 'id': 'gpt-6.1-sol', 'variant': 'xhigh'}
    assert seat_receipt_d['agent'] == 'quick-sol61-xhigh'
    sess_d = room.session(seat_receipt_d['session'], live=False)['data']
    assert sess_d['requested_ladder'] == 'global:*:prose_writers'
    assert sess_d['requested_rung'] == 'last_resort:0'
    err_d = capsys.readouterr().err
    assert 'excluded_family' in err_d and 'kimi' in err_d

    # (e) All families closed -> SeatChoiceError(code='ladder_exhausted'), zero sessions/messages created, refusal row recorded.
    _set_program_policy(store, '[ap:PROGAA]', closed_families=['claude', 'neon', 'grok', 'kimi', 'chatgpt'], version=3)
    sessions_before = store.read('SELECT COUNT(*) FROM sessions')[0][0]
    messages_before = store.read('SELECT COUNT(*) FROM messages')[0][0]
    parsed_e, _sock_e = _open_and_parse()
    with pytest.raises(oc_seat_posture.SeatChoiceError) as exc_e:
        oc_seat.cmd_quick(
            parsed_e,
            store=store,
            room=room,
            host=_FakeEngineHost(store),
            env={'OPENCODE_SESSION_ID': 'ses_taker'},
        )
    assert exc_e.value.code == 'ladder_exhausted'
    assert store.read('SELECT COUNT(*) FROM sessions')[0][0] == sessions_before
    assert store.read('SELECT COUNT(*) FROM messages')[0][0] == messages_before
    refusal_rows = store.read(
        "SELECT act, code, program FROM refusals_events WHERE act = 'start' AND code = 'ladder_exhausted'"
    )
    assert refusal_rows and tuple(refusal_rows[-1]) == ('start', 'ladder_exhausted', '[ap:PROGAA]')
    assert 'pool_closed' in capsys.readouterr().err

    # (f) Home-free (program=None, under='[ap:ELSEAA]') -> preferred:0 quick-opus55-max, program_kind='freestanding'.
    host_f = _FakeEngineHost(store, tag='f')
    parsed_f, sock_f = _open_and_parse(program=None, under='[ap:ELSEAA]')
    assert parsed_f.program is None and parsed_f.no_map is False
    seat_receipt_f = {}
    rc_f = oc_seat.cmd_quick(
        parsed_f,
        store=store,
        room=room,
        host=host_f,
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_f,
    )
    assert rc_f == 0
    assert len(host_f.calls) == 1 and host_f.calls[0][0] == 'launch'
    assert host_f.calls[0][1]['start_args']['agent'] == 'quick-opus55-max'
    assert seat_receipt_f['agent'] == 'quick-opus55-max'
    sess_f = room.session(seat_receipt_f['session'], live=False)['data']
    assert sess_f['program'] is None
    assert sess_f['program_kind'] == 'freestanding'
    assert sess_f['requested_ladder'] == 'global:*:prose_writers'
    assert sess_f['requested_rung'] == 'preferred:0'
    assert sess_f['socket'] == sock_f
    capsys.readouterr()

    # (g) R14 program-scoped override program:[ap:PROGAA]:prose_writers beats global:*:prose_writers.
    with store.write('state') as tx:
        tx.execute("UPDATE programs SET excluded_families = '[]' WHERE id = '[ap:PROGAA]'")
    _set_program_policy(store, '[ap:PROGAA]', closed_families=[], version=4)
    alloc.create_ladder(
        row={
            'ladder_id': 'program:[ap:PROGAA]:prose_writers',
            'scope_kind': 'program',
            'scope_key': '[ap:PROGAA]',
            'ladder_name': 'prose_writers',
            'roles_json': [],
            'enabled': 1,
            'pinned': 0,
        },
        rungs=[{'tier': 'preferred', 'ordinal': 0, 'agent': 'opus55-xhigh'}],
        caller='ses_primary',
        env={},
    )
    host_g = _FakeEngineHost(store, tag='g')
    parsed_g, _sock_g = _open_and_parse()
    seat_receipt_g = {}
    rc_g = oc_seat.cmd_quick(
        parsed_g,
        store=store,
        room=room,
        host=host_g,
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_g,
    )
    assert rc_g == 0
    assert host_g.calls[0][1]['start_args']['agent'] == 'quick-opus55-xhigh'
    assert host_g.calls[0][1]['effort'] == 'xhigh'
    assert host_g.calls[0][1]['requested_ladder'] == 'program:[ap:PROGAA]:prose_writers'
    assert host_g.calls[0][1]['requested_rung'] == 'preferred:0'
    assert seat_receipt_g['agent'] == 'quick-opus55-xhigh'
    capsys.readouterr()

    # (h) Explicit --model and --agent overrides remain honored even when Claude/Neon are open.
    parsed_h_model, _ = _open_and_parse(extra_args=['--model', 'openai/gpt-6.1-sol', '--variant', 'xhigh'])
    seat_receipt_hm = {}
    rc_hm = oc_seat.cmd_quick(
        parsed_h_model,
        store=store,
        room=room,
        host=_FakeEngineHost(store),
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_hm,
    )
    assert rc_hm == 0
    assert oc_calls[-1]['model'] == {'providerID': 'openai', 'id': 'gpt-6.1-sol', 'variant': 'xhigh'}

    parsed_h_agent, _ = _open_and_parse(extra_args=['--agent', 'quick-sol61-xhigh'])
    seat_receipt_ha = {}
    rc_ha = oc_seat.cmd_quick(
        parsed_h_agent,
        store=store,
        room=room,
        host=_FakeEngineHost(store),
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_receipt_ha,
    )
    assert rc_ha == 0
    assert oc_calls[-1]['agent'] == 'quick-sol61-xhigh'
    assert seat_receipt_ha['agent'] == 'quick-sol61-xhigh'
    capsys.readouterr()

    # (i) Missing prose_writers ladder refuses loudly with unknown_ladder; unrecorded excluded_families refuses with not_recorded.
    with store.write('state') as tx:
        tx.execute("UPDATE programs SET excluded_families = NULL WHERE id = '[ap:PROGAA]'")
    parsed_nr, _ = _open_and_parse()
    with pytest.raises(oc_seat_posture.SeatChoiceError) as exc_nr:
        oc_seat.cmd_quick(
            parsed_nr,
            store=store,
            room=room,
            host=_FakeEngineHost(store),
            env={'OPENCODE_SESSION_ID': 'ses_taker'},
        )
    assert exc_nr.value.code == 'not_recorded'

    with store.write('state') as tx:
        tx.execute("UPDATE programs SET excluded_families = '[]' WHERE id = '[ap:PROGAA]'")
    with store.write('alloc') as tx:
        tx.execute("DELETE FROM alloc_ladder_rungs")
        tx.execute("DELETE FROM alloc_ladders")
    parsed_ul, _ = _open_and_parse()
    with pytest.raises(oc_seat_posture.SeatChoiceError) as exc_ul:
        oc_seat.cmd_quick(
            parsed_ul,
            store=store,
            room=room,
            host=_FakeEngineHost(store),
            env={'OPENCODE_SESSION_ID': 'ses_taker'},
        )
    assert exc_ul.value.code == 'unknown_ladder'


@pytest.mark.parametrize('change,message', [
    ({'name': 'x' * 61}, '1 to 60 characters'),
    ({'name': '   '}, '1 to 60 characters'),
    ({'trigger': 'later'}, 'trigger must be one of'),
    ({'brief': ' \n ', 'trigger': 'discretion'}, 'a request, discretion or Desk report needs its brief'),
    ({'brief': '', 'trigger': 'request'}, 'a request, discretion or Desk report needs its brief'),
    ({'brief': '   ', 'trigger': 'desk'}, 'a request, discretion or Desk report needs its brief'),
])
def test_open_refuses_a_long_name_and_an_empty_brief_before_any_write(world, change, message):
    world['pages'].calls.clear()
    with pytest.raises(H.Refused, match=message):
        opened(world, **change)
    assert not world['pages'].writes()
    assert world['store'].read('SELECT COUNT(*) FROM prog_reports')[0][0] == 0


@pytest.mark.parametrize('trigger', ['stop', 'wave'])
def test_a_programs_own_report_needs_no_brief_and_gets_the_standing_line(world, trigger):
    standing = H.NO_BRIEF.format(trigger=trigger)
    opened(world, trigger=trigger, brief='')
    assert f'## Brief\n\n{standing}\n\n{H.BRIEFING}\n\n' in note(world, '[ap:RPT001]')
    world['clock']['now'] += 3600
    opened(world, trigger=trigger, brief=' \n', reuse='[ap:RPT001]', by='ses_second')
    page = note(world, '[ap:RPT001]')
    assert f'## Brief\n\n{standing}' in page
    assert f'## Brief · 2026-11-28 18:29 · opened by ses_second\n\n{standing}' in page


def test_sealed_program_refuses_and_home_free_report_uses_under_or_about(world):
    with world['store'].write('state') as tx:
        tx.execute("UPDATE programs SET lifecycle = 'sealed' WHERE id = '[ap:PROGAA]'")
    world['pages'].calls.clear()
    with pytest.raises(H.Refused, match=r'sealed: \[ap:PROGAA\]'):
        opened(world)
    assert not world['pages'].writes()
    assert folder(world) is None

    lines = opened(world, about='[ap:LOOSE1]', program=None, under='[ap:ELSEAA]', trigger='request')
    assert world['pages'].parents['[ap:RPT001]'] == '[ap:ELSEAA]'
    assert '--kind' not in lines[3]
    assert '--program' not in lines[3] and '--no-map' not in lines[3]
    head = note(world, '[ap:RPT001]').split('\n\n', 1)[0]
    assert 'Home → no home program' in head
    assert 'File → reports/standalone/202611/RPT001/index.html, in nexus-data' in head
    assert folder(world) == world['repo'].path / 'reports/standalone/202611/RPT001'
    assert 'oc.sh ask "[ap:' not in note(world, '[ap:RPT001]')


def test_also_program_links_and_card_sync_failure_warning(world):
    async def flaky_sync(wf, program, *, caller):
        if program == '[ap:OTHER1]':
            raise RuntimeError('card unavailable')

    lines = opened(world, name='Cross-program', also=['[ap:OTHER1]'], cards_sync=flaky_sync)
    assert lines[0] == '🖼️ report [ap:RPT001] · Cross-program · being written'
    assert any(line == '⚠️ card_sync_failed: [ap:OTHER1]: card unavailable' for line in lines)
    assert 'Also on → [ap:OTHER1]' in note(world, '[ap:RPT001]')
    assert {'target_ap': '[ap:OTHER1]', 'link_kind': 'also_program'} in report_row(world)['links']


# ----------------------------------------------------------------------------- land

def test_a_landing_end_to_end(world):
    opened(world, human=['[ap:HUMAN1]'])
    write_page(world)
    world['clock']['now'] += 1200
    before = int(world['repo'].git('rev-list', '--count', 'HEAD'))
    lines = landed(world)
    line = f"HTML report → The design · [ap:RPT001] · {ADDRESS.format('RPT001')}"
    sha = world['repo'].head()
    assert lines == [
        line,
        '⚠️ lead not recorded: no usable marked lead',
        f'commit   {sha}',
        'linked   For the human [ap:HUMAN1]',
    ]
    assert int(world['repo'].git('rev-list', '--count', 'HEAD')) == before + 1
    assert world['repo'].head_message().startswith('RPT001 · HTML report · The design\n')
    page = note(world, '[ap:RPT001]')
    assert page.startswith('**HTML report** · landed 2026-11-28 17:49 · written by ses_writer · trigger: stop\n')
    assert note(world, '[ap:HUMAN1]') == f'What changed, in plain words.\n\n{line}\n\nFull record → [ap:SUBJ01]'
    row = report_row(world)
    assert row['state'] == 'landed' and row['landed_at'] == world['clock']['now']
    assert row['landed_by'] == 'ses_writer'
    assert row['artifact_path'].endswith('/RPT001/index.html')
    assert row['html_sha256'] == hashlib.sha256((folder(world) / 'index.html').read_bytes()).hexdigest()


def test_a_second_landing_is_idempotent_on_git_and_human_link(world):
    opened(world, human=['[ap:HUMAN1]'])
    write_page(world)
    landed(world)
    first_landed_at = report_row(world)['landed_at']
    count = int(world['repo'].git('rev-list', '--count', 'HEAD'))
    human_before = note(world, '[ap:HUMAN1]')
    world['pages'].calls.clear()
    world['clock']['now'] += 60
    lines = landed(world)
    assert int(world['repo'].git('rev-list', '--count', 'HEAD')) == count
    assert 'commit   noop' in lines
    assert 'linked   For the human [ap:HUMAN1] (already)' in lines
    assert not world['pages'].writes('[ap:HUMAN1]')
    assert note(world, '[ap:HUMAN1]') == human_before
    row = report_row(world)
    assert row['landed_at'] == first_landed_at
    assert row['updated_at'] == world['clock']['now']


def test_sqlite_commit_precedes_every_semantic_workflowy_projection(world, monkeypatch):
    pages = world['pages']
    states = []
    orig_call = pages.call

    async def watched(family, verb, params):
        if (family, verb) == ('node', 'edit') and params.get('node_handle') == '[ap:RPT001]':
            row = report_row(world)
            states.append(row['state'] if row else None)
        return await orig_call(family, verb, params)

    monkeypatch.setattr(pages, 'call', watched)
    opened(world, human=['[ap:HUMAN1]'])
    assert states and set(states) == {'open'}
    write_page(world)
    states.clear()
    landed(world)
    assert states and set(states) == {'landed'}


def test_a_stale_typed_version_rejects_the_landing_before_any_projection(world, monkeypatch):
    opened(world, human=['[ap:HUMAN1]'])
    write_page(world)
    stale = report_row(world)
    world['clock']['now'] += 60
    opened(world, reuse='[ap:RPT001]', brief='A concurrent taker.', by='ses_second')
    assert report_row(world)['version'] == stale['version'] + 1

    orig_report = Room.report

    def stale_room_report(self, handle, **kw):
        if handle == '[ap:RPT001]':
            return {'ok': True, 'data': deepcopy(stale)}
        return orig_report(self, handle, **kw)

    monkeypatch.setattr(Room, 'report', stale_room_report)
    world['pages'].calls.clear()
    with pytest.raises(ProgConflict):
        landed(world)
    assert not world['pages'].writes()
    assert report_row(world)['state'] == 'writing' and report_row(world)['version'] == stale['version'] + 1


def test_a_stale_typed_version_refuses_a_reuse_before_projecting(world, monkeypatch):
    opened(world)
    stale = report_row(world)
    world['clock']['now'] += 60
    opened(world, reuse='[ap:RPT001]', brief='A second taker.', by='ses_second')
    monkeypatch.setattr(H, '_typed_report', lambda _store, _ident: stale)
    world['pages'].calls.clear()
    with pytest.raises(ProgConflict):
        opened(world, reuse='[ap:RPT001]', brief='A stale taker.', by='ses_third')
    assert not world['pages'].writes()
    assert report_row(world)['briefs'][-1]['opened_by'] == 'ses_second'


def test_the_report_row_and_brief_history_are_typed_before_the_page_renders_them(world):
    opened(world, brief='What the page is about.', by='ses_taker')
    row = report_row(world)
    assert row['state'] == 'open' and row['title'] == 'The design' and row['home_program'] == '[ap:PROGAA]'
    assert row['about_ref'] == '[ap:SUBJ01]' and row['trigger_kind'] == 'stop'
    assert [(b['seq'], b['opened_by'], b['brief_text']) for b in row['briefs']] == [
        (1, 'ses_taker', 'What the page is about.')]
    world['clock']['now'] += 600
    opened(world, brief='The writer died.', reuse='[ap:RPT001]', by='ses_second')
    row = report_row(world)
    assert row['state'] == 'writing' and row['version'] == 2
    assert [(b['seq'], b['opened_by'], b['brief_text']) for b in row['briefs']] == [
        (1, 'ses_taker', 'What the page is about.'),
        (2, 'ses_second', 'The writer died.'),
    ]
    page = note(world, '[ap:RPT001]')
    assert '## Brief\n\nWhat the page is about.' in page
    assert '## Brief · 2026-11-28 17:39 · opened by ses_second\n\nThe writer died.' in page


def test_a_failed_page_projection_is_repaired_on_the_next_landing(world, monkeypatch):
    opened(world)
    write_page(world)
    world['pages'].notes['[ap:RPT001]'] += '\n\n## Result\n\nThe writer checked the numbers.'
    body_before = note(world, '[ap:RPT001]').partition('\n\n')[2]
    world['pages'].refuse_handles['[ap:RPT001]'] = 'transient_write_loss'

    lines = landed(world)
    assert any(line.startswith('⚠️ report_page_write_failed: [ap:RPT001]:') for line in lines)
    assert report_row(world)['state'] == 'landed'
    assert note(world, '[ap:RPT001]').startswith('**HTML report** · being written since ')
    assert note(world, '[ap:RPT001]').partition('\n\n')[2] == body_before

    world['pages'].refuse_handles.clear()
    retry_lines = landed(world)
    assert not any('report_page_write_failed' in line for line in retry_lines)
    assert note(world, '[ap:RPT001]').startswith('**HTML report** · landed ')
    assert note(world, '[ap:RPT001]').partition('\n\n')[2] == body_before


def test_creation_metadata_is_the_typed_creation_not_reuse_or_publication(world):
    opened(world)
    created = report_row(world)['created_at']
    assert created == world['created_at']
    world['clock']['now'] += 86400
    opened(world, reuse='[ap:RPT001]')
    assert report_row(world)['created_at'] == created
    write_page(world)
    world['clock']['now'] += 86400
    landed(world)
    assert report_row(world)['created_at'] == created


def test_a_frozen_for_the_human_page_warns_without_losing_the_landing(world):
    opened(world, human=['[ap:HUMAN1]'])
    write_page(world)
    world['pages'].refuse_handles['[ap:HUMAN1]'] = 'frozen_target'
    human_before = note(world, '[ap:HUMAN1]')
    lines = landed(world)
    assert any(line.startswith('⚠️ human_line_write_failed: [ap:HUMAN1]:') and 'frozen_target' in line for line in lines)
    assert report_row(world)['state'] == 'landed'
    assert note(world, '[ap:HUMAN1]') == human_before


@pytest.mark.parametrize('page,limit,message', [
    (None, None, 'index.html is missing or empty'),
    ('', None, 'index.html is missing or empty'),
    ('<title>The design</title> no identifier', None, 'the page does not show its identifier [ap:RPT001]'),
    ('<p>[ap:RPT001]</p>', None, 'the page has no <title>'),
    (PAGE.format('RPT001'), 20, 'over 5 MB: index.html'),
])
def test_each_failed_check_publishes_nothing(world, monkeypatch, page, limit, message):
    opened(world)
    if page is not None:
        write_page(world, text=page)
    if limit:
        monkeypatch.setattr(L, 'ARTIFACT_LIMIT', limit)
    count = int(world['repo'].git('rev-list', '--count', 'HEAD'))
    world['pages'].calls.clear()
    with pytest.raises(H.Refused, match=re.escape(message)):
        landed(world)
    assert not world['pages'].writes()
    assert int(world['repo'].git('rev-list', '--count', 'HEAD')) == count
    assert report_row(world)['state'] == 'open'


def test_mermaid_without_deterministic_ids_is_a_warning(world):
    opened(world)
    write_page(world, text=PAGE.format('RPT001') + '<script>mermaid.initialize({})</script>')
    assert '⚠️ Mermaid without deterministicIds: true' in landed(world)


def test_reuse_on_an_unlanded_and_on_a_landed_report(world):
    pages = world['pages']
    opened(world)
    world['clock']['now'] += 3600
    captures = len([c for c in pages.calls if c[:2] == ('anchor', 'point.capture')])
    lines = opened(world, brief='The writer died; the same page, again.', reuse='[ap:RPT001]', by='ses_second')
    assert lines[0] == '🖼️ report [ap:RPT001] · The design · being written'
    assert len([c for c in pages.calls if c[:2] == ('anchor', 'point.capture')]) == captures
    page = note(world, '[ap:RPT001]')
    assert page.startswith('**HTML report** · being written since 2026-11-28 18:29 · opened by ses_second · trigger: stop')
    assert '## Brief\n\nWhat the page is about.' in page
    assert '## Brief · 2026-11-28 18:29 · opened by ses_second\n\nThe writer died; the same page, again.' in page
    write_page(world)
    landed(world, by='ses_second')
    assert note(world, '[ap:RPT001]').startswith(
        '**HTML report** · landed 2026-11-28 18:29 · written by ses_second · trigger: stop\n')
    world['clock']['now'] += 3600
    opened(world, brief='Update: the second wave.', reuse='[ap:RPT001]', trigger='wave', by='ses_third')
    assert note(world, '[ap:RPT001]').split('\n', 1)[0] == (
        '**HTML report** · landed 2026-11-28 18:29 · written by ses_second · trigger: wave · '
        'being written since 2026-11-28 19:29')
    write_page(world, text=PAGE.format('RPT001') + '<p>updated</p>')
    world['clock']['now'] += 600
    landed(world, by='ses_fourth')
    assert note(world, '[ap:RPT001]').split('\n', 1)[0] == (
        '**HTML report** · landed 2026-11-28 18:29 · written by ses_fourth · trigger: wave · '
        'updated 2026-11-28 19:39')


def test_the_cli_refuses_with_exit_1_bad_use_is_2_queued_is_4_and_ok_is_0(world, monkeypatch, capsys):
    class Context:
        async def __aenter__(self):
            return world['pages']

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(oc_seal, 'client', lambda: Context())
    monkeypatch.setenv('OPENCODE_SESSION_ID', 'ses_taker')
    monkeypatch.setattr('sys.stdin', io.StringIO('A brief.'))

    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'x' * 61, '--trigger', 'stop', '--brief-file', '-']) == 1
    assert '1 to 60 characters' in capsys.readouterr().err

    with pytest.raises(SystemExit) as bad:
        H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'x', '--trigger', 'later', '--brief-file', '-'])
    assert bad.value.code == 2
    capsys.readouterr()

    world['pages'].calls.clear()
    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'x', '--trigger', 'discretion']) == 1
    assert 'needs its brief' in capsys.readouterr().err
    assert not world['pages'].writes()

    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'The question', '--trigger', 'desk']) == 1
    assert 'needs its brief' in capsys.readouterr().err
    assert not world['pages'].writes()

    assert H.main(['open', '--kind', 'program', '--about', '[ap:SUBJ01]', '--program', '[ap:PROGAA]', '--name', 'The design', '--trigger', 'stop']) == 0
    assert capsys.readouterr().out.split('\n', 1)[0] == '🖼️ report [ap:RPT001] · The design · being written'
    assert f"## Brief\n\n{H.NO_BRIEF.format(trigger='stop')}" in note(world, '[ap:RPT001]')

    monkeypatch.setattr('sys.stdin', io.StringIO('Explain the question on this Desk card.'))
    assert H.main(['open', '--kind', 'standalone', '--about', '[ap:SUBJ01]', '--name', 'The question', '--trigger', 'desk', '--brief-file', '-']) == 0
    assert capsys.readouterr().out.split('\n', 1)[0] == '🖼️ report [ap:RPT002] · The question · being written'

    # Queued from MemoryWriter exits 4 and prints the queued identity line.
    async def raise_queued(*_a, **_kw):
        raise gitwriter.Queued('req-q1', 'RPT001')

    monkeypatch.setattr(H, 'land_report', raise_queued)
    assert H.main(['land', '[ap:RPT001]']) == 4
    out = capsys.readouterr().out
    assert 'queued · RPT001' in out


# ----------------------------------------------------------------------------- the marked lead

@pytest.mark.parametrize('html,expected', [
    pytest.param('<p> One \n short paragraph. </p><p>Two.</p>', 'One short paragraph.\n\nTwo.', id='paragraphs'),
    pytest.param('<div>One</div><div>two</div>', 'One\n\ntwo', id='adjacent_blocks'),
    pytest.param('One <br> two<br/>three', 'One\ntwo\nthree', id='line_breaks'),
    pytest.param('<strong>bold</strong> <b>also bold</b> <em>italic</em> <i>also italic</i>',
                 '**bold** **also bold** *italic* *also italic*', id='emphasis'),
    pytest.param('<b></b><i> </i>word<strong> </strong>after', 'word after', id='empty_emphasis'),
    pytest.param('one <b> two </b> <i> three</i> four', 'one **two** *three* four', id='inline_spaces'),
    pytest.param('<span>one</span><span>two</span>', 'onetwo', id='touching_inline'),
    pytest.param('one<span> </span><span> two</span>', 'one two', id='boundary_space'),
    pytest.param('<code>a ` b</code>', '``a ` b``', id='code_with_backtick'),
    pytest.param('<code>`a``</code>', '``` `a`` ```', id='code_padding'),
    pytest.param('<code> a \n *b* &lt;x&gt; </code>', '`a *b* <x>`', id='code_whitespace'),
    pytest.param(r'* _ [ ] \ &lt;x&gt; `', r'\* \_ \[ \] \\ \<x> \`', id='prose_escaping'),
    pytest.param('# literal<br>&gt; quote<br>- dash<br>+ plus<br>1. number',
                 '\\# literal\n\\> quote\n\\- dash\n\\+ plus\n1\\. number', id='line_start_escaping'),
    pytest.param('<span>1</span><span>. number</span>', r'1\. number', id='split_line_start'),
    pytest.param('<ul><li>One<ul><li>Two<ol start="3"><li>Three</li><li>Four</li></ol></li></ul></li>'
                 '<li>Five</li></ul>', '- One\n    - Two\n        3. Three\n        4. Four\n- Five', id='nested_lists'),
    pytest.param('<ol start="-2"><li value="99">One</li><li>Two</li></ol>', '-2. One\n-1. Two', id='negative_start'),
    pytest.param('<ol start="0"><li>One</li><li>Two</li></ol>', '0. One\n1. Two', id='zero_start'),
    pytest.param('<ol start=""><li>One</li></ol><ol start="oops"><li>Two</li></ol>',
                 '1. One\n\n1. Two', id='invalid_start'),
    pytest.param('<ul><li><p>One</p><p>Two<br>three</p></li></ul>',
                 '- One\n    Two\n    three', id='item_blocks'),
    pytest.param('<ul><li><ul><li>Nested</li></ul></li></ul>', '-\n    - Nested', id='item_starts_with_list'),
    pytest.param('<ul><li><div><ol><li>Nested</li></ol></div></li></ul>',
                 '-\n    1. Nested', id='wrapped_child_list'),
    pytest.param('<blockquote><p>One</p><blockquote><p>Two</p><p>Three</p></blockquote></blockquote>',
                 '> One\n> \n> > Two\n> > \n> > Three', id='nested_quotes'),
    pytest.param('<h2>A heading</h2><p>Body.</p>', '#### A heading\n\nBody.', id='heading'),
    pytest.param('<a href="http://example.org">One</a> <a href="https://example.org">Two</a> '
                 '<a href="mailto:dan@example.org">Mail</a>', '[One](http://example.org) [Two](https://example.org) '
                 '[Mail](mailto:dan@example.org)', id='links'),
    pytest.param('<a href=" HTTPS://example.org/a(b) ">upper</a> <a href="https://example.org/a b">space</a>',
                 '[upper](<HTTPS://example.org/a(b)>) [space](<https://example.org/a b>)', id='link_destinations'),
    pytest.param('<a href="https://example.org"></a> and <a href="https://example.org"> </a>',
                 '[https://example.org](https://example.org) and [https://example.org](https://example.org)',
                 id='empty_link_labels'),
    pytest.param('<a href="javascript:alert(1)">Unsafe</a> <a href="/relative">Relative</a> '
                 '<a href="#here">Fragment</a>', 'Unsafe Relative Fragment', id='unwrapped_links'),
    pytest.param('<a href="https://outer.org">Outer <a href="https://inner.org">inner</a> tail</a>',
                 '[Outer inner tail](https://outer.org)', id='nested_links'),
    pytest.param('<table><tr><th>Name</th><td>Value</td></tr><tr><td>Other</td><td>row</td></tr></table>',
                 'Name Value\n\nOther row', id='table_cells'),
    pytest.param('Before<aside>Aside</aside><dl><dt>Term</dt><dd>Meaning</dd></dl>After',
                 'Before\n\nAside\n\nTerm\n\nMeaning\n\nAfter', id='other_wrappers'),
    pytest.param('<pre> One \n two * literal </pre>', r'One two \* literal', id='ordinary_pre'),
    pytest.param('<span>One <small>two</small> <mark>three</mark>.</span>', 'One two three.', id='unknown_inline'),
    pytest.param('<p hidden>Still here.</p><p style="display:none">Also here.</p>',
                 'Still here.\n\nAlso here.', id='no_css_interpretation'),
    pytest.param('<p>Retained.</p><script>bad()</script><style>p { color: red }</style><svg><text>Diagram</text></svg>'
                 '<img alt="Not prose"><figure><p>Caption</p></figure><pre class="mermaid">graph TD</pre>'
                 '<div class="other mermaid diagram">Another diagram</div>', 'Retained.', id='dropped_contents'),
    pytest.param('!', '!', id='punctuation'),
    pytest.param('💡', '💡', id='emoji'),
    pytest.param(' \n <b></b><i> </i><img alt="Only alt"><script>text</script>', '', id='empty'),
    pytest.param('<a href="https://example.org"></a>', '', id='url_alone_is_not_a_text_node'),
])
def test_lead_markdown_conversion(html, expected):
    assert H.lead_markdown(f'<section id="lead">{html}</section>') == expected


@pytest.mark.parametrize('html,expected', [
    pytest.param('<p>No marked element.</p>', None, id='absent'),
    pytest.param('<section id="Lead">Wrong case.</section>', None, id='exact_id'),
    pytest.param('<div id="lead">A div.</div><p>Outside.</p>', 'A div.', id='any_tag'),
    pytest.param('<section id="lead">First.</section><section id="lead">Second.</section>', 'First.', id='first'),
    pytest.param('<section id="lead">Outer.<section id="lead">Inner.</section>Tail.</section>Outside.',
                 'Outer.\n\nInner.\n\nTail.', id='nested_lead'),
    pytest.param('<section id="lead">Unclosed.<p>Through the end.', 'Unclosed.\n\nThrough the end.', id='unclosed'),
    pytest.param('<div id="lead"><p><b>One</p>Two</wrong></div>Outside.', '**One**\n\nTwo', id='malformed'),
    pytest.param('<div id="lead">One</missing>two</div>', 'Onetwo', id='unmatched_end'),
    pytest.param('<div id="lead"><section><div>One</section>Two</div>Three</div>Outside.',
                 'One\n\nTwoThree', id='own_tag_balance'),
    pytest.param('<img id="lead" alt="No text"><section id="lead">Later.</section>', '', id='void_image'),
    pytest.param('<br id="lead">Outside.', '', id='void_break'),
    pytest.param('<div id="lead"/>Outside.', '', id='self_closing'),
    pytest.param('<figure id="lead"><p>Not retained.</p></figure>', '', id='dropped_root'),
])
def test_lead_markdown_element_boundaries(html, expected):
    assert H.lead_markdown(html) == expected


def test_lead_landing_writes_all_fields_in_the_page_commit_and_is_idempotent(world, monkeypatch):
    sidecar = prepare_lead(world)
    repo = world['repo']
    before = int(repo.git('rev-list', '--count', 'HEAD'))
    writes = []
    write = Repo.write

    def writing(self, rel, data):
        writes.append(rel)
        return write(self, rel, data)

    monkeypatch.setattr(Repo, 'write', writing)
    lines = landed(world)
    md = 'A **plain** explanation 💡.'
    raw = (sidecar.parent / 'index.html').read_bytes()
    expected = {
        'schema': 1,
        'markdown': md,
        'chars': len(md),
        'sha256': hashlib.sha256(raw).hexdigest(),
        'at': datetime.fromtimestamp(world['clock']['now'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }
    assert json.loads(sidecar.read_text(encoding='utf-8')) == expected
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', expected['at'])
    rel = sidecar.relative_to(repo.path).as_posix()
    assert rel in writes
    assert sorted(repo.git('show', '--format=', '--name-only', 'HEAD').split()) == [
        'manifest.json', rel.replace('lead.json', 'index.html'), rel]
    index = json.loads(repo.show('manifest.json'))
    assert index['artifacts']['RPT001']['repo_dir'] == sidecar.parent.relative_to(repo.path).as_posix()
    assert int(repo.git('rev-list', '--count', 'HEAD')) == before + 1
    assert not any('lead not recorded' in line for line in lines)

    head, payload = repo.head(), sidecar.read_bytes()
    writes.clear()
    world['clock']['now'] += 3600
    assert 'commit   noop' in landed(world)
    assert repo.head() == head and sidecar.read_bytes() == payload and rel not in writes


@pytest.mark.parametrize('change_lead', [True, False], ids=['changed_lead', 'same_lead_new_page_bytes'])
def test_changed_page_bytes_regenerate_the_sidecar(world, change_lead):
    sidecar = prepare_lead(world)
    landed(world)
    old, head = json.loads(sidecar.read_text(encoding='utf-8')), world['repo'].head()
    world['clock']['now'] += 60
    raw = (sidecar.parent / 'index.html').read_bytes()
    raw = raw.replace(b'plain', b'changed') if change_lead else raw + b'\n<!-- A page change outside the lead. -->'
    (sidecar.parent / 'index.html').write_bytes(raw)
    landed(world)
    new = json.loads(sidecar.read_text(encoding='utf-8'))
    assert new['sha256'] == hashlib.sha256(raw).hexdigest() != old['sha256']
    assert (new['markdown'] != old['markdown']) is change_lead
    assert new['at'] != old['at'] and world['repo'].head() != head
    assert new['chars'] == len(new['markdown'])
    rel = sidecar.relative_to(world['repo'].path).as_posix()
    assert world['repo'].show(rel) == sidecar.read_text(encoding='utf-8')


def test_a_leadless_relanding_removes_the_sidecar_from_disk_and_head(world):
    sidecar = prepare_lead(world)
    sidecar.write_text('{"old": true}\n', encoding='utf-8')
    landed(world)
    rel = sidecar.relative_to(world['repo'].path).as_posix()
    assert rel in world['repo'].ls_files(rel)
    write_page(world)
    assert '⚠️ lead not recorded: no usable marked lead' in landed(world)
    assert not sidecar.exists() and rel not in world['repo'].ls_files(rel)
    assert f'D\t{rel}' in world['repo'].git('show', '--format=', '--name-status', 'HEAD')


@pytest.mark.parametrize('trigger', ['stop', 'wave', 'discretion', 'request'])
@pytest.mark.parametrize('body', [
    '',
    '<section id="lead"><img alt="Not text"></section>',
], ids=['missing', 'empty'])
def test_ordinary_triggers_warn_and_remove_stale_leads(world, trigger, body):
    opened(world, trigger=trigger)
    write_page(world, text=PAGE.format('RPT001') + body)
    sidecar = folder(world) / 'lead.json'
    sidecar.write_text('stale', encoding='utf-8')
    lines = landed(world)
    assert lines.count('⚠️ lead not recorded: no usable marked lead') == 1
    assert not sidecar.exists()
    row = report_row(world)
    assert row['state'] == 'landed' and row['html_sha256']


@pytest.mark.parametrize('case', ['missing', 'empty'])
def test_desk_without_a_usable_lead_refuses_before_every_write(world, case):
    opened(world, trigger='desk', brief='Explain the question on this Desk card.', human=['[ap:HUMAN1]'])
    repo = world['repo']
    write_page(world, text=PAGE.format('RPT001') + (
        '<section id="lead"><b></b><script>Not usable</script></section>' if case == 'empty' else ''))
    sidecar = folder(world) / 'lead.json'
    sidecar.write_bytes(b'An existing lead must stay byte-identical.\n')
    (sidecar.parent / 'picture.svg').write_text('<svg/>', encoding='utf-8')
    snapshot, notes_before, head = folder_bytes(sidecar.parent), deepcopy(world['pages'].notes), repo.head()

    world['pages'].calls.clear()
    with pytest.raises(H.Refused, match='lead_not_found: a Desk report needs a usable lead'):
        landed(world)
    assert folder_bytes(sidecar.parent) == snapshot and repo.head() == head and not repo.staged()
    assert not world['pages'].writes() and world['pages'].notes == notes_before
    assert report_row(world)['state'] == 'open' and report_row(world)['landed_at'] is None


def test_a_desk_lead_lands_with_short_lead(world):
    opened(world, trigger='desk', brief='Explain the question on this Desk card.')
    write_page(world, text=PAGE.format('RPT001') + '<section id="lead">!</section>')
    lines = landed(world)
    assert lines[0].startswith('HTML report → The design · [ap:RPT001]')
    assert json.loads((folder(world) / 'lead.json').read_text(encoding='utf-8'))['markdown'] == '!'
    assert report_row(world)['state'] == 'landed'


def test_busy_landing_queues_lead_only_written_under_writer_lock(world, monkeypatch):
    sidecar = prepare_lead(world)
    repo, head = world['repo'], world['repo'].head()
    mem_state = world['state_dir']
    orig_complete = gitwriter.MemoryWriter.complete
    monkeypatch.setattr(
        gitwriter.MemoryWriter,
        'complete',
        lambda self, req_id, **kw: orig_complete(self, req_id, wait=False, **kw),
    )

    with Repo(repo.path).foreground():
        with pytest.raises(gitwriter.Queued) as queued:
            landed(world)
        assert queued.value.identity == 'RPT001'
    assert report_row(world)['state'] == 'open' and report_row(world)['landed_at'] is None
    assert not sidecar.exists()
    assert repo.head() == head
    active_reqs = gitwriter.list_requests(mem_state)['active']
    assert len(active_reqs) == 1 and active_reqs[0]['kind'] == 'artifact'
    gitwriter.MemoryWriter(repo.path, mem_state).drain_now()
    assert json.loads(sidecar.read_text(encoding='utf-8'))['markdown'] == 'A **plain** explanation 💡.'
    assert repo.head() != head


def test_busy_lead_removal_is_queued_and_committed_on_next_drain(world, monkeypatch):
    sidecar = prepare_lead(world)
    repo = world['repo']
    landed(world)
    rel, head = sidecar.relative_to(repo.path).as_posix(), repo.head()
    assert rel in repo.ls_files(rel)

    write_page(world, text=PAGE.format('RPT001') + '<p>The page no longer has a marked lead.</p>')
    orig_complete = gitwriter.MemoryWriter.complete
    with monkeypatch.context() as mp:
        mp.setattr(
            gitwriter.MemoryWriter,
            'complete',
            lambda self, req_id, **kw: orig_complete(self, req_id, wait=False, **kw),
        )
        with Repo(repo.path).foreground():
            with pytest.raises(gitwriter.Queued):
                landed(world)
    assert sidecar.exists() and rel in repo.ls_files(rel) and repo.head() == head

    lines = landed(world)
    assert '⚠️ lead not recorded: no usable marked lead' in lines
    assert not sidecar.exists() and repo.head() != head and rel not in repo.ls_files(rel)
    changes = repo.git('show', '--format=', '--name-status', 'HEAD').splitlines()
    assert sorted(changes) == sorted([f'M\t{rel.replace("lead.json", "index.html")}', f'D\t{rel}'])


def test_no_commit_maintains_and_removes_the_lead_without_committing(world):
    sidecar = prepare_lead(world)
    repo, head = world['repo'], world['repo'].head()
    lines = landed(world, no_commit=True)
    assert sidecar.is_file() and repo.head() == head
    assert 'commit   none' in lines
    write_page(world)
    landed(world, no_commit=True)
    assert not sidecar.exists() and repo.head() == head


@pytest.mark.parametrize('operation', ['write', 'remove'])
def test_sidecar_file_errors_propagate_before_publication(world, monkeypatch, operation):
    sidecar = prepare_lead(world)
    repo, head = world['repo'], world['repo'].head()
    if operation == 'remove':
        sidecar.write_bytes(b'A stale lead.\n')
        write_page(world)
        unlink = Path.unlink

        def cannot_remove(self, *args, **kwargs):
            if self == sidecar:
                raise OSError('The sidecar cannot be removed.')
            return unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, 'unlink', cannot_remove)
    else:
        write = Repo.write

        def cannot_write(self, rel, data):
            if rel.endswith('/lead.json'):
                raise OSError('The sidecar cannot be written.')
            return write(self, rel, data)

        monkeypatch.setattr(Repo, 'write', cannot_write)
    world['pages'].calls.clear()
    with pytest.raises(OSError, match='The sidecar cannot be'):
        landed(world, no_commit=True)
    assert repo.head() == head and not repo.staged() and not world['pages'].writes()
    assert report_row(world)['state'] == 'open' and report_row(world)['landed_at'] is None


@pytest.mark.parametrize('old', ['not JSON', '[]', 'null', '{}', '{"sha256": "old", "markdown": "old"}', b'\xff'],
                         ids=['invalid_json', 'array', 'null', 'missing_keys', 'different_values', 'invalid_utf8'])
def test_an_unreadable_or_nonmatching_sidecar_is_replaced(world, old):
    sidecar = prepare_lead(world)
    sidecar.write_bytes(old if isinstance(old, bytes) else old.encode('utf-8'))
    landed(world)
    data = json.loads(sidecar.read_text(encoding='utf-8'))
    assert data['schema'] == 1 and data['markdown'] == 'A **plain** explanation 💡.'


def test_an_oserror_reading_the_old_sidecar_does_not_block_its_replacement(world, monkeypatch):
    sidecar = prepare_lead(world)
    sidecar.write_text('old', encoding='utf-8')
    read = Path.read_text

    def cannot_read(self, *args, **kwargs):
        if self == sidecar:
            raise OSError('The former sidecar cannot be read.')
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', cannot_read)
    landed(world)
    assert json.loads(sidecar.read_bytes())['markdown'] == 'A **plain** explanation 💡.'


def test_desk_open_requires_a_brief_and_accepts_one(world):
    world['pages'].calls.clear()
    with pytest.raises(H.Refused, match='needs its brief'):
        opened(world, trigger='desk', brief='')
    assert not world['pages'].writes()
    opened(world, trigger='desk', brief='Explain the question on this Desk card.')
    assert report_row(world)['trigger_kind'] == 'desk'
    assert note(world, '[ap:RPT001]').startswith('**HTML report** · being written since ')


# ----------------------------------------------------------------------------- Step 1 proofs ([ap:Z1UFJ7] §1.6, [ap:DY782K])

def test_proof6_stop_and_wave_require_program_and_reuse_preserves_home_program(world):
    """Proof 6 ([ap:Z1UFJ7] §1.6): stop/wave require --program; --reuse preserves home_program and refuses conflict."""
    for trig in ('stop', 'wave'):
        world['pages'].calls.clear()
        with pytest.raises(H.Refused, match=r'requires --program|cannot use --kind standalone'):
            opened(world, program=None, trigger=trig, brief='')
        assert not world['pages'].writes()
        assert world['store'].read('SELECT COUNT(*) FROM prog_reports')[0][0] == 0

    # Open homed report on [ap:PROGAA], then reuse with program=None -> preserves home_program, start, and receipt['root'].
    opened(world, program='[ap:PROGAA]', trigger='stop', brief='First brief.')
    assert report_row(world)['home_program'] == '[ap:PROGAA]'

    receipt_reuse = {}
    world['clock']['now'] += 300
    lines_reuse = opened(
        world,
        program=None,
        trigger='wave',
        brief='Second wave brief.',
        reuse='[ap:RPT001]',
        by='ses_second',
        receipt_out=receipt_reuse,
    )
    assert report_row(world)['home_program'] == '[ap:PROGAA]'
    assert receipt_reuse['root'] == '[ap:PROGAA]'
    argv = receipt_reuse['report']['start']
    assert '--program' in argv and argv[argv.index('--program') + 1] == '[ap:PROGAA]'
    assert '--no-map' in argv
    assert 'Home → [ap:PROGAA]' in note(world, '[ap:RPT001]').split('\n\n', 1)[0]
    assert any(line.startswith('start    ') and '--program [ap:PROGAA]' in line for line in lines_reuse)

    # Reusing with a conflicting --program refuses home_program_conflict before any write.
    world['pages'].calls.clear()
    with pytest.raises(H.Refused, match='home_program_conflict'):
        opened(
            world,
            program='[ap:OTHER1]',
            trigger='wave',
            brief='Wrong program.',
            reuse='[ap:RPT001]',
            by='ses_third',
        )
    assert not world['pages'].writes()
    assert report_row(world)['home_program'] == '[ap:PROGAA]'


def test_proof9_reuse_emits_distinct_brief_key_and_starts_fresh_writer_via_real_oc_seat(world, monkeypatch):
    """Proof 9 ([ap:Z1UFJ7] §1.6 / [ap:DY782K]): --reuse emits --key html-report:<ID>:brief:<seq> so cmd_quick launches a fresh writer."""
    store = world['store']
    _prepare_seat_store(store, seed_prose_writers=True)
    monkeypatch.setattr(oc_client, 'oc_create_session', lambda **_kw: {'id': 'ses_unexpected'})

    fake_host = _FakeEngineHost(store)
    room = Room.over(store)
    parser = oc_seat.build_parser()

    # Brief seq=1
    receipt1 = {}
    opened(world, program='[ap:PROGAA]', trigger='stop', brief='First brief.', receipt_out=receipt1)
    argv1 = receipt1['report']['start']
    assert '--key' in argv1 and argv1[argv1.index('--key') + 1] == 'html-report:RPT001:brief:1'
    parsed1 = parser.parse_args(argv1[2:])
    seat_r1 = {}
    rc1 = oc_seat.cmd_quick(
        parsed1,
        store=store,
        room=room,
        host=fake_host,
        env={'OPENCODE_SESSION_ID': 'ses_taker'},
        receipt=seat_r1,
    )
    assert rc1 == 0 and seat_r1['allocation'] == 'created'
    s1 = seat_r1['session']

    # Brief seq=2 via --reuse
    world['clock']['now'] += 300
    receipt2 = {}
    opened(
        world,
        program='[ap:PROGAA]',
        trigger='wave',
        brief='Second brief after writer died.',
        reuse='[ap:RPT001]',
        by='ses_second',
        receipt_out=receipt2,
    )
    argv2 = receipt2['report']['start']
    assert '--key' in argv2 and argv2[argv2.index('--key') + 1] == 'html-report:RPT001:brief:2'
    parsed2 = parser.parse_args(argv2[2:])
    seat_r2 = {}
    rc2 = oc_seat.cmd_quick(
        parsed2,
        store=store,
        room=room,
        host=fake_host,
        env={'OPENCODE_SESSION_ID': 'ses_second'},
        receipt=seat_r2,
    )
    assert rc2 == 0 and seat_r2['allocation'] == 'created'
    s2 = seat_r2['session']
    assert s2 != s1
    assert len(fake_host.calls) == 2

    # Retrying seq=2's exact command dedupes idempotently to s2.
    seat_r2_retry = {}
    rc2_retry = oc_seat.cmd_quick(
        parsed2,
        store=store,
        room=room,
        host=fake_host,
        env={'OPENCODE_SESSION_ID': 'ses_second'},
        receipt=seat_r2_retry,
    )
    assert rc2_retry == 0
    assert seat_r2_retry['allocation'] == 'adopted'
    assert seat_r2_retry['session'] == s2
    assert len(fake_host.calls) == 2


# ----------------------------------------------------------------------------- Step 2 (Option C-lite) proofs P3 & P4 ([ap:T97NBK] rev 2)

def test_p3_kind_program_path_provenance_and_promotion_immunity(world):
    """P3 ([ap:T97NBK] §4): --kind program lands at reports/programs/<folder_name>/<YYYYMM>/<ID>/index.html,
    records report_kind/repository/socket_ap/session_id/artifact_path at open, leaves programs/ empty, and survives promote."""
    from engine.state import programs as state_programs

    store = world['store']
    repo = world['repo']
    purge_schema.ensure(store)
    with store.write('state') as tx:
        tx.execute("UPDATE sessions SET socket = '[ap:SOCK01]' WHERE id = 'ses_taker'")
        tx.execute(
            "INSERT INTO sessions(id, engine, role, seat, holds_seat, covered_seq, close_on_done, live_state) "
            "VALUES ('ses_progaa_lead', 'opencode', 'conductor', 'program:[ap:PROGAA]', 1, 0, 0, 'running')"
        )

    opened(world, kind='program', program='[ap:PROGAA]', trigger='stop', brief='First program report.')
    expected_rel = 'reports/programs/PROGAA--a-scratch-program/202611/RPT001/index.html'
    expected_dir = repo.path / 'reports/programs/PROGAA--a-scratch-program/202611/RPT001'
    assert expected_dir.is_dir()
    assert not (repo.path / 'programs').exists()

    row = report_row(world, 'RPT001')
    assert row['report_kind'] == 'program'
    assert row['repository'] == 'nexus-data'
    assert row['socket_ap'] == '[ap:SOCK01]'
    assert row['session_id'] == 'ses_taker'
    assert row['artifact_path'] == expected_rel

    (expected_dir / 'index.html').write_text(
        PAGE.format('RPT001') + '<section id="lead">Program report lead.</section>', encoding='utf-8'
    )
    land_lines = landed(world, 'RPT001')
    assert any(line.startswith('commit   ') and line != 'commit   none' for line in land_lines)
    assert not (repo.path / 'programs').exists()

    # Promote [ap:PROGAA] with a brand new title: first report stays untouched, second uses the SAME birth folder_name.
    with store.write('state') as tx:
        state_programs.promote(tx, id='[ap:PROGAA]', title='Brand new title', caller='ses_progaa_lead')
    assert report_row(world, 'RPT001')['artifact_path'] == expected_rel

    opened(world, kind='program', program='[ap:PROGAA]', trigger='wave', brief='Second program report.')
    expected_rel2 = 'reports/programs/PROGAA--a-scratch-program/202611/RPT002/index.html'
    assert (repo.path / 'reports/programs/PROGAA--a-scratch-program/202611/RPT002').is_dir()
    assert report_row(world, 'RPT002')['artifact_path'] == expected_rel2


def test_p4_kind_standalone_required_kind_and_historical_reuse_preserves_null(world):
    """P4 ([ap:T97NBK] §4): --kind standalone path, required --kind on new reports, forbidden combos, NULL reuse."""
    store = world['store']
    repo = world['repo']

    # 1. --kind standalone creates reports/standalone/<YYYYMM>/<ID>/index.html with report_kind='standalone', home_program=NULL.
    opened(world, kind='standalone', about='[ap:SUBJ01]', program=None, trigger='request', brief='Standalone brief.')
    expected_dir = repo.path / 'reports/standalone/202611/RPT001'
    assert expected_dir.is_dir()
    row = report_row(world, 'RPT001')
    assert row['report_kind'] == 'standalone'
    assert row['home_program'] is None
    assert row['repository'] == 'nexus-data'
    assert row['artifact_path'] == 'reports/standalone/202611/RPT001/index.html'

    # 2. Forbidden combos and omitted --kind on new reports refuse before capture or DB write.
    rows_before = store.read('SELECT COUNT(*) FROM prog_reports')[0][0]
    for bad_kw in (
        dict(kind='standalone', program='[ap:PROGAA]', trigger='request'),
        dict(kind='standalone', program=None, trigger='stop'),
        dict(kind=None, program='[ap:PROGAA]', trigger='stop'),
        dict(kind=None, program=None, trigger='request'),
        dict(kind='beacon_slice', program=None, trigger='request'),
    ):
        world['pages'].calls.clear()
        with pytest.raises(H.Refused):
            opened(world, about='[ap:SUBJ01]', brief='Must refuse.', **bad_kw)
        assert not world['pages'].writes()
    assert store.read('SELECT COUNT(*) FROM prog_reports')[0][0] == rows_before

    # 3. Historical pre-v2 row with report_kind=NULL: --reuse preserves NULL and existing folder without backfill.
    hist_ap = '[ap:HIST99]'
    hist_dir = repo.path / 'reports/2026/11/HIST99'
    hist_dir.mkdir(parents=True)
    world['pages'].notes[hist_ap] = (
        '**HTML report** · being written since 2026-11-28 17:00 · opened by ses_taker · trigger: request\n'
        'Home → no home program\n\nBody.'
    )
    with store.write('prog') as tx:
        tx.execute(
            "INSERT INTO prog_reports(report_ap, title, home_program, about_ref, trigger_kind, state, created_at, version) "
            "VALUES (?, 'Legacy loose', NULL, '[ap:SUBJ01]', 'request', 'open', ?, 1)",
            (hist_ap, T0),
        )
    opened(world, kind=None, program=None, trigger='request', brief='Reuse historical.', reuse=hist_ap)
    reused = ReportsStore.get_report(store, hist_ap)
    assert reused['report_kind'] is None
    assert reused['repository'] is None
    assert reused['artifact_path'] is None
    assert Room.over(store).report(hist_ap)['data']['report_kind'] == 'not_recorded'

    # Passing --kind on historical NULL reuse refuses report_kind_conflict with zero writes.
    world['pages'].calls.clear()
    with pytest.raises(H.Refused, match='report_kind_conflict'):
        opened(world, kind='standalone', program=None, trigger='request', brief='Bad backfill.', reuse=hist_ap)
    assert not world['pages'].writes()


