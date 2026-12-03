"""oc.sh html, the door of an HTML report (page D §3, P3): an in-memory Workflowy with the daemon's reply shapes, the real
card store, and a real nexus-data repository in a temporary folder. No daemon, no tab, no live program."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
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
            parent = self.resolve(params['parent_handle'])
            nid = f'{len(self.nodes):08x}-0000-4000-8000-000000000000'
            name = params['name'] + ''.join(f' #{t}' for t in params.get('tags') or [])
            reply = {'success': True, 'detail': {'root_node_ids': [nid]}}
            if params.get('ap_id') == 'auto':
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
    tree = Tree()
    tree.add('session', 'Manager-Session-999 #wfy-ns--local')
    root = tree.add('root', '[ap:PROGAA] ⚡ QUICK PROGRAM · A scratch program #wfy-ns--local #prog-root', 'session', QUICK)
    tree.add('result', '[ap:SUBJ01] ⚖️ RESULT · the leg #prog-result', root, 'the leg')
    tree.add('human', '[ap:HUMAN1] 🗣️ For the human · the leg #prog-human', 'result',
             'What changed, in plain words.\n\nFull record → [ap:SUBJ01]')
    tree.add('elsewhere', '[ap:ELSEAA] my own result page', 'session')
    run(ProgramCards().write(tree, '[ap:PROGAA]', by='launcher', purpose='A scratch program.'))
    clock = {'now': T0 + 100}
    return {'tree': tree, 'repo': repo, 'seal': seal, 'clock': clock}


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


# ----------------------------------------------------------------------------- open

def test_open_on_a_live_home_makes_the_page_its_folder_and_the_card_line(world):
    lines = opened(world, human=['[ap:HUMAN1]'])
    quick = 'programs/2026/11/quick/28--PROGAA--a-scratch-program/artifacts/RPT001'
    assert lines == ['🖼️ report [ap:RPT001] · The design · being written',
                     f"folder   {world['repo'].path / quick}", f"address  {ADDRESS.format('RPT001')}",
                     f'start    bash {H.HERE / "oc_seat.sh"} quick --agent quick-opus55-xhigh --socket "[ap:RPT001]" '
                     '--program "[ap:PROGAA]" --no-map --row RESEARCH.explain --no-wait',
                     f'land     bash {H.HERE / "oc.sh"} html land "[ap:RPT001]"']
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
    assert card['reports']['items'] == [{'id': 'RPT001', 'name': 'The design', 'since': '17:29', 'created_at': page['createdAt']}]
    assert page['createdAt'] == T0 != world['clock']['now'], 'creation is not the opener clock'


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
    assert lines == [line, f'commit   {sha[:12]}', 'page     [ap:RPT001] · landed', f'card     [ap:PROGAA] · The design · '
                     f"[ap:RPT001] · {ADDRESS.format('RPT001')}", 'linked   For the human [ap:HUMAN1]',
                     'next     oc.sh card "[ap:PROGAA]" --result-file R --report "[ap:RPT001]"   (R holds the result; the done call names it)']
    assert int(world['repo'].git('rev-list', '--count', 'HEAD')) == before + 1
    assert world['repo'].head_message().startswith('RPT001 · HTML report · The design\n')
    page = note(world, '[ap:RPT001]')
    assert page.startswith('**HTML report** · landed 2026-11-28 17:49 · written by cc-writer, a fresh writer · trigger: stop\n')
    assert page.endswith(f'## Result\n\n{line}')
    assert note(world, '[ap:HUMAN1]') == f'What changed, in plain words.\n\n{line}\n\nFull record → [ap:SUBJ01]'
    card = ProgramCards().load('PROGAA')
    assert card['reports']['items'] == [{'id': 'RPT001', 'name': 'The design', 'address': ADDRESS.format('RPT001'), 'created_at': T0}]


def test_a_second_landing_changes_nothing(world):
    opened(world, human=['[ap:HUMAN1]'])
    write_page(world)
    landed(world)
    tree, count = world['tree'], int(world['repo'].git('rev-list', '--count', 'HEAD'))
    snapshot = deepcopy(tree.nodes)
    tree.calls.clear()
    lines = landed(world)
    assert not tree.writes() and tree.nodes == snapshot
    assert int(world['repo'].git('rev-list', '--count', 'HEAD')) == count
    assert 'commit   none: nothing changed since the last one' in lines
    assert 'card     [ap:PROGAA] already lists it' in lines and 'linked   For the human [ap:HUMAN1] (already)' in lines


def test_creation_metadata_is_the_report_node_not_reuse_or_publication(world):
    opened(world)
    page = world['tree'].nodes[world['tree'].resolve('[ap:RPT001]')]
    created = page['createdAt']
    world['clock']['now'] += 86400
    opened(world, reuse='[ap:RPT001]')
    assert ProgramCards().load('PROGAA')['reports']['items'][0]['created_at'] == created
    write_page(world)
    world['clock']['now'] += 86400
    landed(world)
    assert ProgramCards().load('PROGAA')['reports']['items'][0]['created_at'] == created


def test_under_report_creation_metadata_survives_a_card_sync(world):
    opened(world, under='[ap:SUBJ01]')
    page = world['tree'].nodes[world['tree'].resolve('[ap:RPT001]')]
    assert page['parent_id'] == 'result'
    cards = ProgramCards()
    assert cards.load('PROGAA')['reports']['items'][0]['created_at'] == page['createdAt']
    healed = run(cards.sync(world['tree'], '[ap:PROGAA]'))
    assert healed['reports']['items'][0]['created_at'] == page['createdAt']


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


def test_a_busy_repository_is_a_warning_and_git_none_is_not_committed(world):
    opened(world)
    write_page(world)
    holder = Repo(world['repo'].path).lock()
    try:
        lines = landed(world, lock_wait=0)
    finally:
        holder.unlock()
    assert "⚠️ commit   nexus-data is busy: run land again to commit it (the program's next export also takes it)" in lines
    assert 'page     [ap:RPT001] · landed' in lines and not world['repo'].ls_files('programs')
    world['tree'].nodes['root']['name'] += ' #git--none'
    lines = landed(world)
    assert 'commit   none: [ap:PROGAA] carries #git--none' in lines and not world['repo'].ls_files('programs')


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
