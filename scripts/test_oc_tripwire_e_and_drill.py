"""Unit 8 O10 tests: E-side watcher contract, O9 windows_status / status E-side integration, and drill boundaries.

Runs strictly inside tmp_path with real Linux boundaries (AF_UNIX SO_PEERCRED, pidfd_open/pidfd_send_signal,
kernel inotify /proc/<pid>/fdinfo, isolated python3 -I closure import) and ZERO live Windows actions.
"""
from __future__ import annotations

import ast
import base64
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import uuid

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
PS1_PATH = SCRIPTS_DIR / 'windows' / 'oc_tripwire_watch.ps1'
DRILL_PATH = SCRIPTS_DIR / 'oc_tripwire_drill.py'

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_tripwire as tw  # noqa: E402
import oc_tripwire_drill as drill  # noqa: E402


def _cp(stdout: str = '', stderr: str = '', returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=['fake'], returncode=returncode, stdout=stdout, stderr=stderr)


def _extract_ps_function(text: str, func_name: str) -> str:
    """Extract one PowerShell function body by balanced braces."""
    m = re.search(rf'(?m)^function\s+{re.escape(func_name)}\b[^{{]*\{{', text)
    assert m is not None, f'PowerShell function {func_name} not found'
    start = m.end() - 1
    depth = 0
    for idx in range(start, len(text)):
        ch = text[idx]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return text[m.start():idx + 1]
    raise AssertionError(f'Unclosed braces in PowerShell function {func_name}')


def _make_cfg(
    tmp_path: Path,
    *,
    linux_folders: list[Path] | None = None,
    windows_folders: list[Path] | None = None,
    drill_mode: bool = False,
) -> tw.Config:
    state_dir = tmp_path / 'state'
    state_dir.mkdir(parents=True, exist_ok=True)
    win_dir = tmp_path / 'win_dir'
    win_dir.mkdir(parents=True, exist_ok=True)
    user = os.environ.get('USER') or 'root'
    try:
        import pwd
        pwd.getpwnam(user)
    except KeyError:
        user = pwd.getpwuid(os.getuid()).pw_name
    data: dict = {
        'mode': 'halt',
        'user': user,
        'repo': str(REPO_ROOT),
        'state_dir': str(state_dir),
        'folders': [str(p) for p in (linux_folders or [])],
        'windows_folders': [str(p) for p in (windows_folders or [])],
        'windows_dir': str(win_dir),
        'windows_task': 'oc-tripwire-e',
        'distro': 'Ubuntu',
        'registry_path': str(REPO_ROOT / 'config' / 'field_ownership.toml'),
        'powershell': '/nonexistent/powershell.exe',
    }
    if drill_mode:
        data['drill'] = {'scope_pid': os.getpid(), 'popup': False, 'opencode_password': 'pw'}
    cfg_path = tmp_path / 'sentinels.toml'
    cfg_path.write_text('# fixture config\n', encoding='utf-8')
    return tw.Config(str(cfg_path), data)


def _schtasks_csv(status: str = 'Running', last_run: str = '12/15/2026 9:00:00 PM', last_result: str = '0') -> str:
    return (
        '"HostName","TaskName","Status","Last Run Time","Last Result"\n'
        f'"HOST","\\oc-tripwire-e","{status}","{last_run}","{last_result}"\n'
    )


# -----------------------------------------------------------------------------------------------
# 5 locked E-side / Windows test names (Unit 8 s15:328-330)
# -----------------------------------------------------------------------------------------------

def test_windows_status_reads_task_record_no_state_json(tmp_path: Path) -> None:
    e_folder = tmp_path / 'e_repo'
    e_folder.mkdir()
    e_sentinel = e_folder / tw.WINDOWS_SENTINEL_NAME
    e_sentinel.write_text(tw.SENTINEL_TEXT, encoding='utf-8')
    cfg = _make_cfg(tmp_path, windows_folders=[e_folder])

    # Place a stale/bogus state.json beside config.json: windows_status must NEVER read it.
    stale_state = Path(cfg.windows_dir) / 'state.json'
    stale_state.write_text(json.dumps({'pid': 99999, 'sentinels': [{'folder': str(e_folder), 'watched': True}]}), encoding='utf-8')

    # (a) Healthy named-pipe reply + schtasks CSV + present sentinel -> ok=True
    seen_argvs: list[list[str]] = []

    def fake_ok(argv: list[str]) -> subprocess.CompletedProcess:
        seen_argvs.append(argv)
        if argv[0] == cfg.powershell:
            return _cp(stdout=json.dumps({'pid': 4321, 'armed': [str(e_folder)]}) + '\n')
        assert argv[0] == 'schtasks.exe'
        return _cp(stdout=_schtasks_csv('Running', '12/15/2026 9:00:00 PM', '0'))

    ok, lines = tw.windows_status(cfg, run_cmd=fake_ok)
    assert ok is True
    assert 'armed, pid 4321' in lines[0]
    assert f'\\\\.\\pipe\\{cfg.pipe_name}' in lines[0]
    assert 'task Running (last run 12/15/2026 9:00:00 PM, last result 0)' in lines[0]
    assert any('present · armed' in ln and str(e_sentinel) in ln for ln in lines[1:])

    # Verify O9 Conductor -053 pipe client checks GetFiles('\\.\pipe\') first, then single Connect(0)
    pipe_cmd = seen_argvs[0][-1]
    assert "GetFiles('\\\\.\\pipe\\')" in pipe_cmd
    assert '$pipe.Connect(0)' in pipe_cmd

    # (b) Conductor -053 ruling 1: pipe absent from GetFiles -> 'not armed' (ignores stale state.json!)
    def fake_not_armed(argv: list[str]) -> subprocess.CompletedProcess:
        if argv[0] == cfg.powershell:
            return _cp(stdout='{"status":"not_armed"}\n')
        return _cp(stdout=_schtasks_csv('Ready', '12/15/2026 8:00:00 PM', '1'))

    ok, lines = tw.windows_status(cfg, run_cmd=fake_not_armed)
    assert ok is False
    assert f'not armed (no pipe \\\\.\\pipe\\{cfg.pipe_name})' in lines[0]
    assert 'last result 1' in lines[0]
    assert any('present · not armed' in ln for ln in lines[1:])

    # (c) Conductor -053 ruling 2: Connect(0) TimeoutException / error / malformed JSON / bad shape -> 'not known', NEVER 'not armed'
    bad_pipe_cases = [
        _cp(stderr='Exception calling "Connect" with "1" argument(s): "The operation has timed out."', returncode=1),
        _cp(stdout='not-json-at-all\n', returncode=0),
        _cp(stdout=json.dumps({'pid': True, 'armed': [str(e_folder)]}) + '\n', returncode=0),
        _cp(stdout=json.dumps({'pid': 0, 'armed': [str(e_folder)]}) + '\n', returncode=0),
        _cp(stdout=json.dumps({'unexpected': 1}) + '\n', returncode=0),
    ]
    for bad_reply in bad_pipe_cases:
        def fake_bad_pipe(argv: list[str], reply=bad_reply) -> subprocess.CompletedProcess:
            if argv[0] == cfg.powershell:
                return reply
            return _cp(stdout=_schtasks_csv())

        ok, lines = tw.windows_status(cfg, run_cmd=fake_bad_pipe)
        assert ok is False
        assert 'not known (' in lines[0]
        assert 'not armed' not in lines[0]
        assert any('present · not known' in ln for ln in lines[1:])

    # Also prove OSError invoking pipe client becomes 'not known', never 'not armed'
    def fake_pipe_oserror(argv: list[str]) -> subprocess.CompletedProcess:
        if argv[0] == cfg.powershell:
            raise OSError('interop unavailable')
        return _cp(stdout=_schtasks_csv())

    ok, lines = tw.windows_status(cfg, run_cmd=fake_pipe_oserror)
    assert ok is False
    assert 'not known (interop unavailable)' in lines[0]
    assert 'not armed' not in lines[0]

    # (d) schtasks failure / unparseable CSV -> task not known, ok=False
    for bad_task in (
        _cp(stderr='ERROR: The system cannot find the file specified.', returncode=1),
        _cp(stdout='"TaskName","Status"\n"\\oc-tripwire-e","Running"\n', returncode=0),
        _cp(stdout='', returncode=0),
    ):
        def fake_bad_task(argv: list[str], reply=bad_task) -> subprocess.CompletedProcess:
            if argv[0] == cfg.powershell:
                return _cp(stdout=json.dumps({'pid': 4321, 'armed': [str(e_folder)]}) + '\n')
            return reply

        ok, lines = tw.windows_status(cfg, run_cmd=fake_bad_task)
        assert ok is False
        assert 'task not known (' in lines[0]


def test_e_pipe_answers_after_arming_only(tmp_path: Path) -> None:
    e_folder = tmp_path / 'e_repo'
    e_folder.mkdir()
    (e_folder / tw.WINDOWS_SENTINEL_NAME).write_text(tw.SENTINEL_TEXT, encoding='utf-8')
    cfg = _make_cfg(tmp_path, windows_folders=[e_folder])

    # O9 windows_config publishes pipe name oc-tripwire-e-<user> and zero state.json key
    wcfg = tw.windows_config(cfg)
    assert wcfg['pipe'] == f'oc-tripwire-e-{cfg.user}'
    assert 'state' not in wcfg

    ps1 = PS1_PATH.read_text(encoding='utf-8')
    watch_loop = _extract_ps_function(ps1, 'Watch-Loop')
    arm_watchers = _extract_ps_function(ps1, 'Arm-Watchers')
    start_pipe = _extract_ps_function(ps1, 'Start-ArmedPipeServer')

    # Startup sequence in Watch-Loop: Read-Config -> Arm-Watchers -> Start-ArmedPipeServer (strictly AFTER arming)
    idx_read = watch_loop.index('Read-Config')
    idx_arm = watch_loop.index('Arm-Watchers $cfg')
    idx_pipe = watch_loop.index('Start-ArmedPipeServer $cfg $armedFolders')
    assert idx_read < idx_arm < idx_pipe

    # On reload / rearm: Stop-ArmedPipeServer BEFORE Arm-Watchers, then Start-ArmedPipeServer AFTER
    reload_section = watch_loop[watch_loop.index("$d.kind -eq 'config'"):watch_loop.index("$d.kind -eq 'folder'")]
    assert reload_section.index('Stop-ArmedPipeServer') < reload_section.index('Arm-Watchers $cfg')
    assert reload_section.index('Arm-Watchers $cfg') < reload_section.index('Start-ArmedPipeServer $cfg $armedFolders')

    rearm_section = watch_loop[watch_loop.index('if ($rearm)'):]
    assert rearm_section.index('Stop-ArmedPipeServer') < rearm_section.index('Arm-Watchers $cfg')
    assert rearm_section.index('Arm-Watchers $cfg') < rearm_section.index('Start-ArmedPipeServer $cfg $armedFolders')

    # Arm-Watchers fails closed on missing folder (disposes created watchers and throws; zero pending mode)
    assert 'Test-Path -LiteralPath $folder -PathType Container' in arm_watchers
    assert 'throw "Configured E: folder missing or not a directory: $folder"' in arm_watchers
    assert 'Dispose-Watchers' in arm_watchers
    assert 'pending' not in arm_watchers.lower()

    # Pipe ACL restricted strictly to current Windows user SID + UTF-8 without BOM + pid/armed JSON in background Runspace
    assert '[Security.Principal.WindowsIdentity]::GetCurrent().User' in start_pipe
    assert 'System.IO.Pipes.PipeSecurity' in start_pipe
    assert 'SetAccessRuleProtection($true, $false)' in start_pipe
    assert 'System.IO.Pipes.PipeAccessRule' in start_pipe
    assert '[System.IO.Pipes.PipeAccessRights]::FullControl' in start_pipe
    assert '[System.Security.AccessControl.AccessControlType]::Allow' in start_pipe
    assert 'Everyone' not in start_pipe and 'WorldSid' not in start_pipe and 'BuiltinUsersSid' not in start_pipe
    assert '[System.Text.UTF8Encoding]::new($false)' in start_pipe
    assert 'ConvertTo-Json -Compress' in start_pipe
    assert 'pid' in start_pipe and 'armed' in start_pipe
    assert 'System.IO.Pipes.NamedPipeServerStream' in start_pipe
    assert 'CreateRunspace()' in start_pipe
    assert 'BeginWaitForConnection' in start_pipe and 'EndWaitForConnection' in start_pipe

    # Before pipe opens (absent from \\.\pipe\), windows_status reads 'not armed'
    ok, lines = tw.windows_status(
        cfg,
        run_cmd=lambda argv: _cp('{"status":"not_armed"}\n') if argv[0] == cfg.powershell else _cp(_schtasks_csv()),
    )
    assert ok is False
    assert 'not armed' in lines[0]


def test_status_exit0_both_sides_armed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    commit = 'a' * 40
    tree_sha = 'b' * 40

    # Published source fixture matching CLOSURE_FILES and published_source manifest schema
    pub_root = tmp_path / 'published'
    for _rel_dst, rel_src in tw.CLOSURE_FILES:
        dst = pub_root / rel_src
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / rel_src, dst)
    (pub_root / '.published-source.json').write_text(
        json.dumps({
            'schema': 1,
            'repository': 'opencode-companion',
            'remote': 'origin',
            'branch': 'main',
            'commit': commit,
            'tree': tree_sha,
            'root': str(pub_root),
            'checkout': str(pub_root),
            'mode': 'published',
        }),
        encoding='utf-8',
    )

    # Pinned root-install closure fixture commits/<C>/ matching published SHA-256
    install_dir = tmp_path / 'install'
    commit_dir = install_dir / 'commits' / commit
    for rel_dst, rel_src in tw.CLOSURE_FILES:
        dst = commit_dir / rel_dst
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pub_root / rel_src, dst)

    # Fake /proc/<MainPID> and boot_id for I-9 liveness + cmdline commit verification
    watcher_pid = 4242
    proc_root = tmp_path / 'proc'
    pdir = proc_root / str(watcher_pid)
    pdir.mkdir(parents=True)
    (pdir / 'stat').write_text(
        f'{watcher_pid} (python3) S 1 {watcher_pid} {watcher_pid} 0 -1 4194304 0 0 0 0 0 0 0 0 20 0 1 0 12345 0 0 0\n',
        encoding='utf-8',
    )
    (pdir / 'cmdline').write_bytes(
        b'/usr/bin/python3\0-I\0'
        + f'/usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py'.encode()
        + b'\0--config\0/etc/oc-tripwire/sentinels.toml\0watch\0'
    )
    boot_id_path = tmp_path / 'boot_id'
    boot_id_path.write_text('11111111-2222-3333-4444-555555555555\n', encoding='utf-8')

    linux_folder = tmp_path / 'linux_folder'
    linux_folder.mkdir()
    linux_sentinel = linux_folder / tw.SENTINEL_NAME
    linux_sentinel.write_text(tw.SENTINEL_TEXT, encoding='utf-8')

    e_folder = tmp_path / 'e_folder'
    e_folder.mkdir()
    e_sentinel = e_folder / tw.WINDOWS_SENTINEL_NAME
    e_sentinel.write_text(tw.SENTINEL_TEXT, encoding='utf-8')

    cfg = _make_cfg(tmp_path, linux_folders=[linux_folder], windows_folders=[e_folder])
    shutil.copyfile(PS1_PATH, Path(cfg.windows_dir) / tw.WINDOWS_SCRIPT)

    fst = os.stat(linux_folder)
    sst = os.stat(linux_sentinel)
    live_watches = [
        {'wd': 1, 'ino': fst.st_ino, 'sdev': tw.kernel_dev_for_stat(fst), 'mask': tw.FOLDER_MASK},
        {'wd': 2, 'ino': sst.st_ino, 'sdev': tw.kernel_dev_for_stat(sst), 'mask': tw.SENTINEL_MASK},
    ]

    def fake_systemctl(_cfg: tw.Config, _scope: str, *args: str) -> subprocess.CompletedProcess:
        if args[0] == 'is-active':
            return _cp(stdout='active\n')
        if args[0] == 'show' and 'MainPID' in args:
            return _cp(stdout=f'{watcher_pid}\n')
        raise AssertionError(f'unexpected systemctl args: {args}')

    def run_status(pipe_reply: subprocess.CompletedProcess) -> tuple[int, str]:
        def fake_cmd(argv: list[str]) -> subprocess.CompletedProcess:
            if argv[0] == cfg.powershell:
                return pipe_reply
            assert argv[0] == 'schtasks.exe'
            return _cp(stdout=_schtasks_csv())

        rc = tw.status(
            cfg,
            install_dir=install_dir,
            proc_root=proc_root,
            boot_id_path=boot_id_path,
            source_root=pub_root,
            run_systemctl=fake_systemctl,
            run_cmd=fake_cmd,
            linux_watches_fn=lambda pid: live_watches if pid == watcher_pid else [],
        )
        return rc, capsys.readouterr().out

    # Both sides armed + closure matches + python3 -I import ok + sentinels present -> exit 0
    rc, out = run_status(_cp(stdout=json.dumps({'pid': 7777, 'armed': [str(e_folder)]}) + '\n'))
    assert rc == 0, out
    assert 'Linux closure python3 -I import: ok' in out
    assert 'armed, pid 7777' in out

    # Mutation 1: E: pipe reports not_armed -> exit 1
    rc, out = run_status(_cp(stdout='{"status":"not_armed"}\n'))
    assert rc == 1
    assert 'not armed' in out

    # Mutation 2: E: pipe Connect(0) error -> not known -> exit 1
    rc, out = run_status(_cp(stderr='TimeoutException: timed out', returncode=1))
    assert rc == 1
    assert 'not known (' in out

    # Mutation 3: E: pipe armed list missing configured folder -> exit 1
    rc, out = run_status(_cp(stdout=json.dumps({'pid': 7777, 'armed': [str(tmp_path / 'other')]}) + '\n'))
    assert rc == 1
    assert 'present · not armed' in out

    # Mutation 4: E: sentinel missing -> exit 1
    e_sentinel.unlink()
    rc, out = run_status(_cp(stdout=json.dumps({'pid': 7777, 'armed': [str(e_folder)]}) + '\n'))
    assert rc == 1
    assert 'MISSING · armed' in out


def test_e_watcher_exits_on_error_event() -> None:
    ps1 = PS1_PATH.read_text(encoding='utf-8')
    watch_loop = _extract_ps_function(ps1, 'Watch-Loop')

    # ErrorEventArgs branch must log, stop pipe, dispose watchers, and exit non-zero (never silently re-arm)
    err_start = watch_loop.index('if ($a -is [IO.ErrorEventArgs])')
    err_end = watch_loop.index("} elseif ($d.kind -eq 'config')", err_start)
    err_branch = watch_loop[err_start:err_end]

    assert 'Write-Log $cfg' in err_branch
    assert 'Stop-ArmedPipeServer' in err_branch
    assert 'Dispose-Watchers' in err_branch
    assert re.search(r'\bexit\s+1\b', err_branch) is not None
    assert '$rearm = $true' not in err_branch

    # Config reload branch must fail closed with zero swallow (no try/catch around Read-Config)
    cfg_end = watch_loop.index("} elseif ($d.kind -eq 'folder')", err_end)
    cfg_branch = watch_loop[err_end:cfg_end]
    assert 'Read-Config' in cfg_branch
    assert 'catch' not in cfg_branch
    assert 'exit 1' in cfg_branch  # config file deleted exits non-zero

    # Top-level -Run handler logs FATAL and exits 1 on unhandled error; zero empty catch blocks anywhere
    assert 'FATAL:' in ps1
    assert re.search(r'catch\s*\{\s*\}', ps1) is None


def test_e_watcher_error_checks_sentinels_and_trips_first() -> None:
    ps1 = PS1_PATH.read_text(encoding='utf-8')
    watch_loop = _extract_ps_function(ps1, 'Watch-Loop')

    err_start = watch_loop.index('if ($a -is [IO.ErrorEventArgs])')
    err_end = watch_loop.index("} elseif ($d.kind -eq 'config')", err_start)
    err_branch = watch_loop[err_start:err_end]

    idx_loop = err_branch.index('foreach ($folder in @($cfg.folders))')
    idx_join = err_branch.index('Join-Path $folder $cfg.sentinel_name')
    idx_test = err_branch.index('Test-Path -LiteralPath $sentinel')
    idx_trip = err_branch.index("Invoke-Trip $cfg $sentinel 'missing after a watcher error'")
    idx_stop_pipe = err_branch.index('Stop-ArmedPipeServer')
    idx_dispose = err_branch.index('Dispose-Watchers')
    idx_exit = err_branch.index('exit 1')

    assert idx_loop < idx_join < idx_test < idx_trip < idx_stop_pipe < idx_dispose < idx_exit


# -----------------------------------------------------------------------------------------------
# Additional .ps1 contract & -Install proofs
# -----------------------------------------------------------------------------------------------

def test_e_watcher_install_and_forbidden_surface() -> None:
    ps1 = PS1_PATH.read_text(encoding='utf-8')

    # Headless conhost.exe -> powershell.exe interactive task (avoids Windows Terminal tab pop-up on Win11) with ExecutionTimeLimit=0 and basis comment citing 15-s15:203
    install_section = ps1[ps1.index('if ($Install)'):ps1.index('if ($Uninstall)')]
    assert 'New-ScheduledTaskAction -Execute $conhost' in install_section
    assert 'conhost.exe' in install_section
    assert '--headless' in install_section
    assert '-LogonType Interactive' in install_section
    assert '-ExecutionTimeLimit (New-TimeSpan -Seconds 0)' in install_section
    assert '15-s15:203' in install_section
    assert 'Stop-ScheduledTask -TaskName $taskName' in install_section
    assert 'Register-ScheduledTask' in install_section
    assert 'Start-ScheduledTask -TaskName $taskName' in install_section
    assert 'Get-ScheduledTask -TaskName $taskName' in install_section
    assert 'Get-ScheduledTaskInfo -TaskName $taskName' in install_section
    assert "$t.State -ne 'Running'" in install_section

    # Get-RegisteredTaskOrNull catches ONLY ObjectNotFound and rethrows everything else
    helper = _extract_ps_function(ps1, 'Get-RegisteredTaskOrNull')
    assert 'ErrorCategory]::ObjectNotFound' in helper
    assert '\n        throw\n' in helper

    # Invoke-Trip waits without unapproved 30 s timeout and pops up on failure
    invoke_trip = _extract_ps_function(ps1, 'Invoke-Trip')
    assert '$p.WaitForExit()' in invoke_trip
    assert 'WaitForExit(30000)' not in invoke_trip
    assert 'Show-Popup' in invoke_trip

    # Zero forbidden pre-D2 tokens anywhere in oc_tripwire_watch.ps1
    forbidden = re.compile(
        r'state\.json|Write-State|Heartbeat|Win32_Process|SilentlyContinue'
        r'|WaitForExit\(30000\)|TotalSeconds -lt 60|catch\s*\{\s*\}|Start-Sleep|ExitAfterSeconds|-Timeout\b'
    )
    assert forbidden.search(ps1) is None, f'Forbidden token found: {forbidden.search(ps1)}'

    # Curated # @beacon[ blocks present and structurally valid
    beacons = re.findall(r'(?ms)^# @beacon\[\n(.*?)^# \]\n(function\s+\S+)', ps1)
    names = {fn.split()[1].split('(')[0] for _, fn in beacons}
    assert {'Invoke-Trip', 'Arm-Watchers', 'Start-ArmedPipeServer', 'Watch-Loop'} <= names


# -----------------------------------------------------------------------------------------------
# Real-boundary oc_tripwire_drill.py proofs (zero live Windows actions)
# -----------------------------------------------------------------------------------------------

def test_drill_fake_host_interrupt_all_only_and_peercred(tmp_path: Path) -> None:
    sock_path = str(tmp_path / 'host.sock')
    host = drill.FakeHost(sock_path, drill_children=('cc-drill-1', 'cc-drill-2'))
    host.start()
    try:
        # Connect-then-close SO_PEERCRED probe succeeds and leaves host.calls untouched
        peer = tw.read_host_peer_pid(sock_path)
        assert peer == {'pid': os.getpid(), 'uid': os.getuid(), 'gid': os.getgid()}
        assert host.calls == []

        # interrupt_all works cleanly through O9's published claude_interrupt_all
        res = tw.claude_interrupt_all(sock_path, 'drill trip reason')
        assert res == {'ok': True, 'interrupted': ['cc-drill-1', 'cc-drill-2'], 'errors': []}
        assert host.calls[-1] == {'method': 'interrupt_all', 'params': {'reason': 'drill trip reason'}}

        # Legacy / non-interrupt_all methods are refused loudly
        for bad_method in ('list', 'interrupt', 'list_sessions', 'running_turn'):
            with pytest.raises(RuntimeError, match='unsupported_method'):
                tw.host_call(sock_path, bad_method)
    finally:
        host.close()


def test_drill_signal_pidfd_stops_continues_and_terminates_real_child() -> None:
    proc = subprocess.Popen(
        [sys.executable, '-I', '-c', 'import signal, sys; print("READY", flush=True)\nwhile True: signal.pause()'],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == 'READY'
        assert drill._proc_state(proc.pid) in ('S', 'R')

        assert drill._signal_pidfd(proc.pid, signal.SIGSTOP) is True
        waited_pid, status = os.waitpid(proc.pid, os.WUNTRACED)
        assert waited_pid == proc.pid and os.WIFSTOPPED(status)
        assert drill._proc_state(proc.pid) == 'T'

        assert drill._signal_pidfd(proc.pid, signal.SIGCONT) is True
        waited_pid, status = os.waitpid(proc.pid, os.WCONTINUED)
        assert waited_pid == proc.pid and os.WIFCONTINUED(status)
        assert drill._proc_state(proc.pid) in ('S', 'R')

        assert drill._signal_pidfd(proc.pid, signal.SIGTERM) is True
        proc.wait()
        assert proc.returncode == -signal.SIGTERM
        assert drill._proc_state(proc.pid) == 'GONE'
        assert drill._signal_pidfd(proc.pid, signal.SIGTERM) is False
    finally:
        if proc.poll() is None:
            drill._signal_pidfd(proc.pid, signal.SIGCONT)
            drill._signal_pidfd(proc.pid, signal.SIGKILL)
            proc.wait()


def test_drill_linux_watches_armed_incident_ready_and_config_schema(tmp_path: Path) -> None:
    folder = tmp_path / 'watched'
    folder.mkdir()
    sentinel = folder / tw.SENTINEL_NAME
    sentinel.write_text(tw.SENTINEL_TEXT, encoding='utf-8')
    e_folder = tmp_path / 'e_repo'
    e_folder.mkdir()
    state_dir = tmp_path / 'state'
    state_dir.mkdir()

    import pwd
    user = pwd.getpwuid(os.getuid()).pw_name
    cfg_text = drill.build_drill_config_text(
        user=user,
        repo=str(REPO_ROOT),
        state_dir=str(state_dir),
        folders=[str(folder)],
        windows_folders=[str(e_folder)],
        windows_dir=str(tmp_path / 'win_dir'),
        trip_script=str(SCRIPTS_DIR / 'oc_tripwire.py'),
        distro='Ubuntu',
        registry_path=str(REPO_ROOT / 'config' / 'field_ownership.toml'),
        claude_socket=str(tmp_path / 'host.sock'),
        opencode_base='http://127.0.0.1:9999',
        scope_pid=os.getpid(),
    )
    assert '[processes]' not in cfg_text
    cfg_path = tmp_path / 'drill.toml'
    cfg_path.write_text(cfg_text, encoding='utf-8')
    cfg = tw.load_config(str(cfg_path))
    assert cfg.drill is True
    assert cfg.scope_pid == os.getpid()

    # Before adding kernel inotify watches on folder+sentinel: not armed
    assert drill.linux_watches_armed(os.getpid(), cfg) is False

    ino = tw.Inotify()
    try:
        wd_f = ino.add(str(folder), tw.FOLDER_MASK)
        # Folder alone without sentinel watch: still not armed
        assert drill.linux_watches_armed(os.getpid(), cfg) is False
        ino.add(str(sentinel), tw.SENTINEL_MASK)
        assert drill.linux_watches_armed(os.getpid(), cfg) is True
        ino.rm(wd_f)
        assert drill.linux_watches_armed(os.getpid(), cfg) is False
    finally:
        ino.close()

    # _read_incident_if_ready reads strictly via read_json_strict and checks O9 notice+popup phases
    rec_path = tmp_path / 'inc.json'
    assert drill._read_incident_if_ready(str(rec_path)) is None
    rec_path.write_text(json.dumps({'id': 'inc1', 'phases': {'notice': {'status': 'pending'}, 'popup': {'status': 'pending'}}}), encoding='utf-8')
    assert drill._read_incident_if_ready(str(rec_path)) is None
    rec_path.write_text(json.dumps({'id': 'inc1', 'phases': {'notice': {'status': 'done'}, 'popup': {'status': 'skipped'}}}), encoding='utf-8')
    ready = drill._read_incident_if_ready(str(rec_path))
    assert ready is not None and ready['id'] == 'inc1'

    # _parse_e_pipe_pid parses O9 windows_status output cleanly
    assert drill._parse_e_pipe_pid(['E: watcher (Windows): armed, pid 6123 (pipe \\\\.\\pipe\\oc-tripwire-e-u)']) == 6123
    assert drill._parse_e_pipe_pid(['E: watcher (Windows): not armed (no pipe \\\\.\\pipe\\oc-tripwire-e-u)']) is None


def test_drill_ast_has_no_legacy_seams_or_raw_kill() -> None:
    src = DRILL_PATH.read_text(encoding='utf-8')
    tree = ast.parse(src, filename=str(DRILL_PATH))

    forbidden_attr_calls = {
        ('os', 'kill'),
        ('tw', 'read_json'),
        ('tw', 'read_proc'),
        ('time', 'sleep'),
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            pair = (node.func.value.id, node.func.attr)
            assert pair not in forbidden_attr_calls, f'Forbidden call {pair[0]}.{pair[1]} at line {node.lineno}'

    forbidden_tokens = (
        'armed.json',
        'state.json',
        'aftermath_done',
        '--kill-culprits',
        'DRILL_PROCESSES',
        'record_kind',
        'list_sessions',
        'running_turn',
    )
    for tok in forbidden_tokens:
        assert tok not in src, f'Forbidden legacy token {tok!r} still present in oc_tripwire_drill.py'


def test_wo9_drill_watcher_skips_freeze_and_thaw_scopes_never_touches_sys_fs_cgroup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO-9: cfg.drill=True skips freeze_scopes/thaw_scopes and never reads or writes /sys/fs/cgroup."""
    zone = tmp_path / 'zone'
    zone.mkdir()
    (zone / tw.SENTINEL_NAME).write_text(tw.SENTINEL_TEXT, encoding='utf-8')
    cfg = _make_cfg(tmp_path, linux_folders=[zone], drill_mode=True)
    cfg.interrupt_turns = False

    # Guard against ANY live popup or ANY call into freeze_scopes / thaw_scopes or /sys/fs/cgroup access.
    monkeypatch.setattr(tw, 'popup', lambda _cfg, _title, _text, **_kw: 'skipped (test)')
    monkeypatch.setattr(
        tw,
        'freeze_scopes',
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError('drill watcher must never call freeze_scopes')),
    )
    monkeypatch.setattr(
        tw,
        'thaw_scopes',
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError('drill watcher must never call thaw_scopes')),
    )

    real_iterdir = Path.iterdir
    real_write_text = Path.write_text
    real_read_text = Path.read_text

    def _forbid_cgroup_path(p: Path) -> None:
        if str(p).startswith('/sys/fs/cgroup'):
            raise AssertionError(f'drill watcher must never touch production cgroup path: {p}')

    monkeypatch.setattr(Path, 'iterdir', lambda self: (_forbid_cgroup_path(self), real_iterdir(self))[1])
    monkeypatch.setattr(Path, 'write_text', lambda self, *a, **k: (_forbid_cgroup_path(self), real_write_text(self, *a, **k))[1])
    monkeypatch.setattr(Path, 'read_text', lambda self, *a, **k: (_forbid_cgroup_path(self), real_read_text(self, *a, **k))[1])

    # Minimal synthetic /proc so stop_zone runs cleanly without scanning live /proc.
    proc_root = tmp_path / 'proc'
    proc_root.mkdir()
    (proc_root / 'self' / 'fdinfo').mkdir(parents=True)
    boot_id_path = tmp_path / 'boot_id'
    boot_id_path.write_text('11111111-2222-3333-4444-555555555555\n', encoding='utf-8')

    def _fake_sys(_cfg: tw.Config, _scope: str, *args: str) -> subprocess.CompletedProcess:
        if args[:3] == ('show', '-p', 'ControlGroup'):
            return _cp(stdout='\n')
        return _cp(stdout='')

    w = tw.Watcher(
        cfg,
        proc_root=proc_root,
        boot_id_path=boot_id_path,
        run_systemctl=_fake_sys,
        host_peer_fn=lambda _c: (500, None),
        opencode_pid_fn=lambda _c: (None, 'not_running'),
    )
    try:
        assert w.cgroup_root == Path('/sys/fs/cgroup')
        inc = w.trip([w.trip_entry(cfg.sentinel(str(zone)), 'deleted', 1797292800.0)])
        assert inc is not None
        assert not os.path.exists(cfg.halt_lock_path)

        f1 = inc['phases']['freeze_scopes_1']
        f2 = inc['phases']['freeze_scopes_2']
        for phase in (f1, f2):
            assert phase['status'] == 'done'
            assert phase['drill'] is True
            assert phase['scopes'] == []
            assert phase['errors'] == []

        req_id = tw.enqueue_resume_request(cfg, force=True, incident_id=inc['id'], requester='drill-test')
        resp = w.resume_requested(os.path.join(cfg.state_dir, 'resume', f'{req_id}.json'))
        assert resp['status'] == 'resumed'

        inc_after = tw.read_json_strict(inc['record_path'])
        thawed = inc_after['resume_phases']['thawed']
        assert thawed['status'] == 'done'
        assert thawed['drill'] is True
        assert thawed['scopes'] == []
        assert thawed['errors'] == []
    finally:
        w.close()


# -----------------------------------------------------------------------------------------------
# Observation defect proofs (triage [ap:Z7K6U3] items 1 and 4; spec [ap:N9XCSJ])
# -----------------------------------------------------------------------------------------------

def test_read_linux_watches_and_status_parse_hex_wd(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Item 1: kernel /proc/<pid>/fdinfo writes inotify wd in hex (a-f, 10+); parse base 16 and keep (ino, sdev)."""
    folders: list[Path] = []
    for idx in range(10):
        folder = tmp_path / f'watched_{idx:02d}'
        folder.mkdir()
        (folder / tw.SENTINEL_NAME).write_text(tw.SENTINEL_TEXT, encoding='utf-8')
        folders.append(folder)

    ino = tw.Inotify()
    try:
        expected_wds: dict[tuple[int, int], int] = {}
        for folder in folders:
            sentinel = folder / tw.SENTINEL_NAME
            wd_f = ino.add(str(folder), tw.FOLDER_MASK)
            wd_s = ino.add(str(sentinel), tw.SENTINEL_MASK)
            fst = os.stat(folder)
            sst = os.stat(sentinel)
            expected_wds[(fst.st_ino, tw.kernel_dev_for_stat(fst))] = wd_f
            expected_wds[(sst.st_ino, tw.kernel_dev_for_stat(sst))] = wd_s

        assert len(expected_wds) == 20
        assert max(expected_wds.values()) >= 20

        raw_fdinfo = (Path('/proc') / str(os.getpid()) / 'fdinfo' / str(ino.fd)).read_text(encoding='utf-8')
        assert 'inotify wd:a ' in raw_fdinfo
        assert 'inotify wd:10 ' in raw_fdinfo

        # Live read_linux_watches must retain hex-letter wds (a-f) and decode 10+ as base 16 (not decimal).
        live_watches = tw.read_linux_watches(os.getpid())
        parsed_by_key = {
            (w['ino'], w['sdev']): w['wd']
            for w in live_watches
            if (w['ino'], w['sdev']) in expected_wds
        }
        assert parsed_by_key == expected_wds

        cfg = _make_cfg(tmp_path, linux_folders=folders)
        assert drill.linux_watches_armed(os.getpid(), cfg) is True

        # Exercise production status() -> _query_linux_watches() -> read_linux_watches() with real kernel fdinfo text.
        commit = 'd' * 40
        pub_root = tmp_path / 'published'
        for _rel_dst, rel_src in tw.CLOSURE_FILES:
            dst = pub_root / rel_src
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO_ROOT / rel_src, dst)
        (pub_root / '.published-source.json').write_text(
            json.dumps({
                'schema': 1,
                'repository': 'opencode-companion',
                'remote': 'origin',
                'branch': 'main',
                'commit': commit,
                'tree': 'e' * 40,
                'root': str(pub_root),
                'checkout': str(pub_root),
                'mode': 'published',
            }),
            encoding='utf-8',
        )
        install_dir = tmp_path / 'install'
        commit_dir = install_dir / 'commits' / commit
        for rel_dst, rel_src in tw.CLOSURE_FILES:
            dst = commit_dir / rel_dst
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pub_root / rel_src, dst)

        watcher_pid = 4343
        proc_root = tmp_path / 'proc'
        pdir = proc_root / str(watcher_pid)
        (pdir / 'fdinfo').mkdir(parents=True)
        (pdir / 'fdinfo' / str(ino.fd)).write_text(raw_fdinfo, encoding='utf-8')
        (pdir / 'stat').write_text(
            f'{watcher_pid} (python3) S 1 {watcher_pid} {watcher_pid} 0 -1 4194304 0 0 0 0 0 0 0 0 20 0 1 0 12345 0 0 0\n',
            encoding='utf-8',
        )
        (pdir / 'cmdline').write_bytes(
            b'/usr/bin/python3\0-I\0'
            + f'/usr/local/lib/oc-tripwire/commits/{commit}/oc_tripwire.py'.encode()
            + b'\0--config\0/etc/oc-tripwire/sentinels.toml\0watch\0'
        )
        boot_id_path = tmp_path / 'boot_id'
        boot_id_path.write_text('22222222-3333-4444-5555-666666666666\n', encoding='utf-8')

        def fake_systemctl(_cfg: tw.Config, _scope: str, *args: str) -> subprocess.CompletedProcess:
            if args[0] == 'is-active':
                return _cp(stdout='active\n')
            if args[0] == 'show' and 'MainPID' in args:
                return _cp(stdout=f'{watcher_pid}\n')
            raise AssertionError(f'unexpected systemctl args: {args}')

        rc = tw.status(
            cfg,
            install_dir=install_dir,
            proc_root=proc_root,
            boot_id_path=boot_id_path,
            source_root=pub_root,
            run_systemctl=fake_systemctl,
            linux_watches_fn=None,
        )
        out = capsys.readouterr().out
        assert rc == 0, out
        assert 'not armed' not in out, out
        for folder in folders:
            assert f'present · armed · {cfg.sentinel(str(folder))}' in out, out
    finally:
        ino.close()


def test_e_pipe_drains_reply_before_disconnect(tmp_path: Path) -> None:
    """Item 2: Start-ArmedPipeServer must WaitForPipeDrain before Disconnect, keeping normal client-disconnect handling."""
    ps_bin = shutil.which('powershell.exe')
    if ps_bin is None:
        win_ps = Path('/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
        if win_ps.is_file():
            ps_bin = str(win_ps)

    if ps_bin is not None:
        # Stage real oc_tripwire_watch.ps1 into tmp_path and convert paths for Windows PowerShell (zero live tasks/ProgramData).
        staged_ps1 = tmp_path / PS1_PATH.name
        shutil.copyfile(PS1_PATH, staged_ps1)
        log_file = tmp_path / 'watch.log'
        if os.name == 'nt':
            ps1_win = str(staged_ps1.resolve())
            log_win = str(log_file.resolve())
        else:
            ps1_win = subprocess.check_output(['wslpath', '-w', str(staged_ps1.resolve())], text=True).strip()
            log_win = subprocess.check_output(['wslpath', '-w', str(log_file.resolve())], text=True).strip()

        pipe_name = f'oc-tripwire-test-{uuid.uuid4().hex[:12]}'
        prod_query = tw._build_pipe_query_ps(pipe_name)
        prod_query_b64 = base64.b64encode(prod_query.encode('utf-8')).decode('ascii')

        harness = (
            "$ErrorActionPreference = 'Stop'\n"
            "$ProgressPreference = 'SilentlyContinue'\n"
            f". '{ps1_win.replace(chr(39), chr(39) * 2)}'\n"
            f"$pipeName = '{pipe_name}'\n"
            f"$cfg = [pscustomobject]@{{ pipe = $pipeName; log = '{log_win.replace(chr(39), chr(39) * 2)}' }}\n"
            "$armed = [string[]]@('E:\\dummy-a', 'E:\\dummy-b')\n"
            f"$prodQuery = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{prod_query_b64}'))\n"
            "Start-ArmedPipeServer $cfg $armed | Out-Null\n"
            "try {\n"
            "    # 1. Drain proof (zero sleep): client 1 connects and holds unread; client 2 connects and starts ReadLineAsync.\n"
            "    $cl1 = New-Object System.IO.Pipes.NamedPipeClientStream('.', $pipeName, [System.IO.Pipes.PipeDirection]::In)\n"
            "    $cl1.Connect(0)\n"
            "    $cl2 = New-Object System.IO.Pipes.NamedPipeClientStream('.', $pipeName, [System.IO.Pipes.PipeDirection]::In)\n"
            "    $cl2.Connect(5000)\n"
            "    $r2 = New-Object System.IO.StreamReader($cl2, [System.Text.Encoding]::UTF8)\n"
            "    $r2Task = $r2.ReadLineAsync()\n"
            "    $c2Early = $r2Task.Wait(200)\n"
            "    $r1 = New-Object System.IO.StreamReader($cl1, [System.Text.Encoding]::UTF8)\n"
            "    $line1 = $r1.ReadLine()\n"
            "    $cl1.Dispose()\n"
            "    $c2Done = $r2Task.Wait(5000)\n"
            "    $line2 = if ($c2Done) { $r2Task.GetAwaiter().GetResult() } else { $null }\n"
            "    $cl2.Dispose()\n"
            "\n"
            "    # 2. Early client disconnect without reading: server must catch IOException and keep serving.\n"
            "    $cl3 = New-Object System.IO.Pipes.NamedPipeClientStream('.', $pipeName, [System.IO.Pipes.PipeDirection]::In)\n"
            "    $cl3.Connect(0)\n"
            "    $cl3.Dispose()\n"
            "\n"
            "    # 3. Post-disconnect continuity + next listening instance readiness.\n"
            "    $cl4 = New-Object System.IO.Pipes.NamedPipeClientStream('.', $pipeName, [System.IO.Pipes.PipeDirection]::In)\n"
            "    $cl4.Connect(5000)\n"
            "    $r4 = New-Object System.IO.StreamReader($cl4, [System.Text.Encoding]::UTF8)\n"
            "    $line4 = $r4.ReadLine()\n"
            "    $cl4.Dispose()\n"
            "\n"
            "    # 4. Exact production _build_pipe_query_ps cross-process client check.\n"
            "    $psExe = Join-Path $env:SystemRoot 'System32\\WindowsPowerShell\\v1.0\\powershell.exe'\n"
            "    $prodOut = & $psExe -NoLogo -NoProfile -NonInteractive -Command $prodQuery 2>&1\n"
            "    $prodExit = $LASTEXITCODE\n"
            "    $prodLine = ($prodOut | Out-String).Trim()\n"
            "\n"
            "    $res = [ordered]@{\n"
            "        pid = [int]$PID\n"
            "        c2_early = [bool]$c2Early\n"
            "        line1 = $line1\n"
            "        line2 = $line2\n"
            "        line4 = $line4\n"
            "        prod_exit = [int]$prodExit\n"
            "        prod_line = $prodLine\n"
            "    }\n"
            "    [Console]::Out.WriteLine('RESULT_JSON:' + ($res | ConvertTo-Json -Compress))\n"
            "} finally {\n"
            "    Stop-ArmedPipeServer\n"
            "}\n"
        )
        encoded = base64.b64encode(harness.encode('utf-16-le')).decode('ascii')
        completed = subprocess.run(
            [ps_bin, '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert completed.returncode == 0, completed.stdout + '\n' + completed.stderr
        json_lines = [ln[len('RESULT_JSON:'):] for ln in completed.stdout.splitlines() if ln.startswith('RESULT_JSON:')]
        assert len(json_lines) == 1, completed.stdout + '\n' + completed.stderr
        res = json.loads(json_lines[0])
        expected_payload = {'pid': res['pid'], 'armed': ['E:\\dummy-a', 'E:\\dummy-b']}
        assert res['c2_early'] is False, f'server moved to client 2 before client 1 drained: {res}'
        assert res['line1'] is not None and json.loads(res['line1']) == expected_payload, res
        assert res['line2'] is not None and json.loads(res['line2']) == expected_payload, res
        assert res['line4'] is not None and json.loads(res['line4']) == expected_payload, res
        assert res['prod_exit'] == 0, res
        assert json.loads(res['prod_line']) == expected_payload, res

    # Static contract check (runs even without powershell.exe): Write -> WaitForPipeDrain -> Disconnect, zero Flush().
    ps1 = PS1_PATH.read_text(encoding='utf-8')
    start_pipe = _extract_ps_function(ps1, 'Start-ArmedPipeServer')
    idx_write = start_pipe.index('$connected.Write($payloadBytes, 0, $payloadBytes.Length)')
    idx_drain = start_pipe.index('$connected.WaitForPipeDrain()')
    idx_disc = start_pipe.index('$connected.Disconnect()')
    assert idx_write < idx_drain < idx_disc
    assert '$connected.Flush()' not in start_pipe
    assert 'catch [System.IO.IOException]' in start_pipe
    assert '$connected.Dispose()' in start_pipe
