"""Actual Bash entry point, entirely inert PATH/HOME/Windows/network/process/clock surfaces."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest


STUB = r'''#!PYTHON
import json, os, pathlib, sys
root = pathlib.Path(os.environ['STUB_ROOT'])
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
def record(name, args):
    with (root / 'argv.jsonl').open('a') as out:
        out.write(json.dumps([name, args], ensure_ascii=False) + '\n')
def clock():
    path = root / 'clock'
    return int(path.read_text()) if path.exists() else 0
def advance(seconds):
    seconds = int(seconds)
    if seconds == 2 and (root / 'host-started').exists() and os.environ['SCENARIO'] in (
            'host-delayed', 'host-ready-at-end', 'host-never-ready', 'host-hung-probe', 'host-unknown'):
        # Model time passing in startup/probe work as well as sleep. Budget cases take
        # only a few laps, not 45 Python stub launches per pretend 90-second wait.
        end = 91 if os.environ['SCENARIO'] == 'host-ready-at-end' else 93
        seconds = min(20, end - clock())
    (root / 'clock').write_text(str(clock() + seconds))
record(name, args)
scenario = os.environ['SCENARIO']
while name in ('python3', 'timeout'):
    if name == 'python3' and args[0] == '-':
        # The witness reader is tested separately with its real Python body and fake facts.
        assert len(args) == 3
        sys.stdin.read()
        print('failed' if scenario in ('host-exited', 'host-initialization-failed') else
              'unknown' if scenario in ('host-request-failed', 'host-unknown') else 'starting')
        sys.exit(0)
    if name == 'timeout':
        assert 0 < int(args[0]) <= 3
        if scenario == 'host-hung-probe' and (root / 'host-started').exists():
            advance(args[0]); sys.exit(124)
        name, args = pathlib.Path(args[1]).name, args[2:]
    else:
        # Record placement/identity cleanup without touching real cgroups or live services. The builder's own modes
        # take their arguments out of the way: `--service NAME` (two tokens) or `--child` (one) before the program.
        assert pathlib.Path(args[0]).name in ('memory_cap_host.py', 'service_env.py'), args
        rest = args[1:]
        if pathlib.Path(args[0]).name == 'service_env.py':
            if rest[:1] == ['--service']:
                rest = rest[2:]
            elif rest[:1] == ['--child']:
                rest = rest[1:]
            assert rest, args
        name, args = pathlib.Path(rest[0]).name, rest[1:]
    record(name, args)
if name == 'dirname': print(os.path.dirname(args[-1]))
elif name == 'host-clock': print(clock())
elif name == 'sleep': advance(args[0])
elif name == 'ip': print('default via 192.0.2.77 dev inert')
elif name == 'awk':
    fields = sys.stdin.read().split()
    if len(fields) > 2: print(fields[2])
elif name == 'seq': print('\n'.join(str(i) for i in range(1, 46)))
elif name == 'wslpath':
    print('Z:' + str(pathlib.Path(args[-1]).resolve()).replace('/', '\\'))
elif name in ('pwsh.exe', 'cmd.exe', 'powershell.exe'):
    if name != 'pwsh.exe': sys.exit(73)  # Never interpret a legacy command, even a decoy.
    (root / 'launch-seen').touch()
    if scenario == 'fail': sys.exit(17)
    if scenario != 'never-ready': (root / 'daemon-ready').touch()
elif name == 'head':
    path = pathlib.Path(args[-1])
    assert path.is_relative_to(pathlib.Path(os.environ['HOME']))
    print(path.read_text().splitlines()[0])
elif name == 'curl':
    url = args[-1]
    if ':8766/' in url:
        sys.exit(0 if scenario == 'up' or (root / 'daemon-ready').exists() else 7)
    port = url.split(':')[-1].rstrip('/')
    sys.exit(0 if (root / ('port-' + port)).exists() or port == '4096' else 7)
elif name == 'bash':
    script = pathlib.Path(args[0]).name
    if 'codenomad' in args[0]: sys.exit(77)  # CodeNomad is retired: never started.
    ports = {'oc_payload_proxy.sh': '4097', 'start.sh': '9911'}
    if script in ports: (root / ('port-' + ports[script])).touch()
    elif script == 'claude_host.sh':
        if args[1:] == ['call', 'health']:
            if scenario == 'host-already-up': (root / 'host-started').touch()
            healthy = (root / 'host-started').exists()
            if scenario in ('host-exited', 'host-initialization-failed', 'host-never-ready', 'host-unknown'):
                healthy = False
            if scenario == 'host-delayed': healthy = healthy and clock() >= 68
            if scenario == 'host-ready-at-end': healthy = healthy and clock() >= 91
            print('{"host_pid":123}' if healthy else '{}')
        elif args[1:] == ['start']:
            if scenario == 'host-request-failed':
                print('Synthetic start request error', file=sys.stderr); sys.exit(17)
            (root / 'host-started').touch()
            print(json.dumps({'host_pid': 123, 'status': 'start_requested',
                              'process_witness': {'pid': 123, 'start_ticks': '7', 'boot_id': 'fake-boot'}}))
        else: sys.exit(74)
    elif script == 'oc.sh':
        assert (root / 'host-started').exists() or scenario == 'host-request-failed'
        assert args[1:] == ['standing', 'ensure', '--wait-ready']
        (root / 'standing-seen').touch()
    else: sys.exit(75)
elif name == 'grep':
    sys.exit(0 if '"host_pid"' in sys.stdin.read() else 1)
elif name == 'mkdir':
    pathlib.Path(args[-1]).mkdir(parents=True, exist_ok=True)
elif name == 'install':
    assert args[:2] == ['-m', '600'], args
    src, dst = pathlib.Path(args[2]), pathlib.Path(args[3])
    dst.write_bytes(src.read_bytes()); dst.chmod(0o600)
elif name != 'rm': sys.exit(76)
'''


def boot_fixture(tmp_path, legacy, scenario='dark', unavailable=None, pane_remote=None, live_remote=None):
    # Spaces, both quote characters and Unicode must remain one Windows -File argv.
    root = tmp_path / 'repos spaced \'single\' "double" α'
    scripts = root / 'opencode-companion/scripts'
    scripts.mkdir(parents=True)
    script = scripts / 'start_after_reboot.sh'
    source = Path(os.environ.get('U05_BOOT_SCRIPT', Path(__file__).with_name('start_after_reboot.sh')))
    text = source.read_text()
    clock_line = 'host_now() { printf \'%s\\n\' "$SECONDS"; }'
    assert clock_line in text
    canonical_nexus = 'NEXUS_START="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/scripts/Start-WorkflowyNexusDaemon.ps1"'
    assert canonical_nexus in text
    start = root / 'workflowy-nexus-mcp-tools/scripts/Start-WorkflowyNexusDaemon.ps1'
    start.parent.mkdir(parents=True)
    start.write_text('INERT NOT POWERSHELL; MUST NEVER BE EXECUTED')
    text = text.replace(clock_line, 'host_now() { host-clock; }')
    text = text.replace(canonical_nexus, f'NEXUS_START={shlex.quote(str(start))}')
    script.write_text(text)
    (root / 'opencode-companion/.published-source.json').write_text(json.dumps({
        'schema': 1, 'repository': 'opencode-companion', 'remote': 'origin', 'branch': 'main',
        'commit': '1' * 40, 'tree': '2' * 40,
        'root': str((root / 'opencode-companion').resolve()),
        'checkout': str((root / 'opencode-companion').resolve()),
    }))
    home, bin_dir = tmp_path / 'home', tmp_path / 'bin'
    home.mkdir(); bin_dir.mkdir()
    leaf = home / '.config/opencode-companion/windows_mcp_connector_command'
    leaf.parent.mkdir(parents=True)
    if legacy is not None:
        leaf.write_text(legacy)
    if pane_remote is not None:  # the repository's canonical copy
        (root / 'opencode-companion/config').mkdir(parents=True)
        (root / 'opencode-companion/config/pane-remote.json').write_text(pane_remote)
    if live_remote is not None:  # an existing live file, possibly edited
        (leaf.parent / 'pane-remote.json').write_text(live_remote)
    stub = bin_dir / 'stub'
    stub.write_text(STUB.replace('PYTHON', sys.executable + ' -S', 1))
    stub.chmod(0o700)
    for name in ('dirname', 'ip', 'awk', 'curl', 'seq', 'sleep', 'rm', 'bash', 'grep', 'wslpath',
                 'pwsh.exe', 'cmd.exe', 'powershell.exe', 'head', 'python3', 'mkdir', 'install',
                 'timeout', 'host-clock'):
        if name != unavailable:
            (bin_dir / name).symlink_to(stub)
    unrelated = tmp_path / 'unrelated'
    unrelated.mkdir()
    env = {'HOME': str(home), 'PATH': str(bin_dir), 'STUB_ROOT': str(tmp_path), 'SCENARIO': scenario,
           'PYTHONDONTWRITEBYTECODE': '1'}
    run = subprocess.run(['/bin/bash', str(script)], cwd=unrelated, env=env,
                         text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    wire = [json.loads(line) for line in (tmp_path / 'argv.jsonl').read_text().splitlines()]
    assert run.returncode == 0, run.stderr
    expected = 'Z:' + str(start.resolve()).replace('/', '\\')
    return run, wire, expected


def assert_later_components(wire):
    nested = [args for name, args in wire if name == 'bash']
    assert [Path(args[0]).name for args in nested] == [
        'oc_payload_proxy.sh', 'start.sh', 'claude_host.sh', 'claude_host.sh', 'claude_host.sh', 'oc.sh']
    assert 'transcription-pane' in nested[1][0]
    assert not any('codenomad' in arg for args in nested for arg in args)
    assert nested[2][1:] == ['call', 'health'] and nested[3][1:] == ['start']
    assert nested[4][1:] == ['call', 'health']
    assert nested[5][1:] == ['standing', 'ensure', '--wait-ready']
    curls = [args[-1] for name, args in wire if name == 'curl' and ':8766/' not in args[-1]]
    assert curls == [f'http://127.0.0.1:{p}/' for p in (4097, 4096, 9911, 4097, 4096, 9911)]


@pytest.mark.parametrize('legacy', [None, '', 'INERT-FIRST-LINE-DECOY\nNEVER-EXECUTE-SECOND\n'])
def test_dark_boot_uses_selected_pwsh_file_independent_of_legacy_and_cwd(tmp_path, legacy):
    run, wire, expected = boot_fixture(tmp_path, legacy)
    assert [args for name, args in wire if name == 'pwsh.exe'] == [['-NoProfile', '-File', expected]]
    assert not any(name in ('cmd.exe', 'powershell.exe', 'head') for name, args in wire)
    assert 'selected Start' in run.stdout and 'reachable' in run.stdout
    assert_later_components(wire)


def test_already_listening_is_no_launch_not_selected_identity_proof(tmp_path):
    run, wire, _ = boot_fixture(tmp_path, 'INERT-DECOY', 'up')
    assert not any(name in ('pwsh.exe', 'cmd.exe', 'powershell.exe', 'wslpath', 'head') for name, args in wire)
    assert 'reachable' in run.stdout and 'selected commit' not in run.stdout
    assert_later_components(wire)


def test_phone_file_installed_from_the_repository_only_when_missing(tmp_path):
    canonical = '{"origin": "https://example.invalid", "login": "someone@example.invalid"}\n'
    run, wire, _ = boot_fixture(tmp_path, None, 'up', pane_remote=canonical)
    live = tmp_path / 'home/.config/opencode-companion/pane-remote.json'
    assert live.read_text() == canonical and (live.stat().st_mode & 0o777) == 0o600
    assert 'installed pane-remote.json' in run.stdout
    installs = [i for i, (name, _) in enumerate(wire) if name == 'install']
    pane = next(i for i, (name, args) in enumerate(wire) if name == 'bash' and args[0].endswith('start.sh'))
    assert len(installs) == 1 and installs[0] < pane  # before the App starts: it reads the file at start
    assert_later_components(wire)


def test_phone_file_never_overwrites_an_existing_one(tmp_path):
    run, wire, _ = boot_fixture(tmp_path, None, 'up', pane_remote='{"repo": true}\n', live_remote='{"edited": true}\n')
    live = tmp_path / 'home/.config/opencode-companion/pane-remote.json'
    assert live.read_text() == '{"edited": true}\n'
    assert not any(name in ('install', 'mkdir') for name, _ in wire) and 'installed pane-remote.json' not in run.stdout
    assert_later_components(wire)


@pytest.mark.parametrize('scenario,unavailable', [('fail', None), ('never-ready', None), ('dark', 'pwsh.exe'),
                                               ('dark', 'wslpath')])
def test_launch_failure_or_unavailability_continues_services_without_cancelling_start(tmp_path, scenario, unavailable):
    run, wire, _ = boot_fixture(tmp_path, None, scenario, unavailable)
    assert_later_components(wire)
    if unavailable:
        assert 'unavailable' in run.stdout and not any(name == 'pwsh.exe' for name, args in wire)
    else:
        assert '90 s' in run.stdout
        assert sum(name == 'sleep' and args == ['2'] for name, args in wire) == 45
        assert 'failed' in run.stderr if scenario == 'fail' else 'still NOT reachable' in run.stdout
    assert [args for name, args in wire if name == 'sleep'][-1] == ['3']
    assert not any(name == 'kill' for name, args in wire)
    assert all(args[1].endswith('bash') for name, args in wire if name == 'timeout')


@pytest.mark.parametrize('scenario', ['host-delayed', 'host-ready-at-end'])
def test_host_waits_for_delayed_health_without_a_false_failure(tmp_path, scenario):
    run, wire, _ = boot_fixture(tmp_path, None, scenario)
    assert 'still starting' in run.stdout and 'Claude host healthy' in run.stdout
    assert 'failed to start' not in run.stdout and 'NOT healthy' not in run.stdout
    assert sum(name == 'bash' and Path(args[0]).name == 'claude_host.sh' and args[1:] == ['start']
               for name, args in wire) == 1
    assert (tmp_path / 'standing-seen').exists()
    assert int((tmp_path / 'clock').read_text()) <= 93  # initial 3 s plus at most 90 s of observation


@pytest.mark.parametrize('scenario', ['host-never-ready', 'host-hung-probe', 'host-unknown'])
def test_host_budget_expires_without_stopping_start_or_remaining_recovery(tmp_path, scenario):
    run, wire, _ = boot_fixture(tmp_path, None, scenario)
    assert 'after 90 s of observation' in run.stdout and 'continuing without stopping' in run.stdout
    assert ('still starting' in run.stdout) == (scenario != 'host-unknown')
    assert 'failed to start' not in run.stdout and 'Claude host healthy' not in run.stdout
    assert 'service.log' in run.stdout and 'host-start-receipt.json' in run.stdout
    assert int((tmp_path / 'clock').read_text()) == 93
    assert (tmp_path / 'standing-seen').exists()
    assert not any(name == 'kill' for name, args in wire)
    assert sum(name == 'bash' and Path(args[0]).name == 'claude_host.sh' and args[1:] == ['start']
               for name, args in wire) == 1


@pytest.mark.parametrize('scenario', ['host-exited', 'host-initialization-failed', 'host-request-failed'])
def test_known_host_start_failure_is_not_reported_as_a_slow_start(tmp_path, scenario):
    run, wire, _ = boot_fixture(tmp_path, None, scenario)
    expected = 'start request failed; health not confirmed' if scenario == 'host-request-failed' else 'failed to start'
    assert expected in run.stdout and 'still starting' not in run.stdout
    assert 'service.log' in run.stdout and 'host-start-receipt.json' in run.stdout
    assert int((tmp_path / 'clock').read_text()) == 3
    assert (tmp_path / 'standing-seen').exists()


def test_healthy_host_is_not_started_again(tmp_path):
    run, wire, _ = boot_fixture(tmp_path, None, 'host-already-up')
    assert 'Claude host: already up' in run.stdout and 'Claude host healthy' in run.stdout
    assert not any(name == 'bash' and Path(args[0]).name == 'claude_host.sh' and args[1:] == ['start']
                   for name, args in wire)
    assert not any(name == 'python3' and args[0] == '-' for name, args in wire)


def test_start_after_reboot_uses_canonical_nexus_start(tmp_path):
    """Real unedited start_after_reboot.sh targets the fixed canonical NEXUS Start script, not ../../ relative to snapshot."""
    source = Path(__file__).with_name('start_after_reboot.sh')
    raw = source.read_text(encoding='utf-8')
    canonical = '/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/scripts/Start-WorkflowyNexusDaemon.ps1'
    assert f'NEXUS_START="{canonical}"' in raw
    assert '$HERE/../../workflowy-nexus-mcp-tools' not in raw
    assert 'source_entry.sh' in raw
    # Run the real unedited script from a snapshot-like directory where ../../workflowy-nexus-mcp-tools does not exist.
    snap = tmp_path / 'runtime' / 'opencode-companion' / ('a' * 40)
    (snap / 'scripts').mkdir(parents=True)
    script = snap / 'scripts' / 'start_after_reboot.sh'
    script.write_text(raw.replace('host_now() { printf \'%s\\n\' "$SECONDS"; }', 'host_now() { host-clock; }'), encoding='utf-8')
    (snap / '.published-source.json').write_text(json.dumps({
        'schema': 1, 'repository': 'opencode-companion', 'remote': 'origin', 'branch': 'main',
        'commit': 'a' * 40, 'tree': 'b' * 40, 'root': str(snap.resolve()), 'checkout': str(tmp_path / 'primary'),
    }), encoding='utf-8')
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    stub = bin_dir / 'stub'
    stub.write_text(STUB.replace('PYTHON', sys.executable + ' -S', 1))
    stub.chmod(0o700)
    for name in ('dirname', 'ip', 'awk', 'curl', 'seq', 'sleep', 'rm', 'bash', 'grep', 'wslpath',
                 'pwsh.exe', 'cmd.exe', 'powershell.exe', 'head', 'python3', 'mkdir', 'install',
                 'timeout', 'host-clock'):
        (bin_dir / name).symlink_to(stub)
    env = {**os.environ, 'PATH': str(bin_dir), 'STUB_ROOT': str(tmp_path), 'SCENARIO': 'dark',
           'PYTHONDONTWRITEBYTECODE': '1'}
    run = subprocess.run(['/bin/bash', str(script)], cwd=tmp_path, env=env,
                         text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    assert run.returncode == 0, run.stderr
    wire = [json.loads(line) for line in (tmp_path / 'argv.jsonl').read_text().splitlines()]
    if Path(canonical).is_file():
        expected = 'Z:' + str(Path(canonical).resolve()).replace('/', '\\')
        assert [args for name, args in wire if name == 'pwsh.exe'] == [['-NoProfile', '-File', expected]]
    else:
        assert 'selected Start unavailable' in run.stdout
