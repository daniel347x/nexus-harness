"""Startup diagnostics and exact witness interpretation; no live host, state or native CLI."""
import asyncio
import io
import json
import os
from pathlib import Path
import sys

import pytest

import claude_headless.host as host_module
from claude_headless.host import Host
from test_claude_headless_host import auth, builder, until
from test_claude_headless_host import close


PROOF = {'pid': 123, 'start_ticks': '7', 'boot_id': 'fake-boot'}


@pytest.mark.parametrize('requested,receipt,current,expected', [
    ({'process_witness': PROOF}, {}, PROOF, 'starting'),
    ({'process_witness': PROOF}, {}, None, 'failed'),
    ({'process_witness': PROOF}, {}, {**PROOF, 'boot_id': 'another-boot'}, 'failed'),
    ({'process_witness': PROOF}, {}, {**PROOF, 'start_ticks': '8'}, 'failed'),
    ({}, {'process_witness': PROOF, 'phase': 'initializing'}, PROOF, 'starting'),
    ({}, {'process_witness': PROOF, 'phase': 'initialization_failed'}, None, 'unknown'),
    ({'process_witness': PROOF}, {'process_witness': PROOF, 'phase': 'initialization_failed'}, PROOF, 'failed'),
    ({'process_witness': PROOF}, {'process_witness': {**PROOF, 'pid': 456},
                                'phase': 'initialization_failed'}, PROOF, 'starting'),
    ({'process_witness': PROOF}, None, PROOF, 'starting'),
    ({}, {}, None, 'unknown'),
    ([], {}, None, 'unknown'),
])
def test_boot_start_state_uses_exact_attempt_and_never_a_stale_receipt(
        tmp_path, monkeypatch, capsys, requested, receipt, current, expected):
    source = Path(__file__).with_name('start_after_reboot.sh').read_text()
    body = source.split('<<\'PY\'\n', 1)[1].split('\nPY\n', 1)[0]
    path = tmp_path / 'host-start-receipt.json'
    path.write_text('not JSON' if receipt is None else json.dumps(receipt))
    monkeypatch.setattr(host_module, 'STATE_ROOT', tmp_path)
    monkeypatch.setattr(host_module, 'witness', lambda pid: current)
    monkeypatch.setattr(sys, 'argv', ['-', str(Path(__file__).parent), json.dumps(requested)])
    exec(compile(body, 'boot startup witness reader', 'exec'), {})
    assert capsys.readouterr().out.strip() == expected


def test_startup_phases_and_timings_reach_stderr_on_an_isolated_host(tmp_path, capsys):
    async def scenario():
        host = Host(tmp_path / 'state', tmp_path / 'h.sock', builder, auth)
        serving = asyncio.create_task(host.serve())
        try:
            await until(lambda: host.start_receipt.get('phase') == 'bound')
            assert host.startup['bound_at'] == host.start_receipt['observed_at']
            assert all(host.startup[key] >= 0 for key in ('store_open_ms', 'migrate_ms', 'reconstruct_ms'))
        finally:
            serving.cancel()
            await asyncio.gather(serving, return_exceptions=True)
            close(host)
    asyncio.run(scenario())
    lines = [line for line in capsys.readouterr().err.splitlines() if 'Claude host:' in line]
    assert len(lines) == 2
    assert 'Claude host: initializing;' in lines[0] and 'Claude host: bound;' in lines[1]
    assert all(f'pid={os.getpid()}; socket={tmp_path / "h.sock"};' in line for line in lines)
    assert 'T' in lines[0].split(' Claude host:', 1)[0]
    timing = json.loads(lines[1].split('startup=', 1)[1])
    assert timing['bound_at'] is not None and timing['reconstruct_ms'] >= 0


def test_phase_logging_flushes_even_when_the_optional_receipt_cannot_be_written(tmp_path, monkeypatch):
    from claude_headless import host_start

    class Output(io.StringIO):
        flushes = 0

        def flush(self):
            self.flushes += 1
            super().flush()

    def failed_receipt(*args, **kwargs):
        raise OSError('Synthetic receipt failure')

    host = Host.__new__(Host)
    host.root, host.socket_path = tmp_path, tmp_path / 'h.sock'
    host.start_operation = host.start_token = host.start_receipt = None
    host.source = None
    host.startup = {'bound_at': None}
    output = Output()
    monkeypatch.setattr(host_start, 'write_start_receipt', failed_receipt)
    monkeypatch.setattr(sys, 'stderr', output)
    host.publish_start_receipt('initializing')
    assert 'Claude host: initializing;' in output.getvalue() and output.flushes == 1
    assert host.start_receipt_error == 'OSError'


def test_a_broken_log_does_not_fail_startup_or_invalidate_the_bound_receipt(tmp_path, monkeypatch):
    from claude_headless import host_start

    class BrokenOutput:
        def write(self, text):
            raise ValueError('Synthetic closed log')

    host = Host.__new__(Host)
    host.root, host.socket_path = tmp_path, tmp_path / 'h.sock'
    host.start_operation = host.start_token = host.start_receipt = None
    host.source = None
    host.startup = {'bound_at': None}
    monkeypatch.setattr(host_start, 'write_start_receipt',
                        lambda *args, **kwargs: {'phase': kwargs['phase'], 'observed_at': 123.5})
    monkeypatch.setattr(sys, 'stderr', BrokenOutput())
    host.publish_start_receipt('bound')
    assert host.startup['bound_at'] == 123.5 and host.start_receipt['phase'] == 'bound'
    assert host.start_receipt_error is None


def test_detached_start_routes_startup_output_and_errors_to_the_private_log(tmp_path, monkeypatch, capsys):
    import claude_host

    class Started:
        pid = 123

    def spawn(args, **kwargs):
        assert args[-1] == 'serve'
        assert kwargs['stdout'] is kwargs['stderr']
        kwargs['stdout'].write(b'Synthetic startup output\nSynthetic startup error\n')
        return Started()

    import service_env
    monkeypatch.setattr(service_env, '_read_manager_env',
                        lambda: {'HOME': str(tmp_path), 'PATH': '/usr/bin:/bin'})
    monkeypatch.setattr(service_env, '_is_wsl', lambda: False)
    monkeypatch.setattr(claude_host, 'host_argv', lambda args: args)
    monkeypatch.setattr(claude_host.subprocess, 'Popen', spawn)
    monkeypatch.setattr(claude_host, 'witness', lambda pid: PROOF)
    monkeypatch.setattr(sys, 'argv', ['claude_host.py', '--state-root', str(tmp_path),
                                    '--socket-path', str(tmp_path / 'h.sock'), 'start'])
    # Skip the unrelated global account-transition inventory; the real root owner lock stays private.
    from contextlib import nullcontext
    monkeypatch.setattr(claude_host, 'start_admission', lambda *args: nullcontext())
    original_umask = os.umask(0o077)
    try:
        assert claude_host.main() == 0
    finally:
        os.umask(original_umask)
    reply = json.loads(capsys.readouterr().out)
    assert reply['status'] == 'start_requested' and reply['service_log'] == str(tmp_path / 'service.log')
    # The names-only build summary is written before the spawn, then the child's own output follows it.
    lines = (tmp_path / 'service.log').read_text().splitlines(keepends=True)
    assert lines[0].startswith('service=claude-host inventory=') and 'fallback=false' in lines[0], lines[0]
    assert ''.join(lines[1:]) == 'Synthetic startup output\nSynthetic startup error\n'
    assert (tmp_path / 'service.log').stat().st_mode & 0o777 == 0o600
