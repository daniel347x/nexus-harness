"""oc.sh html, the door of an HTML report (page D §3, P3): an in-memory Workflowy with the daemon's reply shapes, the real
card store, and a real nexus-data repository in a temporary folder. No daemon, no tab, no live program."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

import pytest

import oc_export
import oc_export_layout as L
import oc_html as H
import oc_seal_status
import oc_steer
import phone_links_server
import program_cards
from oc_export_git import Repo
from program_cards import ProgramCards

T0 = 1795904842.0                       # 2026-11-28 22:27:22 UTC (17:27 Eastern)
ADDRESS = 'https://workstation1.tailnet42a.ts.net:8505/r/{}/'
QUICK = '```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n```'
PAGE = '<!doctype html><title>The design</title><h1>The design <code>[ap:{}]</code></h1>'


class Tree:
    """Workflowy in memory: ancestors, scry, capture, edit, move, export and read_note, as the door and its owners use them."""

    def __init__(self):
        self.nodes, self.order, self.archived, self.calls, self.minted = {}, {}, set(), [], 0

    def add(self, nid, name, parent=None, note='', at=None, completed=False):
        self.nodes[nid] = {'id': nid, 'name': name, 'note': note, 'parent_id': parent, 'createdAt': at or T0,
                           'modifiedAt': at or T0, 'completed': completed}
        self.order.setdefault(parent, []).append(nid)
        return nid

    def resolve(self, handle):
        if handle in self.nodes:
            return handle
        core = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', handle)
        found = [n for n in self.nodes.values() if core and L.ap_of(n['name']) == core[1]]
        if not found:
            raise KeyError(handle)
        return found[0]['id']

    def chain(self, nid):
        out = []
        while nid is not None:
            out.append(nid)
            nid = self.nodes[nid]['parent_id']
        return out[::-1]

    def kids(self, nid, depth=1):
        """A scry's children, each with its own `children` to `depth` levels (None: the whole tree)."""
        if depth is not None and depth < 1:
            return []
        return [{**deepcopy(self.nodes[k]), 'children': self.kids(k, None if depth is None else depth - 1)}
                for k in self.order.get(nid, [])]

    async def read_note(self, handle):
        """As the live client answers: a decorated name, and the note after a newline."""
        self.calls.append(('live', 'read', handle))
        node = self.nodes[self.resolve(handle)]
        return f"[name: not editable] {node['name']}", '\n' + node['note']

    async def call(self, family, verb, params):
        self.calls.append((family, verb, deepcopy(params)))
        try:
            return json.dumps(self.answer(family, verb, params))
        except KeyError as missing:
            return json.dumps({'success': False, 'error': {'code': 'not_found', 'message': f'{missing} did not resolve'}})

    def answer(self, family, verb, params):
        if (family, verb) == ('node', 'ancestors'):
            ids = self.chain(self.resolve(params['node_handle']))
            rows = [{'id': i, 'ap_id': f'[ap:{L.ap_of(self.nodes[i]["name"])}]' if L.ap_of(self.nodes[i]['name']) else None,
                     'name': self.nodes[i]['name'], 'tags': [f'#{t}' for t in L.tags_of(self.nodes[i]['name'])],
                     'parent_id': self.nodes[i]['parent_id'], 'completed': False} for i in ids]
            reply = {'success': True, 'rows': rows}
            if self.archived & set(ids):
                reply['archived'] = sorted(self.archived & set(ids))
            return reply
        if (family, verb) == ('node', 'scry'):
            nid = self.resolve(params['root_handle'])
            return {'success': True, 'root': deepcopy(self.nodes[nid]), 'export_root_children_status': 'complete',
                    'children': self.kids(nid, params.get('depth'))}
        if (family, verb) == ('anchor', 'point.capture'):
            assert params['record_kind'] == ('card' if params.get('tags') == ['prog-card'] else 'human')
            assert params['ap_id'] == 'auto'
            parent = self.resolve(params['parent_handle'])
            nid = f'{len(self.nodes):08x}-0000-4000-8000-000000000000'
            name = params['name'] + ''.join(f' #{t}' for t in params.get('tags') or [])
            reply = {'success': True, 'detail': {'root_node_ids': [nid]}}
            if params.get('ap_id') == 'auto':
                if params.get('tags') == ['prog-card']:
                    core = 'CARD01'
                else:
                    self.minted += 1
                    core = f'RPT{self.minted:03d}'
                name, reply['ap_id'] = f'[ap:{core}] {name}', f'[ap:{core}]'
            self.add(nid, name, parent, params.get('content') or '')
            return reply
        if (family, verb) == ('node', 'edit'):
            node = self.nodes[self.resolve(params['node_handle'])]
            if 'note' in params:
                node['note'] = params['note']
            if 'name' in params:
                ap, tags = L.ap_of(node['name']), ''.join(f' #{t}' for t in L.tags_of(node['name']))
                node['name'] = (f'[ap:{ap}] ' if ap else '') + params['name'] + tags
            return {'success': True}
        if (family, verb) == ('node', 'move'):
            nid = self.resolve(params['node_handle'])
            siblings = self.order[self.nodes[nid]['parent_id']]
            siblings.remove(nid)
            siblings.insert(0, nid)
            return {'success': True}
        if (family, verb) == ('node', 'export'):
            nid = self.resolve(params['node_handle'])
            out, stack = [], [nid]
            while stack:
                current = stack.pop()
                out.append({**deepcopy(self.nodes[current]), 'priority': 0})
                stack += self.order.get(current, [])
            return {'nodes': out}
        raise AssertionError((family, verb, params))

    def writes(self, handle=None):
        return [p for f, v, p in self.calls if (f, v) in (('node', 'edit'), ('anchor', 'point.capture'))
                and (handle is None or handle in (p.get('node_handle'), p.get('parent_handle')))]


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = Repo(tmp_path / 'nexus-data')
    repo.init()
    settings = tmp_path / 'export.json'
    settings.write_text(json.dumps({'repository': str(repo.path)}), encoding='utf-8')
    monkeypatch.setenv('OC_EXPORT_SETTINGS', str(settings))
    monkeypatch.setattr(phone_links_server, 'LIVE_REMOTE_CONFIG', tmp_path / 'no-live-copy.json')
    monkeypatch.setattr(H, 'probe', lambda ident: True)
    seal = {'state': 'open'}

    async def sealed_now(core, note, read_note):
        return seal['state'], 'the seal index says so'
    monkeypatch.setattr(oc_seal_status, 'sealed_now', sealed_now)
    from engine.meta import records as meta_records
    from engine.prog import cards as cards_mod
    from engine.prog import reports as reports_mod
    from engine.prog.store import ProgRecords
    from engine.store import Store
    from fixtures.w1_fixtures import mark_cutovers
    with Store.open() as store:                  # the door's committed state, migrated as the live engine is
        cards_mod.CardsStore(store)
        reports_mod.ReportsStore(store)
        mark_cutovers(store)
        ProgRecords(store).mark_engine_typed_migrated(at=T0)
        meta_records.ensure(store)
        with store.write('meta') as tx:          # company-facing reads durable program truth, never a dict
            meta_records.put_program_truth(tx, {
                'handle': '[ap:PROGAA]', 'core': 'PROGAA', 'root_id': '00000000-0000-4000-8000-00000000aaaa',
                'kind': 'quick', 'sensitivity_class': 'standard', 'updated_at': T0})
    tree = Tree()
    tree.add('session', 'Manager-Session-999 #wfy-ns--local')
    root = tree.add('root', '[ap:PROGAA] ⚡ QUICK PROGRAM · A scratch program #wfy-ns--local #prog-root', 'session', QUICK)
    tree.add('result', '[ap:SUBJ01] ⚖️ RESULT · the leg #prog-result', root, 'the leg')
    tree.add('human', '[ap:HUMAN1] 🗣️ For the human · the leg #prog-human', 'result',
             'What changed, in plain words.\n\nFull record → [ap:SUBJ01]')
    tree.add('elsewhere', '[ap:ELSEAA] my own result page', 'session')
    run(ProgramCards().write(tree, '[ap:PROGAA]', by='launcher', purpose='A scratch program.'))
    clock = {'now': T0 + 100}
    return {'tree': tree, 'repo': repo, 'seal': seal, 'clock': clock, 'created_at': T0 + 100}


def opened(world, *, about='[ap:SUBJ01]', name='The design', trigger='stop', brief='What the page is about.',
           by='cc-taker', **kw):
    return run(H.open_report(world['tree'], about=about, name=name, trigger=trigger, brief=brief, by=by,
                             clock=lambda: world['clock']['now'], **kw))


def landed(world, ident='RPT001', by='cc-writer', **kw):
    return run(H.land_report(world['tree'], f'[ap:{ident}]', by=by, clock=lambda: world['clock']['now'], **kw))


def folder(world, ident='RPT001'):
    return oc_export.artifact_dir(world['repo'].path, ident)


def note(world, handle):
    return world['tree'].nodes[world['tree'].resolve(handle)]['note']


def report_row(ident='RPT001'):
    """The report row the door committed, read back through the engine's own store."""
    from engine.prog import reports as reports_mod
    from engine.store import Store
    with Store.open() as store:
        return reports_mod.ReportsStore.get_report(store, f'[ap:{ident}]')


# ----------------------------------------------------------------------------- open

@pytest.mark.parametrize('override', [False, True])
def test_html_exporter_uses_shared_daemon_scratch_for_an_ext4_repository(tmp_path, monkeypatch, override):
    repo = Repo(tmp_path / 'nexus-data')
    repo.init()
    settings = oc_export.Settings(repository=repo.path, configured=True)
    monkeypatch.setattr(oc_export, 'load_settings', lambda: settings)
    monkeypatch.setattr(oc_export, '_is_wsl_drive_mount', lambda: True)
    default_scratch = tmp_path / 'windows-stage'
    monkeypatch.setattr(oc_export, 'WSL_RENDER_SCRATCH', default_scratch)
    monkeypatch.delenv('OC_EXPORT_RENDER_DIR', raising=False)
    scratch = tmp_path / 'override-stage' if override else default_scratch
    if override:
        monkeypatch.setenv('OC_EXPORT_RENDER_DIR', str(scratch))

    # Folder-only lookups still need neither a daemon nor render scratch.
    assert H._exporter().source is None
    assert not scratch.exists()
    calls = []

    class WindowsDaemon:
        async def call(self, family, verb, params):
            assert (family, verb) == ('glimpse', 'run')
            path = Path(params['output_file'])
            assert path.parent == scratch, 'the Windows daemon cannot write into the ext4 repository'
            calls.append(path)
            path.write_text('# Report\n\nPreserved words → Git.\n', encoding='utf-8')
            return json.dumps({'success': True})

    exporter = H._exporter(WindowsDaemon())
    assert exporter.repo.path == repo.path
    assert run(exporter.source.render('report', alone=True)) == '# Report\n\nPreserved words → Git.'
    assert len(calls) == 1
    assert list(scratch.iterdir()) == []


def test_open_on_a_live_home_makes_the_page_its_folder_and_the_card_line(world):
    lines = opened(world, human=['[ap:HUMAN1]'])
    quick = 'programs/2026/11/quick/28--PROGAA--a-scratch-program/artifacts/RPT001'
    assert lines == ['🖼️ report [ap:RPT001] · The design · being written',
                     f"folder   {world['repo'].path / quick}", f"address  {ADDRESS.format('RPT001')}",
                     f'start    bash {H.stable_entry("scripts/oc_seat.sh", origin=H.__file__)} quick --agent quick-opus55-xhigh --socket "[ap:RPT001]" '
                     '--kind seat --program "[ap:PROGAA]" --no-map --row RESEARCH.explain --no-wait',
                     f'land     bash {H.stable_entry("scripts/oc.sh", origin=H.__file__)} html land "[ap:RPT001]"']
    tree = world['tree']
    page = tree.nodes[tree.resolve('[ap:RPT001]')]
    assert page['parent_id'] == 'root' and page['name'] == '[ap:RPT001] 🖼️ HTML report · The design #prog-html'
    head, rest = page['note'].split('\n\n', 1)
    assert head.split('\n') == [
        '**HTML report** · being written since 2026-11-28 17:29 · opened by cc-taker · trigger: stop',
        'About → [ap:SUBJ01]', 'Home → [ap:PROGAA]', 'For the human → [ap:HUMAN1]',
        f"Address → {ADDRESS.format('RPT001')}", "File → artifacts/RPT001/index.html, in the home's nexus-data folder",
        'For an agent: read the file itself; its source carries every diagram. `oc.sh export dir "[ap:RPT001]"` prints '
        f"its folder, and `curl -s {ADDRESS.format('RPT001')}` gives the same source. Never a summarizing fetch."]
    assert rest.startswith(f'{H.WORDS}\n\nNone on record in this program.\n\n## Brief\n\nWhat the page is about.\n\n'
                           '## How this page is written and landed\n\n')
    assert '--keep-under "[ap:RPT001]"' in rest and 'oc.sh view "[ap:PROGAA]"' in rest and '/' + quick not in rest
    assert ("\n- Its head shows its name and [ap:RPT001], as text Dan can copy.\n- Begin with Dan's words: read every "
            "message in the list above, by its handle, and open the program's SkyView by name (the page tagged "
            "#prog-skyview--expand, or the SkyView line of its job or Brief). Words an earlier report's brief already "
            'quotes belonged to that report; words given since the last report landed are for this one; older words '
            'count only if they say "from now on". Under the page\'s title, say which of his words it followed, by '
            'handle, or that none applied.\n- Read HTML REPORT [ap:JMH50D] first: ') in rest
    assert ('\n- Read HTML REPORT [ap:JMH50D] first: its section 1 says what this page covers when nobody asked for it '
            "by name, and its section 2 how you dig in before you write. Words of Dan's in the brief above outrank "
            'both.\n- Dig in before you write; it may take time. One free look first: oc.sh engage "[ap:PROGAA]". Then '
            'the standing account, in the background: oc.sh view "[ap:PROGAA]" -v --no-modal --wait 3000. Then your '
            'questions to the boom, one for each thing the page turns on, side by side in the background: oc.sh view '
            '"[ap:PROGAA]" -v --no-modal --hint-file - --wait 3000 --keep-under "[ap:RPT001]". And oc.sh ask to the '
            "program's Conductor or to the worker who did a piece (--max 540 --when-idle 300). Then the records they "
            'point to.\n- When it is written: ') in rest
    assert rest.endswith('## Result: what you read, whom you asked, what you checked yourself, what you inferred.')
    assert (world['repo'].path / quick).is_dir()
    card = ProgramCards().load('PROGAA')
    assert [{key: item[key] for key in ('id', 'name', 'since', 'created_at')}
            for item in card['reports']['items']] == [
                {'id': 'RPT001', 'name': 'The design', 'since': '17:29', 'created_at': world['created_at']}]
    assert report_row()['created_at'] == world['created_at']
    assert page['createdAt'] == T0 != world['clock']['now'], 'creation is not the opener clock'


@pytest.mark.parametrize('update', [False, True])
def test_report_start_receipt_and_printed_command_reach_the_same_allocator_aware_worker(world, monkeypatch, update):
    import oc_seat
    import oc_seat_posture as posture
    import oc_view_research
    if update:
        opened(world)
    receipt = {}
    lines = opened(world, reuse='[ap:RPT001]' if update else None, receipt_out=receipt)
    argv = receipt['report']['start']
    assert '--model' not in argv and '--variant' not in argv
    assert '--row RESEARCH.explain' in next(line for line in lines if line.startswith('start '))
    monkeypatch.setattr(posture, 'disabled', lambda: False)
    monkeypatch.setattr(posture, 'closed_families', lambda _p: posture.Closure({'claude': ['the program line']}))
    monkeypatch.setattr(posture, 'read_bands', lambda: ({'claude': 'cold', 'neon': 'cold'}, 'now', None))
    monkeypatch.setattr(posture, 'read_ladders', lambda: (
        {'prose_writers': {'preferred': ['opus55-xhigh', 'neon-xhigh']}}, posture.LADDERS_PAGE))
    monkeypatch.setattr(posture, 'posture_lines', lambda *a, **kw: [])
    monkeypatch.setattr(oc_view_research, 'company_facing', lambda _p: False)  # not company restricted
    monkeypatch.setattr(oc_seat, 'seal_warning', lambda _p: None)
    monkeypatch.setattr(oc_seat, 'then_start', lambda *a: None)
    monkeypatch.setattr(oc_seat, 'no_doorbell', lambda _sid: 0)
    started = []
    monkeypatch.setattr(oc_seat, 'start_quick', lambda **kw: started.append(kw) or 'agy-report')
    args = oc_seat.parser().parse_args(argv[2:])
    assert oc_seat.cmd_quick(args) == 0
    assert started[0]['agent'] == 'quick-neon-xhigh'
    assert started[0]['program'] == '[ap:PROGAA]' and started[0]['row'] == 'RESEARCH.explain'


@pytest.mark.parametrize('change,message', [
    ({'name': 'x' * 61}, '1 to 60 characters'),
    ({'brief': ' \n ', 'trigger': 'discretion'}, 'the brief is empty: a report at your discretion names its DECISION'),
    ({'brief': None, 'trigger': 'request'}, 'the brief is empty'),
])
def test_open_refuses_a_long_name_and_an_empty_brief_before_any_write(world, change, message):
    world['tree'].calls.clear()
    with pytest.raises(H.Refused, match=message):
        opened(world, **change)
    assert not world['tree'].writes()


@pytest.mark.parametrize('trigger', ['stop', 'wave'])
def test_a_programs_own_report_needs_no_brief_and_gets_the_standing_line(world, trigger):
    standing = (f"None was written. This is the program's own report (trigger: {trigger}): nobody asked for it by "
                'name. HTML REPORT [ap:JMH50D] section 1 says what it covers, and section 2 how its writer finds what '
                'matters.')
    opened(world, trigger=trigger, brief=None)
    assert H._drop_words(note(world, '[ap:RPT001]').split('\n\n', 1)[1]).startswith(
        f'## Brief\n\n{standing}\n\n{H.BRIEFING}\n\n')
    world['clock']['now'] += 3600
    opened(world, trigger=trigger, brief=' \n', reuse='[ap:RPT001]', by='cc-second')
    page = note(world, '[ap:RPT001]')
    assert page.index(f'## Brief\n\n{standing}\n\n## Brief · ') == page.index('## Brief')
    assert f'## Brief · 2026-11-28 18:29 · opened by cc-second\n\n{standing}\n\n{H.BRIEFING}\n\n' in page


@pytest.mark.parametrize('state', ['sealed', 'archived', 'none'])
def test_a_home_that_takes_no_write_needs_under_and_its_file_still_finds_its_folder(world, state):
    tree = world['tree']
    about = '[ap:SUBJ01]'
    if state == 'sealed':
        world['seal']['state'] = 'sealed'
    elif state == 'archived':
        tree.archived.add('root')
    else:
        tree.add('loose', '[ap:LOOSE1] a page in no program', 'session')
        about = '[ap:LOOSE1]'
    tree.calls.clear()
    with pytest.raises(H.Refused, match='Add --under'):
        opened(world, about=about)
    assert not tree.writes()
    lines = opened(world, about=about, under='[ap:ELSEAA]')
    page = tree.nodes[tree.resolve('[ap:RPT001]')]
    assert page['parent_id'] == 'elsewhere'
    assert '--program' not in lines[3] and '--no-map' not in lines[3]
    head = page['note'].split('\n\n', 1)[0]
    if state == 'none':
        assert 'Home →' not in head and 'File → reports/2026/11/RPT001/index.html, in nexus-data' in head
        assert 'oc.sh view' not in page['note'] and folder(world) == world['repo'].path / 'reports/2026/11/RPT001'
        assert 'Dig in before you write' not in page['note'] and 'oc.sh engage' not in page['note']
        assert '- Read HTML REPORT [ap:JMH50D] first: its section 1 says' in page['note']
        assert H.WORDS not in page['note'] and "Begin with Dan's words" not in page['note']   # no program: no list
    else:
        assert 'Home → [ap:PROGAA]' in head and lines[-1] == f'⚠️ no card line: [ap:PROGAA] is {state}'
        assert '/artifacts/RPT001' in str(folder(world))
        assert f'{H.WORDS}\n\nNone on record in this program.\n\n## Brief' in page['note']


def test_the_already_open_line_and_a_program_with_no_card(world):
    opened(world)
    world['clock']['now'] += 600
    lines = opened(world, name='A second page')
    assert lines[0] == '⚠️ already open: [ap:RPT001] · The design · being written since 2026-11-28 17:29'
    assert lines[1] == '🖼️ report [ap:RPT002] · A second page · being written'
    tree = world['tree']
    tree.add('other', '[ap:OTHER1] PROGRAM · Another #prog-root', 'session', '')
    lines = opened(world, name='A third', also=['[ap:OTHER1]'])
    assert lines[-1].startswith('⚠️ no card line: [ap:OTHER1]: ') and 'needs Purpose' in lines[-1]
    assert 'Also on → [ap:OTHER1]' in note(world, '[ap:RPT003]')


# ----------------------------------------------------------------------------- Dan's words since the last report

SENT = '*Sent by oc_steer.py · steer to the Conductor · session `cc-x` · status at send: **idle** · acknowledged*'
STEER = '📨 Steer · A scratch program · for -001 · 2026-11-28 #prog-steer--expand'


def minutes(n):
    """n minutes after T0 (17:27:22 Eastern): what a node's createdAt says."""
    return T0 + 60 * n


def steer_record(message):
    """A recorded steer's note, in oc_steer.record_steer's form."""
    return f'# {STEER}\n\n{SENT}\n\n{message}\n'


def words_of(page):
    """The page's list of Dan's words: between its head and its first brief."""
    return page.split('\n\n', 1)[1].split('\n\n## Brief', 1)[0]


def test_open_lists_dans_words_since_the_last_report_dated_and_marked(world):
    tree, clock = world['tree'], world['clock']
    tree.add('f0', '[ap:FOLLW0] ↪ Follow-up · the first ask', 'result', 'his words', at=minutes(1))
    opened(world)                                                              # RPT001 at 17:29
    write_page(world)
    clock['now'] = minutes(22)
    landed(world)                                                              # RPT001 landed at 17:49
    tree.add('rule', '[ap:RULE01] ⚖️ Ruling · Dan, on the costs page', 'result', 'his ruling', at=minutes(25))
    tree.add('s1', f'[ap:STEER1] {STEER}', 'root',
             steer_record('Dan rules: "Show the costs first." (relayed by Manager-Session-999)'), at=minutes(27))
    tree.add('m1', f'[ap:MGRWDS] {STEER}', 'root', steer_record(               # the Manager's own words: never his
        'Manager-Session-999 writes: Hold it. (from Manager-Session-999, not Dan; reply with oc.sh steer --manager 999)'),
        at=minutes(27))
    tree.add('q1', '[ap:QANDA1] 💬 Q&A · a question #prog-steer--expand', 'root',
             '*Asked through oc_ask.py*\n\n**Question:**\n\nDan rules: a question, not a steer', at=minutes(27))
    tree.add('done', '[ap:FDONE1] ↪ Follow-up · withdrawn', 'result', '', at=minutes(28), completed=True)
    tree.add('nest', '[ap:NEST01] 🧪 SCRATCH · a nested program #prog-root', 'root', QUICK, at=minutes(28))
    tree.add('ns', f'[ap:NESTST] {STEER}', 'nest',
             steer_record('Dan writes: for the nested program (relayed by Manager-Session-999)'), at=minutes(28))
    clock['now'] = minutes(30)
    opened(world, name='The costs', trigger='discretion', brief='Per [ap:RULE01]: the costs page.')   # RPT002
    tree.add('s2', f'[ap:STEER2] {STEER}', tree.resolve('[ap:RPT002]'), steer_record(       # to RPT002's writer
        f'Dan writes: Use a bar chart.\n\n{oc_steer.WORKER_REMINDER}\n(relayed by Manager-Session-999)'), at=minutes(31))
    clock['now'] = minutes(32)
    lines = opened(world, name='The stop', brief=None)                         # RPT003; RPT002 still being written
    assert lines[0].startswith('⚠️ already open: [ap:RPT002]')
    assert words_of(note(world, '[ap:RPT003]')) == '\n'.join([
        H.WORDS, '',
        'Since [ap:RPT001] landed (2026-11-28 17:49), newest first: his recorded follow-ups, rulings and steers in this '
        'program.',
        '- 2026-11-28 17:58 · [ap:STEER2] · steer, Dan writes · Use a bar chart. · sent to the writer of [ap:RPT002]',
        '- 2026-11-28 17:54 · [ap:STEER1] · steer, Dan rules · "Show the costs first."',
        '- 2026-11-28 17:52 · [ap:RULE01] · ruling · Dan, on the costs page · quoted in the brief of [ap:RPT002]',
        '',
        'Earlier, before it landed: 2026-11-28 17:28 [ap:FOLLW0]'])
    assert "\n- Begin with Dan's words: read every message in the list above" in note(world, '[ap:RPT003]')


def test_with_none_landed_every_word_is_listed_and_reuse_writes_the_list_afresh_once(world):
    tree, clock = world['tree'], world['clock']
    tree.add('f1', '[ap:FOLLW1] ↪ Follow-up · make it short', 'result', '', at=minutes(1))
    opened(world)                                                              # RPT001 at 17:29
    assert words_of(note(world, '[ap:RPT001]')) == '\n'.join([
        H.WORDS, '', 'No report of this program has landed yet: all of his recorded follow-ups, rulings and steers in '
        'this program, newest first.', '- 2026-11-28 17:28 · [ap:FOLLW1] · follow-up · make it short'])
    tree.add('s1', f'[ap:STEER1] {STEER}', 'root', steer_record('Dan writes: and blue. (relayed by Manager-Session-999)'),
             at=minutes(5))
    clock['now'] = minutes(10)
    opened(world, brief='The writer died.', reuse='[ap:RPT001]', by='cc-second')
    page = note(world, '[ap:RPT001]')
    assert page.count(H.WORDS) == 1 and page.index(H.WORDS) < page.index('## Brief\n\nWhat the page is about.') < (
        page.index('## Brief · 2026-11-28 17:37 · opened by cc-second')) < page.index(H.BRIEFING)
    assert '\n- 2026-11-28 17:32 · [ap:STEER1] · steer, Dan writes · and blue.\n- 2026-11-28 17:28 · [ap:FOLLW1]' in page
    write_page(world)
    clock['now'] = minutes(20)
    landed(world, by='cc-second')                                              # landed at 17:47
    tree.add('f2', '[ap:FOLLW2] ↪ Follow-up · now the costs', 'result', '', at=minutes(25))
    clock['now'] = minutes(30)
    opened(world, brief='Update: the costs.', reuse='[ap:RPT001]', by='cc-third')
    page = note(world, '[ap:RPT001]')
    assert page.count(H.WORDS) == 1 and words_of(page) == '\n'.join([
        H.WORDS, '', 'Since [ap:RPT001] landed (2026-11-28 17:47), newest first: his recorded follow-ups, rulings and '
        'steers in this program.', '- 2026-11-28 17:52 · [ap:FOLLW2] · follow-up · now the costs', '',
        'Earlier, before it landed: 2026-11-28 17:32 [ap:STEER1] · 2026-11-28 17:28 [ap:FOLLW1]'])
    landed(world, by='cc-third')
    assert words_of(note(world, '[ap:RPT001]')) == words_of(page)                # land leaves the list as it is


def test_a_report_also_on_this_program_is_one_of_its_reports(world):
    tree, clock = world['tree'], world['clock']
    tree.add('other', '[ap:OTHER1] PROGRAM · Another #prog-root', 'session', '')
    tree.add('osub', '[ap:OSUB01] a page of the other program', 'other', '')
    run(ProgramCards().write(tree, '[ap:OTHER1]', by='launcher', purpose='Another.'))
    tree.add('f1', '[ap:FOLLW1] ↪ Follow-up · before it', 'result', '', at=minutes(1))
    opened(world, about='[ap:OSUB01]', under='[ap:SUBJ01]', also=['[ap:PROGAA]'])   # RPT001: its home is OTHER1
    write_page(world)
    clock['now'] = minutes(10)
    landed(world)                                                              # landed at 17:37
    clock['now'] = minutes(12)
    opened(world, name='Ours')                                                 # RPT002, at home here
    assert words_of(note(world, '[ap:RPT002]')).split('\n')[2:] == [
        'None since [ap:RPT001] landed (2026-11-28 17:37).', '', 'Earlier, before it landed: 2026-11-28 17:28 [ap:FOLLW1]']


def test_a_failed_gather_is_said_in_the_page_and_the_open_goes_on(world, monkeypatch):
    tree = world['tree']
    answer = tree.answer

    def no_tree(family, verb, params):                                         # the whole-tree read fails
        if (family, verb) == ('node', 'scry') and params.get('depth') is None:
            return {'success': False, 'error': {'code': 'root_not_in_cache', 'message': 'not in the cache'}}
        return answer(family, verb, params)
    monkeypatch.setattr(tree, 'answer', no_tree)
    assert opened(world)[0] == '🖼️ report [ap:RPT001] · The design · being written'
    words = words_of(note(world, '[ap:RPT001]'))
    assert words.startswith(f'{H.WORDS}\n\nNot gathered (node.scry failed: ') and words.endswith(
        '): find his follow-ups, rulings and recorded steers yourself (HTML REPORT [ap:JMH50D] section 2, item 3).')


# ----------------------------------------------------------------------------- land

def write_page(world, ident='RPT001', text=None):
    (folder(world, ident) / 'index.html').write_text(text if text is not None else PAGE.format(ident), encoding='utf-8')


def test_a_landing_end_to_end(world):
    opened(world, human=['[ap:HUMAN1]'])
    write_page(world)
    world['clock']['now'] += 1200
    before = int(world['repo'].git('rev-list', '--count', 'HEAD'))
    lines = landed(world)
    line = f"HTML report → The design · [ap:RPT001] · {ADDRESS.format('RPT001')}"
    sha = world['repo'].head()
    assert lines == [line, '⚠️ lead     none: no element with id="lead"; the card will show no explanation '
                     '(HTML REPORT [ap:JMH50D] §3 item 2)',
                     f'commit   {sha[:12]}', 'page     [ap:RPT001] · landed', f'card     [ap:PROGAA] · The design · '
                     f"[ap:RPT001] · {ADDRESS.format('RPT001')}", 'linked   For the human [ap:HUMAN1]',
                     'next     oc.sh card "[ap:PROGAA]" --result-file R --report "[ap:RPT001]"   (R holds the result; the done call names it)']
    assert int(world['repo'].git('rev-list', '--count', 'HEAD')) == before + 1
    assert world['repo'].head_message().startswith('RPT001 · HTML report · The design\n')
    page = note(world, '[ap:RPT001]')
    assert page.startswith('**HTML report** · landed 2026-11-28 17:49 · written by cc-writer, a fresh writer · trigger: stop\n')
    assert page.endswith(f'## Result\n\n{line}')
    assert note(world, '[ap:HUMAN1]') == f'What changed, in plain words.\n\n{line}\n\nFull record → [ap:SUBJ01]'
    card = ProgramCards().load('PROGAA')
    assert [{key: item[key] for key in ('id', 'name', 'address', 'created_at')}
            for item in card['reports']['items']] == [
                {'id': 'RPT001', 'name': 'The design', 'address': ADDRESS.format('RPT001'),
                 'created_at': world['created_at']}]
    row = report_row()
    assert row['state'] == 'landed' and row['landed_at'] == world['clock']['now']
    assert row['artifact_path'].endswith('/RPT001/index.html')
    assert row['html_sha256'] == hashlib.sha256((folder(world) / 'index.html').read_bytes()).hexdigest()


def test_a_second_landing_changes_nothing(world):
    opened(world, human=['[ap:HUMAN1]'])
    write_page(world)
    landed(world)
    tree, count = world['tree'], int(world['repo'].git('rev-list', '--count', 'HEAD'))
    snapshot, version = deepcopy(tree.nodes), report_row()['version']
    tree.calls.clear()
    lines = landed(world)
    assert not tree.writes() and tree.nodes == snapshot
    assert report_row()['version'] == version          # a no-op repeated landing writes no committed row
    assert int(world['repo'].git('rev-list', '--count', 'HEAD')) == count
    assert 'commit   none: nothing changed since the last one' in lines
    assert 'card     [ap:PROGAA] already lists it' in lines and 'linked   For the human [ap:HUMAN1] (already)' in lines


def test_sqlite_commit_precedes_every_semantic_workflowy_projection(world, monkeypatch):
    tree = world['tree']
    states = []
    answer = tree.answer

    def watched(family, verb, params):
        if (family, verb) == ('node', 'edit'):
            row = report_row()
            states.append(row['state'] if row else None)
        return answer(family, verb, params)

    monkeypatch.setattr(tree, 'answer', watched)
    opened(world, human=['[ap:HUMAN1]'])
    assert states and set(states) == {'open'}
    write_page(world)
    states.clear()
    landed(world)
    assert states and set(states) == {'landed'}


def test_an_unmigrated_engine_refuses_before_any_page_folder_or_mirror(world):
    from engine.prog import cards as cards_mod
    from engine.store import Store
    with Store.open() as store:
        with store.write('prog') as tx:
            tx.execute("DELETE FROM prog_cards_meta WHERE key = 'migrated_at'")
    tree = world['tree']
    tree.calls.clear()
    with pytest.raises(cards_mod.CardsNotMigrated):
        opened(world)
    assert not tree.writes()
    assert folder(world) is None                     # no report folder was made before the gate refused
    with Store.open() as store:
        assert store.read("SELECT COUNT(*) FROM prog_reports")[0][0] == 0


def test_the_cli_exits_75_before_minting_when_the_engine_is_not_migrated(world, monkeypatch, capsys):
    from engine.store import Store
    with Store.open() as store:
        with store.write('prog') as tx:
            tx.execute("DELETE FROM prog_cards_meta WHERE key = 'migrated_at'")

    class Context:
        async def __aenter__(self):
            return world['tree']

        async def __aexit__(self, *args):
            pass

    import oc_common
    monkeypatch.setattr(oc_common, 'WorkflowyHTTP', Context)
    tree = world['tree']
    tree.calls.clear()
    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'The design', '--trigger', 'stop']) == 75
    assert 'cards_migration_pending' in capsys.readouterr().err
    assert not tree.writes()


def test_a_stale_typed_version_rejects_the_landing_before_any_projection(world, monkeypatch):
    opened(world, human=['[ap:HUMAN1]'])
    write_page(world)
    stale = report_row()
    world['clock']['now'] += 60
    opened(world, reuse='[ap:RPT001]', brief='A concurrent taker.', by='cc-parallel')
    assert report_row()['version'] == stale['version'] + 1
    monkeypatch.setattr(H, '_typed_report', lambda ident: stale)
    tree = world['tree']
    tree.calls.clear()
    with pytest.raises(H.Refused) as refused:
        landed(world)
    message = str(refused.value)
    assert 'artifact step finished' in message and 'report metadata did not commit' in message
    assert world['repo'].head()[:12] in message          # the published artifact is reported, not lost
    assert not tree.writes()
    assert report_row()['state'] == 'writing' and report_row()['version'] == stale['version'] + 1


def test_a_stale_typed_version_refuses_a_reuse_before_projecting(world, monkeypatch):
    from engine.prog import ProgConflict
    opened(world)
    stale = report_row()
    world['clock']['now'] += 60
    opened(world, reuse='[ap:RPT001]', brief='A second taker.', by='cc-second')
    monkeypatch.setattr(H, '_typed_report', lambda ident: stale)
    tree = world['tree']
    tree.calls.clear()
    with pytest.raises(ProgConflict):
        opened(world, reuse='[ap:RPT001]', brief='A stale taker.', by='cc-third')
    assert not tree.writes()
    assert report_row()['briefs'][-1]['opened_by'] == 'cc-second'


def test_the_report_row_and_brief_history_are_typed_before_the_page_renders_them(world):
    opened(world, brief='What the page is about.', by='cc-taker')
    row = report_row()
    assert row['state'] == 'open' and row['title'] == 'The design' and row['home_program'] == '[ap:PROGAA]'
    assert row['about_ref'] == '[ap:SUBJ01]' and row['trigger_kind'] == 'stop'
    assert [(b['seq'], b['opened_by'], b['brief_text']) for b in row['briefs']] == [
        (1, 'cc-taker', 'What the page is about.')]
    world['clock']['now'] += 600
    opened(world, brief='The writer died.', reuse='[ap:RPT001]', by='cc-second')
    row = report_row()
    assert row['state'] == 'writing' and row['version'] == 2
    assert [(b['seq'], b['opened_by'], b['brief_text']) for b in row['briefs']] == [
        (1, 'cc-taker', 'What the page is about.'), (2, 'cc-second', 'The writer died.')]
    page = note(world, '[ap:RPT001]')
    assert page.index('## Brief\n\nWhat the page is about.') < page.index(
        '## Brief · 2026-11-28 17:39 · opened by cc-second\n\nThe writer died.') < page.index(H.BRIEFING)


def test_writer_result_provenance_and_artifact_digest_are_committed_on_landing(world):
    opened(world)
    write_page(world)
    page = world['tree'].nodes[world['tree'].resolve('[ap:RPT001]')]
    page['note'] += '\n\n## Result\n\nThe writer checked the numbers.'
    landed(world)
    row = report_row()
    assert row['briefs'][-1]['writer_result_text'] == 'The writer checked the numbers.'
    assert row['html_sha256'] == hashlib.sha256((folder(world) / 'index.html').read_bytes()).hexdigest()
    assert row['artifact_path'].endswith('/RPT001/index.html')


def test_a_failed_page_projection_is_repaired_on_the_next_landing(world, monkeypatch):
    opened(world)
    write_page(world)
    page = world['tree'].nodes[world['tree'].resolve('[ap:RPT001]')]
    page['note'] += '\n\n## Result\n\nThe writer checked the numbers.'
    call = H._call
    failed = {'done': False}

    async def lost(wf, family, verb, params):
        if ((family, verb) == ('node', 'edit') and params.get('node_handle') == '[ap:RPT001]'
                and not failed['done']):
            failed['done'] = True
            raise RuntimeError('the page write was lost')
        return await call(wf, family, verb, params)

    monkeypatch.setattr(H, '_call', lost)
    with pytest.raises(RuntimeError, match='the page write was lost'):
        landed(world)
    row = report_row()
    assert row['state'] == 'landed' and row['briefs'][-1]['writer_result_text'] == 'The writer checked the numbers.'
    assert note(world, '[ap:RPT001]').startswith('**HTML report** · being written since ')   # the head stayed stale
    assert note(world, '[ap:RPT001]').count('\n## Result\n') == 1
    version = row['version']
    page['name'] = '[ap:RPT001] ' + H.page_name(row['title']) + ' stale suffix #prog-html'
    lines = landed(world)                                  # the retry repairs the head, keeping the writer's Result
    assert 'page     [ap:RPT001] · updated' in lines
    assert note(world, '[ap:RPT001]').startswith('**HTML report** · landed ')
    assert note(world, '[ap:RPT001]').count('\n## Result\n') == 1
    assert 'The writer checked the numbers.' in note(world, '[ap:RPT001]')
    assert L.plain_title(page['name']) == H.page_name(row['title'])
    assert report_row()['version'] == version              # nothing new to commit, only the projection repaired


def test_a_relanding_without_a_new_writer_result_keeps_the_typed_provenance(world):
    opened(world)
    write_page(world)
    page = world['tree'].nodes[world['tree'].resolve('[ap:RPT001]')]
    page['note'] += '\n\n## Result\n\nThe writer checked the numbers.'
    landed(world)
    stored = report_row()['briefs'][-1]['writer_result_text']
    assert stored == 'The writer checked the numbers.'
    page['note'] = page['note'].split('\n\n## Result\n\n', 1)[0] + '\n\n## Result\n\n'   # no newly authored body
    world['clock']['now'] += 60
    tree = world['tree']
    version = report_row()['version']
    tree.calls.clear()
    landed(world)
    assert report_row()['version'] == version and report_row()['briefs'][-1]['writer_result_text'] == stored
    assert not tree.writes() and note(world, '[ap:RPT001]').count('\n## Result\n') == 1


def test_creation_metadata_is_the_typed_creation_not_reuse_or_publication(world):
    opened(world)
    created = report_row()['created_at']
    assert created == world['created_at']
    world['clock']['now'] += 86400
    opened(world, reuse='[ap:RPT001]')
    assert report_row()['created_at'] == created
    write_page(world)
    world['clock']['now'] += 86400
    landed(world)
    assert report_row()['created_at'] == created
    assert ProgramCards().load('PROGAA')['reports']['items'][0]['created_at'] == created


def test_under_report_creation_metadata_survives_a_card_sync(world):
    opened(world, under='[ap:SUBJ01]')
    page = world['tree'].nodes[world['tree'].resolve('[ap:RPT001]')]
    assert page['parent_id'] == 'result'
    cards = ProgramCards()
    typed = report_row()['created_at']
    assert cards.load('PROGAA')['reports']['items'][0]['created_at'] == typed
    healed = run(cards.sync(world['tree'], '[ap:PROGAA]'))
    assert healed['reports']['items'][0]['created_at'] == typed   # a typeless card read never invents a clock


def test_a_frozen_for_the_human_page_is_skipped_with_no_write_attempted(world):
    tree = world['tree']
    opened(world, human=['[ap:HUMAN1]'])
    tree.nodes['result']['name'] += ' #frozen'           # the page above it is frozen: so is it
    write_page(world)
    tree.calls.clear()
    lines = landed(world)
    assert 'skipped  For the human [ap:HUMAN1]: inside a frozen page ([ap:SUBJ01]), so nothing was tried' in lines
    assert not tree.writes('[ap:HUMAN1]') and ('live', 'read', '[ap:HUMAN1]') not in tree.calls
    assert 'Full record → [ap:SUBJ01]' == note(world, '[ap:HUMAN1]').split('\n\n')[-1]


@pytest.mark.parametrize('page,limit,message', [
    (None, None, 'index.html is missing or empty'), ('', None, 'index.html is missing or empty'),
    ('<title>The design</title> no identifier', None, 'does not show its own identifier [ap:RPT001]'),
    ('<p>[ap:RPT001]</p>', None, 'has no <title>'), (PAGE.format('RPT001'), 20, 'over 5 MB: index.html'),
])
def test_each_failed_check_publishes_nothing(world, monkeypatch, page, limit, message):
    opened(world)
    if page is not None:
        write_page(world, text=page)
    if limit:
        monkeypatch.setattr(L, 'ARTIFACT_LIMIT', limit)
    tree, count = world['tree'], int(world['repo'].git('rev-list', '--count', 'HEAD'))
    card = ProgramCards().load('PROGAA')
    tree.calls.clear()
    with pytest.raises(H.Refused, match=re.escape(message)):
        landed(world)
    assert not tree.writes() and int(world['repo'].git('rev-list', '--count', 'HEAD')) == count
    assert ProgramCards().load('PROGAA') == card


def test_mermaid_without_deterministic_ids_is_a_warning(world):
    opened(world)
    write_page(world, text=PAGE.format('RPT001') + '<script>mermaid.initialize({})</script>')
    assert '⚠️ Mermaid without deterministicIds: true (set it in mermaid.initialize)' in landed(world)


def test_a_busy_repository_queues_request_and_git_none_is_not_committed(world):
    from memory import gitwriter

    opened(world)
    write_page(world)
    repo = world['repo']
    mem_state = repo.path.parent / 'memory-state'
    with Repo(repo.path).foreground():
        with pytest.raises(gitwriter.Queued) as queued:
            landed(world, lock_wait=0)
        assert queued.value.identity == 'RPT001'
    assert report_row()['state'] == 'open' and report_row()['landed_at'] is None
    assert not repo.ls_files('programs')
    active_reqs = gitwriter.list_requests(mem_state)['active']
    assert len(active_reqs) == 1
    assert active_reqs[0]['kind'] == 'artifact'
    # Draining after the lock releases commits the queued artifact.
    gitwriter.MemoryWriter(repo.path, mem_state).drain_now()
    assert any(p.endswith('/RPT001/index.html') for p in repo.ls_files('programs'))
    world['tree'].nodes['root']['name'] += ' #git--none'
    lines = landed(world)
    assert 'commit   none: [ap:PROGAA] carries #git--none' in lines


def test_reuse_on_an_unlanded_and_on_a_landed_report(world):
    tree = world['tree']
    opened(world)
    world['clock']['now'] += 3600
    captures = len([c for c in tree.calls if c[:2] == ('anchor', 'point.capture')])
    lines = opened(world, brief='The writer died; the same page, again.', reuse='[ap:RPT001]', by='cc-second')
    assert lines[0] == '🖼️ report [ap:RPT001] · The design · being written'
    assert len([c for c in tree.calls if c[:2] == ('anchor', 'point.capture')]) == captures   # nothing minted
    page = note(world, '[ap:RPT001]')
    assert page.startswith('**HTML report** · being written since 2026-11-28 18:29 · opened by cc-second · trigger: stop')
    assert page.index('## Brief\n\nWhat the page is about.') < page.index(
        '## Brief · 2026-11-28 18:29 · opened by cc-second\n\nThe writer died') < page.index(H.BRIEFING)
    write_page(world)
    landed(world, by='cc-second')
    assert note(world, '[ap:RPT001]').startswith('**HTML report** · landed 2026-11-28 18:29 · written by cc-second, '
                                                 'the taker itself · trigger: stop\n')
    world['clock']['now'] += 3600
    opened(world, brief='Update: the second wave.', reuse='[ap:RPT001]', trigger='wave', by='cc-third')
    assert note(world, '[ap:RPT001]').split('\n', 1)[0] == (
        '**HTML report** · landed 2026-11-28 18:29 · written by cc-second, the taker itself · trigger: wave · '
        'being written since 2026-11-28 19:29')
    write_page(world, text=PAGE.format('RPT001') + '<p>updated</p>')
    world['clock']['now'] += 600
    lines = landed(world, by='cc-fourth')
    assert note(world, '[ap:RPT001]').split('\n', 1)[0] == (
        '**HTML report** · landed 2026-11-28 18:29 · written by cc-fourth, a fresh writer · trigger: wave · '
        'updated 2026-11-28 19:39')
    assert lines[-1].startswith('next     mention it in your next progress line')
    assert len(re.findall(r'^## Result$', note(world, '[ap:RPT001]'), re.M)) == 1   # one Result heading, kept


@pytest.mark.parametrize('body,adds_result', [
    ('## Result\nalready written', False),
    ('## Result · final\nalready written', False),
    ('```markdown\n## Result\nexample\n```', True),
    ('## Result\nold\n## PARTIAL\nunfinished', True),
    ('## Result\nold\n## Continuation\nresumed', True),
    ('**Result**\nnot a literal heading', True),
])
def test_land_uses_the_current_shared_result_not_an_example_or_old_marker(world, body, adds_result):
    opened(world)
    tree = world['tree']
    page = tree.nodes[tree.resolve('[ap:RPT001]')]
    head, _rest = H._split(page['note'])
    page['note'] = head + '\n\n' + body
    write_page(world)
    landed(world)
    _head, rest = H._split(page['note'])
    if adds_result:
        assert rest.strip().startswith(body)
        assert rest.strip() != body
        assert rest.rstrip().endswith(f"## Result\n\n{H.report_line('The design', 'RPT001', ADDRESS.format('RPT001'))}")
    else:
        assert rest.strip() == body


def test_the_cli_refuses_with_exit_1_and_bad_use_is_2(world, monkeypatch, capsys):
    class Context:
        async def __aenter__(self):
            return world['tree']

        async def __aexit__(self, *args):
            pass
    import oc_common
    monkeypatch.setattr(oc_common, 'WorkflowyHTTP', Context)
    monkeypatch.setattr('sys.stdin', __import__('io').StringIO('A brief.'))
    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'x' * 61, '--trigger', 'stop', '--brief-file', '-']) == 1
    assert capsys.readouterr().err.startswith('❌ --name is one line')
    with pytest.raises(SystemExit) as bad:
        H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'x', '--trigger', 'later', '--brief-file', '-'])
    assert bad.value.code == 2
    capsys.readouterr()
    monkeypatch.setenv('OC_CARD_BY', 'cc-cli')
    world['tree'].calls.clear()
    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'x', '--trigger', 'discretion']) == 1
    assert capsys.readouterr().err.startswith('❌ the brief is empty: a report at your discretion')
    assert not world['tree'].writes()
    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'The design', '--trigger', 'stop']) == 0   # no brief
    assert capsys.readouterr().out.split('\n', 1)[0] == '🖼️ report [ap:RPT001] · The design · being written'
    assert "## Brief\n\nNone was written. This is the program's own report (trigger: stop)" in note(world, '[ap:RPT001]')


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


def prepare_lead(world, body='<p>A <b>plain</b> explanation 💡.</p>'):
    opened(world)
    write_page(world, text=PAGE.format('RPT001') + f'<section id="lead">{body}</section>')
    return folder(world) / 'lead.json'


def warning(reason):
    return (f'⚠️ lead     none: {reason}; the card will show no explanation '
            '(HTML REPORT [ap:JMH50D] §3 item 2)')


def folder_bytes(path):
    return {file.relative_to(path).as_posix(): file.read_bytes() for file in path.rglob('*') if file.is_file()}


def test_lead_landing_writes_all_fields_in_the_page_commit_and_is_idempotent(world, monkeypatch):
    sidecar = prepare_lead(world)
    repo, tree = world['repo'], world['tree']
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
    data = {'schema': 1, 'markdown': md, 'chars': len(md), 'sha256': hashlib.sha256(raw).hexdigest(),
            'at': datetime.fromtimestamp(world['clock']['now'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    assert sidecar.read_bytes() == (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', data['at'])
    rel = sidecar.relative_to(repo.path).as_posix()
    assert rel in writes
    assert sorted(repo.git('show', '--format=', '--name-only', 'HEAD').split()) == [
        'manifest.json', rel.replace('lead.json', 'index.html'), rel]
    index = json.loads(repo.show('manifest.json'))
    assert index['artifacts']['RPT001']['repo_dir'] == sidecar.parent.relative_to(repo.path).as_posix()
    assert int(repo.git('rev-list', '--count', 'HEAD')) == before + 1
    assert not any('lead     none:' in line for line in lines)
    snapshot, head, payload = deepcopy(tree.nodes), repo.head(), sidecar.read_bytes()
    tree.calls.clear()
    writes.clear()
    world['clock']['now'] += 3600
    assert 'commit   none: nothing changed since the last one' in landed(world)
    assert repo.head() == head and sidecar.read_bytes() == payload and rel not in writes
    assert not tree.writes() and tree.nodes == snapshot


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
    assert warning('no element with id="lead"') in landed(world)
    assert not sidecar.exists() and rel not in world['repo'].ls_files(rel)
    assert f'D\t{rel}' in world['repo'].git('show', '--format=', '--name-status', 'HEAD')


@pytest.mark.parametrize('trigger', ['stop', 'wave', 'discretion', 'request'])
@pytest.mark.parametrize('body,reason', [
    ('', 'no element with id="lead"'),
    ('<section id="lead"><img alt="Not text"></section>', 'it has no usable text'),
], ids=['missing', 'empty'])
def test_ordinary_triggers_warn_and_remove_stale_leads(world, trigger, body, reason):
    opened(world, trigger=trigger)
    write_page(world, text=PAGE.format('RPT001') + body)
    sidecar = folder(world) / 'lead.json'
    sidecar.write_text('stale', encoding='utf-8')
    lines = landed(world)
    assert lines.count(warning(reason)) == 1 and not sidecar.exists()
    assert 'page     [ap:RPT001] · landed' in lines
    row = report_row()                       # an optional lead never blocks the typed landing
    assert row['state'] == 'landed' and row['html_sha256']


def test_a_converter_exception_is_a_warning_and_removes_a_stale_lead(world, monkeypatch):
    sidecar = prepare_lead(world)
    sidecar.write_text('stale', encoding='utf-8')
    message = 'The parser failed: ' + 'é' * 450

    def unreadable(html):
        raise RuntimeError(message)

    monkeypatch.setattr(H, 'lead_markdown', unreadable, raising=False)
    lines = landed(world)
    assert lines.count(warning(f'it could not be read ({message})')) == 1
    assert not sidecar.exists() and 'page     [ap:RPT001] · landed' in lines


@pytest.mark.parametrize('case,reason', [
    ('missing', 'no element with id="lead"'),
    ('empty', 'it has no usable text'),
    ('unreadable', 'it could not be read (The entire parser error.)'),
])
def test_desk_without_a_usable_lead_refuses_before_every_write(world, monkeypatch, case, reason):
    opened(world, trigger='desk', brief='Explain the question on this Desk card.', human=['[ap:HUMAN1]'])
    tree, repo = world['tree'], world['repo']
    write_page(world, text=PAGE.format('RPT001') + (
        '<section id="lead"><b></b><script>Not usable</script></section>' if case == 'empty' else ''))
    sidecar = folder(world) / 'lead.json'
    sidecar.write_bytes(b'An existing lead must stay byte-identical.\n')
    (sidecar.parent / 'picture.svg').write_text('<svg/>', encoding='utf-8')
    snapshot, nodes, card, head = folder_bytes(sidecar.parent), deepcopy(tree.nodes), ProgramCards().load('PROGAA'), repo.head()

    def unreadable(html):
        raise RuntimeError('The entire parser error.')

    if case == 'unreadable':
        monkeypatch.setattr(H, 'lead_markdown', unreadable, raising=False)
    tree.calls.clear()
    expected = (f'the page has no usable lead ({reason}): put a short standalone summary in one '
                '<section id="lead"> right under the head line (HTML REPORT [ap:JMH50D] §3 item 2); '
                'nothing was published')
    with pytest.raises(H.Refused) as refused:
        landed(world)
    assert str(refused.value) == expected
    assert folder_bytes(sidecar.parent) == snapshot and repo.head() == head and not repo.staged()
    assert not tree.writes() and tree.nodes == nodes and ProgramCards().load('PROGAA') == card
    assert report_row()['state'] == 'open' and report_row()['landed_at'] is None


def test_a_desk_lead_lands_with_the_desk_next_line(world):
    opened(world, trigger='desk', brief='Explain the question on this Desk card.')
    write_page(world, text=PAGE.format('RPT001') + '<section id="lead">!</section>')
    lines = landed(world)
    assert lines[-1] == 'next     nothing more: the Desk card shows it'
    assert json.loads((folder(world) / 'lead.json').read_text(encoding='utf-8'))['markdown'] == '!'
    assert report_row()['state'] == 'landed'


def test_busy_landing_queues_lead_only_written_under_writer_lock(world):
    from memory import gitwriter

    sidecar = prepare_lead(world)
    repo, head = world['repo'], world['repo'].head()
    mem_state = repo.path.parent / 'memory-state'
    with Repo(repo.path).foreground():
        with pytest.raises(gitwriter.Queued) as queued:
            landed(world, lock_wait=0)
        assert queued.value.identity == 'RPT001'
    # S10.2: lead.json is written ONLY under writer.lock, never before the lock; the report is not landed.
    assert report_row()['state'] == 'open'
    assert not sidecar.exists()
    assert repo.head() == head
    gitwriter.MemoryWriter(repo.path, mem_state).drain_now()
    assert json.loads(sidecar.read_text(encoding='utf-8'))['markdown'] == 'A **plain** explanation 💡.'
    assert repo.head() != head


def test_busy_lead_removal_is_queued_and_committed_on_next_drain(world):
    from memory import gitwriter

    opened(world)
    write_page(world)
    repo = world['repo']
    sidecar = folder(world) / 'lead.json'
    sidecar.write_text('{"schema": 1, "markdown": "The former lead."}\n', encoding='utf-8')
    ex = H._exporter()
    with Repo(repo.path).foreground():
        ex.commit_artifact(sidecar.parent, title='The design', reason='A previously landed lead.')
    rel, head = sidecar.relative_to(repo.path).as_posix(), repo.head()
    write_page(world, text=PAGE.format('RPT001') + '<p>The page no longer has a marked lead.</p>')
    with Repo(repo.path).foreground():
        with pytest.raises(gitwriter.Queued):
            landed(world, lock_wait=0)
    # S10.2: lead.json removal rides the durable request and happens only under writer.lock.
    assert sidecar.exists() and rel in repo.ls_files(rel) and repo.head() == head
    lines = landed(world)
    assert warning('no element with id="lead"') in lines
    assert not sidecar.exists() and repo.head() != head and rel not in repo.ls_files(rel)
    changes = repo.git('show', '--format=', '--name-status', 'HEAD').splitlines()
    assert sorted(changes) == sorted([f'M\t{rel.replace("lead.json", "index.html")}', f'D\t{rel}'])


def test_git_none_maintains_and_removes_the_lead_without_committing(world):
    sidecar = prepare_lead(world)
    world['tree'].nodes['root']['name'] += ' #git--none'
    repo, head = world['repo'], world['repo'].head()
    lines = landed(world)
    assert sidecar.is_file() and repo.head() == head
    assert 'commit   none: [ap:PROGAA] carries #git--none' in lines
    write_page(world)
    landed(world)
    assert not sidecar.exists() and repo.head() == head


@pytest.mark.parametrize('operation', ['write', 'remove'])
def test_sidecar_file_errors_propagate_before_publication(world, monkeypatch, operation):
    sidecar = prepare_lead(world)
    tree, repo, head = world['tree'], world['repo'], world['repo'].head()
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
    tree.calls.clear()
    with pytest.raises(OSError, match='The sidecar cannot be'):
        landed(world)
    assert repo.head() == head and not repo.staged() and not tree.writes()
    assert report_row()['state'] == 'open' and report_row()['landed_at'] is None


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


def test_page_conversion_decodes_invalid_utf8_but_hashes_raw_bytes(world):
    sidecar = prepare_lead(world)
    raw = (PAGE.format('RPT001') + '<section id="lead">A replacement: ').encode('utf-8') + b'\xff</section>'
    (sidecar.parent / 'index.html').write_bytes(raw)
    landed(world)
    data = json.loads(sidecar.read_text(encoding='utf-8'))
    assert data['sha256'] == hashlib.sha256(raw).hexdigest() and data['markdown'] == 'A replacement: �'


def test_desk_open_requires_a_brief_and_accepts_one(world):
    world['tree'].calls.clear()
    with pytest.raises(H.Refused, match='the brief is empty'):
        opened(world, trigger='desk', brief='')
    assert not world['tree'].writes()
    opened(world, trigger='desk', brief='Explain the question on this Desk card.')
    assert report_row()['trigger_kind'] == 'desk'
    assert note(world, '[ap:RPT001]').startswith('**HTML report** · being written since ')
    assert H._next('desk', {}, 'RPT001', '') == 'nothing more: the Desk card shows it'


def test_the_cli_accepts_desk_and_documents_its_required_brief(world, monkeypatch, capsys):
    class Context:
        async def __aenter__(self):
            return world['tree']

        async def __aexit__(self, *args):
            pass

    import oc_common
    monkeypatch.setattr(oc_common, 'WorkflowyHTTP', Context)
    assert 'request|desk' in H.__doc__
    with pytest.raises(SystemExit) as help_exit:
        H.parser().parse_args(['open', '--help'])
    assert help_exit.value.code == 0
    help_text = ' '.join(capsys.readouterr().out.split())
    assert 'required at discretion, request and desk' in help_text
    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'The question', '--trigger', 'desk']) == 1
    assert 'the brief is empty' in capsys.readouterr().err
    monkeypatch.setattr('sys.stdin', __import__('io').StringIO('Explain the question on this Desk card.'))
    assert H.main(['open', '--about', '[ap:SUBJ01]', '--name', 'The question',
                   '--trigger', 'desk', '--brief-file', '-']) == 0
    assert '🖼️ report [ap:RPT001] · The question · being written' in capsys.readouterr().out
