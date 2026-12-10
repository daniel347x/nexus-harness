"""Tests for oc_tripwire (the sentinel tripwire) and its hooks in oc_steer and oc_history.

No test deletes a file: a delete event is fed to the watcher synthetically; a real one is a move. Real processes are
only ones a test starts itself, frozen within a scope of the test's own process tree.
"""
import asyncio
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oc_tripwire as tw  # noqa: E402


def make_cfg(tmp_path, **extra):
    data = {'mode': 'halt', 'user': os.environ.get('USER') or 'daniel347x', 'state_dir': str(tmp_path / 'state'),
            'folders': [str(tmp_path / 'home'), str(tmp_path / 'home' / '.config')], **extra}
    path = tmp_path / 'cfg.toml'
    path.write_text(f'mode = "{data["mode"]}"\n')
    return tw.Config(str(path), data)


@pytest.mark.parametrize('argv,want', [
    (['rm', '-rf', '/home/x'], 'rm -r'),
    (['/usr/bin/rm', '-r', 'dir'], 'rm -r'),
    (['rm', '--recursive', 'dir'], 'rm -r'),
    (['rm', '-f', 'file'], None),
    (['find', '/x', '-name', '*.tmp', '-delete'], 'find -delete'),
    (['find', '/x', '-exec', '/bin/rm', '{}', ';'], 'find -delete'),
    (['find', '/x', '-name', 'y'], None),
    (['python3', '-c', 'import shutil; shutil.rmtree(p)'], 'rmtree'),
    (['/bin/bash', '-c', 'cd /x && rm -rf "$HOME"'], 'shell rm -r'),
    (['bash', '-c', 'echo firm -rf'], None),
    (['git', 'clean', '-fdx'], 'git clean'),
    (['rsync', '-a', '--delete', 'a/', 'b/'], 'rsync --delete'),
    (['rmdir', '-p', 'a/b/c'], 'rmdir -p'),
    (['sleep', '600'], None),
])
def test_is_deleter_reads_argv_structurally(argv, want):
    assert tw.is_deleter(argv) == want


def test_rule_matches_exe_glob_and_path_suffix_only():
    rule = {'name': 'claude host', 'exe': 'python*', 'args': ['/scripts/claude_host.py']}
    assert tw.rule_matches(rule, ['/usr/bin/python3', '/repo/scripts/claude_host.py', '--socket-path', 'x'])
    assert not tw.rule_matches(rule, ['/usr/bin/grep', 'x', '/repo/scripts/claude_host.py'])   # exe must match
    assert not tw.rule_matches(rule, ['python3', 'scripts/claude_host.py'])                      # suffix needs the /
    assert tw.rule_matches({'exe': 'opencode', 'args': ['serve']}, ['/h/.opencode/bin/opencode', 'serve', '--service'])
    assert not tw.rule_matches({'exe': 'opencode', 'args': ['serve']}, ['opencode', 'attach'])
    assert not tw.rule_matches({}, ['anything'])


def test_set_mode_text_keeps_comments_and_refuses_bad_modes():
    text = '# keep me\nmode = "observe"\nfolders = ["/x"]\n'
    out = tw.set_mode_text(text, 'halt')
    assert out == '# keep me\nmode = "halt"\nfolders = ["/x"]\n'
    with pytest.raises(ValueError):
        tw.set_mode_text(text, 'panic')


def P(pid, ppid, *argv, uid=1000):
    return tw.Proc(pid, ppid, uid, str(pid), 'S', list(argv))


def test_plan_freeze_takes_tool_trees_parents_first_and_spares_services(tmp_path):
    cfg = make_cfg(tmp_path)
    procs = {p.pid: p for p in [
        P(10, 1, 'python3', '/r/scripts/claude_host.py'),
        P(11, 10, '/h/.local/bin/claude', '-p'),
        P(12, 11, '/usr/bin/python3', '/r/scripts/claude_context_mcp.py'),
        P(13, 11, '/bin/bash', '-c', 'rm -rf /home/x'),
        P(14, 13, 'rm', '-rf', '/home/x'),
        P(20, 1, '/h/.opencode/bin/opencode', 'serve', '--service'),
        P(21, 20, 'bash'),
        P(22, 21, 'sleep', '9'),
        P(23, 20, '/h/.cache/opencode/bin/opencode-pty/0.6.0/opencode-pty', 'daemon', '--runtime-dir', 'x'),
        P(24, 23, 'bash'),
        P(25, 24, 'rm', '-rf', '/home/x'),
        P(30, 1, 'python3', '/r/transcription-pane/server.py'),
        P(31, 30, 'bash', '/r/scripts/oc.sh', 'claude_accounts', 'status'),
        P(32, 30, '/v/python', '-X', 'utf8', '/r/scripts/oc_history.py', 'sweep'),
        P(40, 1, 'python3', '/r/proxy/oc_payload_proxy.py'),
        P(50, 13, '/h/.local/bin/claude', '-p', '--nested'),     # a claude run BY a tool: frozen with its tool
    ]}
    targets, layout = tw.plan_freeze(procs, cfg, [str(tmp_path)], own={999}, walkers=False)
    order = [t['pid'] for t in targets]
    assert set(order) == {13, 14, 50, 21, 22, 24, 25, 32}          # the pty daemon (23) runs on, its shells freeze
    assert order.index(13) < order.index(14) and order.index(13) < order.index(50) and order.index(21) < order.index(22)
    assert {r['pid'] for r in layout['roots']} == {11, 20}
    assert {s['pid'] for s in layout['services']} == {10, 30, 40}
    assert next(t for t in targets if t['pid'] == 32)['why'].startswith('history sweep under manager app')


def test_plan_freeze_never_includes_its_own_tree(tmp_path):
    cfg = make_cfg(tmp_path)
    procs = {p.pid: p for p in [P(11, 1, 'claude'), P(12, 11, 'bash'), P(13, 12, 'python3', 'watcher')]}
    targets, _ = tw.plan_freeze(procs, cfg, [], own={13}, walkers=False)
    assert [t['pid'] for t in targets] == [12]


@pytest.fixture
def own_tree(tmp_path):
    """A dummy agent tree started by this test: claude → bash → sleep, plus an rm-shaped walker outside it."""
    started = []
    zone = tmp_path / 'home' / '.config'
    zone.mkdir(parents=True)
    spec = tmp_path / 'spec.py'
    spec.write_text('import os, sys, subprocess, time\n'
                    'if sys.argv[1] == "session":\n'
                    '    subprocess.Popen(["bash", "-I", sys.argv[0], "tool"], executable="/usr/bin/python3")\n'
                    'elif sys.argv[1] == "tool":\n'
                    '    subprocess.Popen(["sleep", "-I", sys.argv[0], "leaf"], executable="/usr/bin/python3")\n'
                    'elif sys.argv[1] == "walker":\n'
                    f'    os.chdir({str(zone)!r}); fd = os.open({str(zone)!r}, os.O_RDONLY | os.O_DIRECTORY)\n'
                    'time.sleep(120)\n')
    py = '/usr/bin/python3'
    started.append(subprocess.Popen(['claude', '-I', str(spec), 'session'], executable=py))
    started.append(subprocess.Popen(['rm', '-I', str(spec), 'walker', '-rf', str(zone)], executable=py))
    time.sleep(1.0)
    yield started, zone
    procs = tw.scan()
    kids = tw.children_index(procs)
    for p in started:
        for pid in tw.descendants(p.pid, kids) + [p.pid]:
            try:
                os.kill(pid, signal.SIGCONT)
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass


def test_freeze_stops_the_shell_and_its_children_and_the_walker(tmp_path, own_tree):
    started, zone = own_tree
    cfg = make_cfg(tmp_path, drill={'scope_pid': os.getpid()})
    new, layout = tw.freeze(cfg, [str(zone)], own=set())   # the scope root itself is never in its universe
    by_argv = {f['argv'].split()[0]: f for f in new}
    assert set(by_argv) == {'bash', 'sleep', 'rm'}            # the tool shell, its child, the walker; never claude
    for f in new:
        assert tw.read_proc(f['pid']).state == 'T'
    assert by_argv['bash']['pid'] < by_argv['sleep']['pid'] or by_argv['bash']['frozen_at'] <= by_argv['sleep']['frozen_at']
    assert tw.read_proc(started[0].pid).state != 'T'
    culprits = tw.name_culprits(new, [str(zone)])
    assert culprits[0]['pid'] == started[1].pid and 'runs rm -r' in culprits[0]['reasons']


def test_watcher_classifies_moves_deletes_and_folder_loss(tmp_path):
    cfg = make_cfg(tmp_path)
    for f in cfg.folders:
        os.makedirs(f, exist_ok=True)
        open(cfg.sentinel(f), 'w').write('x')
    w = tw.Watcher(cfg)
    caught = []
    w.trip = lambda trips: caught.extend(trips)
    w.rearm()
    armed = json.load(open(os.path.join(cfg.state_dir, 'armed.json')))
    assert all(r['present'] and r['folder_watched'] and r['sentinel_watched'] for r in armed['sentinels'])
    os.rename(cfg.sentinel(cfg.folders[1]), str(tmp_path / 'aside'))
    w.handle(w.ino.read(2.0), time.time())
    assert [(c['folder'], c['how']) for c in caught] == [(cfg.folders[1], 'moved away')]
    wd = w.paths[cfg.folders[0]]
    w.handle([(wd, tw.IN_DELETE, cfg.name)], time.time())                      # a delete, fed synthetically
    w.handle([(wd, tw.IN_DELETE_SELF, '')], time.time())
    assert [c['how'] for c in caught[1:]] == ['deleted', 'its folder deleted']
    w.handle([(wd, tw.IN_CREATE, 'unrelated-file'), (wd, tw.IN_DELETE, 'unrelated-file')], time.time())
    assert len(caught) == 3                                                     # other names never trip


def test_watcher_rearms_a_folder_that_comes_back(tmp_path):
    cfg = make_cfg(tmp_path, folders=[str(tmp_path / 'home' / 'later')])
    os.makedirs(tmp_path / 'home')
    w = tw.Watcher(cfg)
    w.trip = lambda trips: None
    w.rearm()
    assert any(('pending', cfg.folders[0]) in r for r in w.roles.values())
    os.makedirs(cfg.folders[0])
    w.handle(w.ino.read(2.0), time.time())
    assert ('folder', cfg.folders[0]) in w.roles.get(cfg.folders[0], set())


def incident(cfg):
    return {'id': '20261124T000000Z', 'mode': 'halt', 'record_path': '/var/lib/oc-tripwire/incidents/x.json',
            'trips': [{'path': '/home/u/.ssh/' + tw.SENTINEL_NAME, 'how': 'deleted', 'at': 'T'}],
            'frozen': [{'pid': 5, 'argv': 'rm -rf /home/u', 'start': '1'}],
            'culprits': [{'pid': 5, 'argv': 'rm -rf /home/u', 'reasons': ['runs rm -r'], 'ids': {'claude': 'cc-x'},
                          'tool_command': 'bash -c rm -rf "$HOME"'}],
            'interrupts': {'claude': {'interrupted': [{'execution_id': 'cc-x'}],
                                      'sessions': {'cc-x': {'role': 'worker', 'program': '[ap:P]'}}},
                           'opencode': {'interrupted': []}},
            'timers': {'stopped': [{'unit': 'wsl-backup-15m.timer'}], 'frozen': []}}


def test_real_trip_message_carries_dans_ruling_and_drill_authorizes_nothing(tmp_path):
    cfg = make_cfg(tmp_path)
    title, text, message = tw.compose_messages(cfg, incident(cfg))
    assert title == 'SENTINEL TRIPWIRE · HALT' and len(text) <= 1500
    assert tw.FOLLOW_UP in message and tw.DAN_WORDS in message and len(message) < 8000
    assert '--fork-self' in message and '--forklift' in message and 'claude-opus-5-5' in message and '--variant max' in message
    assert 'cc-x' in message and 'program [ap:P]' in message and 'wsl-backup-15m.timer' in message
    cfg.drill = True
    title, _, drill = tw.compose_messages(cfg, incident(cfg))
    assert title.startswith('DRILL') and 'THIS IS A DRILL' in drill and 'authorizes nothing' in drill
    assert tw.DAN_WORDS not in drill and '--fork-self' not in drill


def test_halt_in_force_fails_open(tmp_path):
    path = tmp_path / 'state.json'
    assert tw.halt_in_force(str(path)) is None
    path.write_text('{not json')
    assert tw.halt_in_force(str(path)) is None
    path.write_text(json.dumps({'state': 'armed'}))
    assert tw.halt_in_force(str(path)) is None
    path.write_text(json.dumps({'state': 'halted', 'incident': 'X', 'since': 'S'}))
    assert 'halt X' in tw.halt_in_force(str(path))


def test_history_sweep_reads_the_halt(tmp_path, monkeypatch):
    import oc_history
    path = tmp_path / 'state.json'
    path.write_text(json.dumps({'state': 'halted', 'incident': 'X', 'since': 'S'}))
    monkeypatch.setenv(tw.STATE_ENV, str(path))
    assert 'halt X' in oc_history.tripwire_halt()
    monkeypatch.setenv(tw.STATE_ENV, str(tmp_path / 'missing.json'))
    assert oc_history.tripwire_halt() is None


def test_steer_tripwire_label_stamp_and_refusals(tmp_path, capsys):
    import oc_steer
    msg = oc_steer.compose('Sentinel went.', False, None, sender=oc_steer.TRIPWIRE_SENDER)
    assert msg == 'Sentinel tripwire writes: Sentinel went. (from Sentinel tripwire, not Dan)'
    m = oc_steer.LABEL_HEAD.match(msg)
    assert m and m.group('sender') == 'Sentinel tripwire' and m.group('kind') == 'writes'
    assert oc_steer.LABEL_TAIL.search(msg).group('from') == 'Sentinel tripwire'
    args = oc_steer.build_parser().parse_args(['--tripwire', '--asks', '--file', 'x.md', '[ap:P]'])
    assert asyncio.run(oc_steer.run(args)) == 1
    args = oc_steer.build_parser().parse_args(['--manager', '--tripwire', '--rules', '--file', 'x.md'])
    assert asyncio.run(oc_steer.run(args)) == 1
    assert capsys.readouterr().out.count('REFUSED: --tripwire') == 2


# ----- the E: side (Leg 2): config, trip door, place, status, install

def test_to_windows_and_windows_config(tmp_path):
    assert tw.to_windows('/mnt/e/__a/__b/.git') == 'E:\\__a\\__b\\.git' and tw.to_windows('/mnt/c') == 'C:\\'
    with pytest.raises(ValueError):
        tw.to_windows('/home/x')
    cfg = make_cfg(tmp_path, windows_folders=['/mnt/e/__a/__repos'], windows_dir=str(tmp_path / 'win'), distro='Ubuntu')
    w = tw.windows_config(cfg)
    assert w['folders'] == ['E:\\__a\\__repos'] and w['sentinel_name'] == '+OC-SENTINEL-DO-NOT-DELETE'
    assert w['trip_command'][:5] == ['wsl.exe', '-d', 'Ubuntu', '-u', 'root'] and w['trip_command'][-3:] == ['--config', cfg.path, 'trip']
    assert cfg.sentinel('/mnt/e/__a/__repos').endswith('/+OC-SENTINEL-DO-NOT-DELETE')
    assert cfg.sentinel(cfg.folders[0]).endswith('/OC-SENTINEL-DO-NOT-DELETE')
    path = tw.write_windows_config(cfg)
    assert json.load(open(path))['mode'] == 'halt'
    cfg.trip_as_root = False
    assert '-u' not in tw.windows_config(cfg)['trip_command']


def test_trip_door_carries_the_source_and_a_folder_zone(tmp_path):
    cfg = make_cfg(tmp_path, windows_folders=['/mnt/e/__r'])
    w = tw.Watcher(cfg)
    caught = []
    w.trip = lambda trips: caught.extend(trips)
    w.rearm()
    tw.trip_by_hand(cfg, 'deleted or moved to another folder', '/mnt/e/__r/+OC-SENTINEL-DO-NOT-DELETE', 'windows')
    w.handle(w.ino.read(2.0), time.time())
    assert len(caught) == 1
    t = caught[0]
    assert t['folder'] == '/mnt/e/__r' and t['zone'] == ['/mnt/e/__r']
    assert t['how'] == 'deleted or moved to another folder (seen by the windows watcher)'
    tw.trip_by_hand(cfg, 'panic', None)
    w.handle(w.ino.read(2.0), time.time())
    assert caught[1]['how'] == 'tripped by hand: panic'


def test_place_puts_back_both_sides(tmp_path):
    efolder = tmp_path / 'e-repo'
    efolder.mkdir()
    cfg = make_cfg(tmp_path, windows_folders=[str(efolder)])
    os.makedirs(cfg.folders[1])
    lines = tw.place(cfg)
    assert (efolder / tw.WINDOWS_SENTINEL_NAME).exists() and os.path.exists(cfg.sentinel(cfg.folders[1]))
    assert any(str(efolder) in line for line in lines)


def test_windows_status_reads_the_watchers_heartbeat(tmp_path):
    efolder = tmp_path / 'e-repo'
    efolder.mkdir()
    (efolder / tw.WINDOWS_SENTINEL_NAME).write_text('x')
    cfg = make_cfg(tmp_path, windows_folders=[str(efolder)], windows_dir=str(tmp_path / 'win'),
                   drill={'scope_pid': os.getpid()})
    os.makedirs(cfg.windows_dir)
    state = {'pid': 4, 'mode': 'halt', 'armed_at': 'A',
             'heartbeat_at': time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime()),
             'sentinels': [{'folder': str(efolder), 'present': True, 'watched': True}]}
    (tmp_path / 'win' / 'state.json').write_text('\ufeff' + json.dumps(state), encoding='utf-8')   # PS 5.1 writes a BOM
    ok, lines = tw.windows_status(cfg)
    assert ok and 'running, pid 4' in lines[0] and '✅ present · watched' in lines[1]
    state['heartbeat_at'] = '2020-01-01T00:00:00.000Z'
    (tmp_path / 'win' / 'state.json').write_text(json.dumps(state), encoding='utf-8')
    ok, lines = tw.windows_status(cfg)
    assert not ok and 'NOT RUNNING' in lines[0]


def a_library_setting(tmp_path, monkeypatch):
    """A temporary Manager Library, named by a temporary copy of the Library's one settings file."""
    library = tmp_path / 'ManagerLibrary'
    settings = tmp_path / 'session-history.json'
    settings.write_text(json.dumps({'library_dir': str(library)}), encoding='utf-8')
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(settings))
    return str(library)


def test_install_dest_writes_both_sides_config(tmp_path, monkeypatch):
    user = os.environ.get('USER') or 'daniel347x'
    library = a_library_setting(tmp_path, monkeypatch)
    commit = 'a' * 40
    assert tw.install('halt', str(tmp_path / 'root'), user, '/repo', source={'commit': commit}) == 0
    cfg = tw.load_config(str(tmp_path / 'root' / 'etc/oc-tripwire/sentinels.toml'))
    proposed = tw.proposed(tw.pwd.getpwnam(user).pw_dir, library)[1]
    assert cfg.mode == 'halt' and cfg.windows_folders == [os.path.normpath(f) for f in proposed]
    assert all(f.endswith('/.git') for f in cfg.windows_folders[7:]) and not any('.git' in f for f in cfg.windows_folders[:7])
    text = open(cfg.path).read()
    tw.write_atomic(cfg.path, text.split('# The E: side')[0])           # a Leg 1 config: no windows block yet
    assert tw.install('halt', str(tmp_path / 'root'), user, '/repo', source={'commit': commit}) == 0
    assert tw.load_config(cfg.path).windows_folders == cfg.windows_folders  # added once
    assert open(cfg.path).read().count('windows_folders') == 1
    unit = open(tmp_path / 'root' / 'etc/systemd/system/oc-tripwire.service').read()
    assert '--config /etc/oc-tripwire/sentinels.toml watch' in unit


def test_a_fresh_install_proposes_a_sentinel_for_each_engine_folder_by_relative_path(tmp_path, monkeypatch):
    """Spec [ap:VXED27] §21 (RB [ap:AFTRME]): the proposals gain a {library} placeholder beside {home}, filled from the
    Library's one setting (oc_history_settings.load().library_dir), and propose the engine's two folders, because a
    parent's sentinel never covers a subfolder's deletion: {library}/engine (its diary and shape, E:) and
    {home}/.local/state/opencode-companion/engine (its store, WSL). A fresh install writes them as that setting says."""
    library = a_library_setting(tmp_path, monkeypatch)
    assert tw.library_dir() == library                        # the setting, read by path as an isolated install does
    folders, windows_folders = tw.proposed('/home/u', '/mnt/x/Lib')
    assert '/home/u/.local/state/opencode-companion/engine' in folders
    assert windows_folders[4:6] == ['/mnt/x/Lib', '/mnt/x/Lib/engine']   # the Library itself, by the same setting
    assert not any('{' in f for f in folders + windows_folders)
    user = os.environ.get('USER') or 'daniel347x'
    assert tw.install('observe', str(tmp_path / 'root'), user, '/repo', source={'commit': 'b' * 40}) == 0
    cfg = tw.load_config(str(tmp_path / 'root' / 'etc/oc-tripwire/sentinels.toml'))
    home = tw.pwd.getpwnam(user).pw_dir
    assert os.path.join(home, '.local/state/opencode-companion/engine') in cfg.folders
    assert os.path.join(library, 'engine') in cfg.windows_folders and library in cfg.windows_folders
    assert (len(cfg.folders), len(cfg.windows_folders)) == (18, 12)   # the live 17 + 11 and the engine's two


def test_windows_heartbeat_is_not_starved_by_events():
    """Leg 3's finding: the heartbeat ran only on a Wait-Event timeout, so ignored events (git in a watched .git) starved it."""
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'windows', 'oc_tripwire_watch.ps1')).read()
    loop = src[src.index('function Watch-Loop'):src.index('if ($Run)')]
    assert '$script:lastBeat = Get-Date' in src[src.index('function Write-State'):src.index('function Heartbeat')]
    assert "if (((Get-Date) - $script:lastBeat).TotalSeconds -ge 300) { Heartbeat $cfg }" in loop
    assert loop.index('Heartbeat $cfg') < loop.index('if (-not $e) { continue }')   # before, on any pass
    assert '300 - ((Get-Date) - $script:lastBeat).TotalSeconds' in loop                 # the wait ends when it is due


def test_halt_pauses_the_nexus_data_export_timer(tmp_path):
    """A halt must stop the nexus-data export (oc_export's system timer) too: it commits and rewrites files every minute."""
    import ast
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'oc_export.py'), encoding='utf-8').read()
    unit = next(n.value.value for n in ast.parse(src).body
                if isinstance(n, ast.Assign) and any(getattr(t, 'id', None) == 'UNIT' for t in n.targets))
    assert unit in tw.DEFAULT_TIMERS['system']
    assert unit in make_cfg(tmp_path).timers_system


def test_a_halt_also_freezes_the_engine_keeper_and_a_default_config_lists_it(tmp_path):
    assert 'oc-engine' in tw.DEFAULT_TIMERS['system']
    assert 'oc-engine' in make_cfg(tmp_path).timers_system


def test_a_halt_also_stops_the_desk_sweep_that_spawns_delivery_runs(tmp_path):
    """The Desk's sweep spawns delivery, explain and abandoned-run work: a halt stops it too."""
    assert 'oc-desk-sweep' in tw.DEFAULT_TIMERS['system']
    assert 'oc-desk-sweep' in make_cfg(tmp_path).timers_system


def test_a_halt_pauses_the_timers_that_start_agent_work(tmp_path):
    """The memory's claim writer (system) starts a seat and the fork-base warmer (user) a model turn: a halt pauses both."""
    assert 'oc-mem-claims' in tw.DEFAULT_TIMERS['system']
    assert 'oc-base-warm' in tw.DEFAULT_TIMERS['user']
    cfg = make_cfg(tmp_path)
    assert 'oc-mem-claims' in cfg.timers_system and 'oc-base-warm' in cfg.timers_user


def _published_imports(node):
    return [n for n in ast.walk(node)
            if (isinstance(n, ast.ImportFrom) and n.module == 'published_source')
            or (isinstance(n, ast.Import) and any(a.name == 'published_source' for a in n.names))]


def test_tripwire_staged_commit_install_removes_unversioned_no_sidecar_and_watch_has_no_store_import(
        tmp_path, monkeypatch, capsys):
    """The installed root watcher is a commit-addressed, sidecar-free, store-free copy; status names the running commit
    from /proc and hashes the Windows script on disk instead of inventing a process-memory claim."""
    user = os.environ.get('USER') or 'daniel347x'
    a_library_setting(tmp_path, monkeypatch)
    commit = 'c' * 40
    root = tmp_path / 'root'
    legacy = root / 'usr/local/lib/oc-tripwire/oc_tripwire.py'
    legacy.parent.mkdir(parents=True)
    legacy.write_text('# the legacy unversioned copy\n', encoding='utf-8')

    assert tw.install('halt', str(root), user, '/repo', source={'commit': commit}) == 0
    installed = root / 'usr/local/lib/oc-tripwire/commits' / commit / 'oc_tripwire.py'
    assert installed.read_bytes() == Path(os.path.abspath(tw.__file__)).read_bytes()
    assert not legacy.exists()                                             # zero unversioned executable copies
    assert not list((root / 'usr/local/lib/oc-tripwire').rglob('source.json'))
    unit = (root / 'etc/systemd/system/oc-tripwire.service').read_text(encoding='utf-8')
    assert (f'ExecStart=/usr/bin/python3 -I /usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py '
            '--config /etc/oc-tripwire/sentinels.toml watch') in unit
    config = (root / 'etc/oc-tripwire/sentinels.toml').read_text(encoding='utf-8')
    assert f'trip_script = "/usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py"' in config

    # No sha256[:16] fallback: outside a published snapshot (or with anything but a 40-hex commit) install refuses.
    for bad in (None, {'commit': 'sha256:0123456789abcdef'}):
        with pytest.raises(SystemExit, match='published origin/main commit'):
            tw.install('halt', str(root), user, '/repo', source=bad)

    # The installed watch path never imports the runtime store: only the lazy status/install legs may.
    source = Path(os.path.abspath(tw.__file__)).read_text(encoding='utf-8')
    tree = ast.parse(source)
    assert not [n for node in tree.body
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                for n in _published_imports(node)]   # nothing at module top
    importers = {node.name for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _published_imports(node)}
    assert importers == {'status', 'install'}                              # watch() and every pass stay self-contained

    # status(): the live MainPID's cmdline names the commit; the .ps1 is hashed on disk, never claimed from memory.
    windows = tmp_path / 'win'
    windows.mkdir()
    ps1 = windows / tw.WINDOWS_SCRIPT
    ps1.write_bytes(b'Write-Host "tick"\n')
    cfg = make_cfg(tmp_path, folders=[], windows_folders=[], windows_dir=str(windows))
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)',
                              f'/usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py',
                              '--config', '/etc/oc-tripwire/sentinels.toml', 'watch'])
    try:
        def fake_run(argv, **kwargs):
            if argv[:2] == ['systemctl', 'is-active']:
                return subprocess.CompletedProcess(argv, 0, 'active\n', '')
            if argv[:2] == ['systemctl', 'show']:
                return subprocess.CompletedProcess(argv, 0, str(child.pid), '')
            raise AssertionError(argv)
        monkeypatch.setattr(tw.subprocess, 'run', fake_run)
        assert tw.status(cfg) == 1
    finally:
        child.terminate()
        child.wait(timeout=5)
    shown = capsys.readouterr().out
    assert (f'Linux watcher source: /usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py · '
            'sha256 UNREADABLE') in shown
    assert 'cmdline names no commit-addressed install' not in shown
    assert f'Windows watcher file: {ps1} · sha256 {hashlib.sha256(ps1.read_bytes()).hexdigest()}' in shown
