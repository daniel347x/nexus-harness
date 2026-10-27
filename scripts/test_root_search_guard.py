"""The root-search guard (docs/root-search-guard.md) against the shared vectors, plus its message and doubt rules.

The held OpenCode port (branch feat/root-search-guard-2) must pass the same vectors before it ships."""
import json
from pathlib import Path

import pytest

from claude_headless.root_search import Env, judge

VECTORS = json.loads((Path(__file__).parent / 'fixtures/root_search_vectors.json').read_text(encoding='utf-8'))
ENV = VECTORS['environment']


def expand(value):
    if isinstance(value, str):
        return value.replace('@REPOS@', ENV['repos_root']).replace('@HOME@', ENV['home'])
    if isinstance(value, dict):
        return {expand(key): expand(item) for key, item in value.items()}
    if isinstance(value, list):
        return [expand(item) for item in value]
    return value


REPOS = set(expand(ENV['repos']))
FOLDERS = expand(ENV['folders'])


def fixture_env(**kwargs):
    return Env(home=ENV['home'], repos=ENV['repos_root'], is_repo=lambda path: path in REPOS,
               listdir=kwargs.get('listdir', lambda path: FOLDERS.get(path, [])))


@pytest.mark.parametrize('vector', VECTORS['vectors'], ids=[v['id'] for v in VECTORS['vectors']])
def test_shared_vectors(vector):
    vector = expand(vector)
    refusal = judge(vector['tool'], vector['input'], vector['cwd'], fixture_env(), shell_cwd=vector.get('shell_cwd'))
    assert ('refuse' if refusal else 'allow') == vector['expect'], vector['why']
    if refusal and 'root' in vector:
        assert refusal.root == vector['root']
    if 'message' in vector:
        assert refusal.message == vector['message']


def test_message_names_the_piece_why_and_the_subfolders_to_use():
    command = expand('cd @REPOS@/opencode-companion && git status --short; grep -rn "ROLE UNKNOWN" --include=*.py . | head')
    refusal = judge('Bash', {'command': command}, None, fixture_env())
    assert refusal.piece == 'grep -rn "ROLE UNKNOWN" --include=*.py .'
    assert refusal.root_kind == 'repository' and refusal.command == 'grep -r'
    text = refusal.message
    assert '`grep -rn "ROLE UNKNOWN" --include=*.py .`' in text
    assert 'root of the repository opencode-companion' in text and 'ignores .gitignore' in text
    listed = text.split('opencode-companion holds: ', 1)[1].split(')', 1)[0].split(', ')
    assert listed == ['agents', 'chrome-extension', 'config', 'docs', 'packages', 'plugins', 'proxy', 'scripts',
                      'transcription-pane']  # tmp, node_modules and .git are never offered
    assert 'Grep tool' in text and 'Nothing in this command ran.' in text


def test_glob_and_grep_tool_messages():
    env = fixture_env()
    glob = judge('Glob', {'pattern': '**/quick-worker/AGENTS.md', 'path': expand('@REPOS@/opencode-companion')}, None, env)
    assert 'whatever the pattern' in glob.message and 'Set `path` to the subfolder' in glob.message
    assert 'rg --files' in glob.message and 'Nothing in this command ran' not in glob.message
    grep = judge('Grep', {'pattern': 'foo', 'path': expand('@REPOS@')}, None, env)
    assert grep.root_kind == 'fixed' and grep.walk == 'ignore-aware'
    assert 'searches every repository' in grep.message and 'one repository' in grep.message


def test_record_carries_what_the_host_stores():
    refusal = judge('Bash', {'command': expand('grep -rn foo @REPOS@/quick-worker')}, None, fixture_env())
    assert set(refusal.record()) == {'tool', 'piece', 'command', 'walk', 'root', 'root_kind', 'message'}


def test_a_long_piece_is_shortened_in_the_message():
    command = expand('grep -rn ' + 'x' * 400 + ' @REPOS@/opencode-companion')
    refusal = judge('Bash', {'command': command}, None, fixture_env())
    assert refusal and '…`' in refusal.message and len(refusal.message) < 900


def test_listing_failure_still_refuses_without_folders():
    def broken(path):
        raise PermissionError(path)
    refusal = judge('Bash', {'command': expand('cd @REPOS@/opencode-companion && find .')}, None,
                    fixture_env(listdir=broken))
    assert refusal and 'holds:' not in refusal.message


@pytest.mark.parametrize('tool, tool_input', [
    ('Bash', None), ('Bash', {'command': 7}), ('Bash', {}), ('Grep', {'pattern': 'x', 'path': 5}),
    ('Glob', {'pattern': None}), (None, {'command': 'grep -r x /'}),
])
def test_malformed_input_allows(tool, tool_input):
    assert judge(tool, tool_input, None, fixture_env()) is None


def test_an_error_inside_the_check_allows():
    def explode(path):
        raise RuntimeError('probe failed')
    env = Env(home=ENV['home'], repos=ENV['repos_root'], is_repo=explode)
    assert judge('Bash', {'command': 'cd /mnt/c/tmp && grep -rn foo .'}, None, env) is None
    assert judge('Grep', {'pattern': 'x', 'path': '/mnt/c/tmp'}, None, env) is None


def test_deep_nesting_is_doubt_and_allows():
    command = 'grep -rn foo /'
    for _ in range(10):
        command = 'bash -c ' + json.dumps(command)
    assert judge('Bash', {'command': command}, None, fixture_env()) is None


def test_real_filesystem_probe_finds_a_git_dir_and_a_worktree_file(tmp_path):
    (tmp_path / 'repo/.git').mkdir(parents=True)
    (tmp_path / 'worktree').mkdir()
    (tmp_path / 'worktree/.git').write_text('gitdir: elsewhere\n')
    env = Env(home='/nonexistent-home/user')  # a parent of $HOME is a root: keep tmp_path clear of it
    for name in ('repo', 'worktree'):
        refusal = judge('Bash', {'command': f'cd {tmp_path / name} && grep -rn foo .'}, None, env)
        assert refusal and refusal.root_kind == 'repository'
    assert judge('Bash', {'command': f'cd {tmp_path} && grep -rn foo .'}, None, env) is None
