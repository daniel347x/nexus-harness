"""Runner selection and completion reporting, without launching a browser or server."""
import json
import io
import subprocess
from unittest.mock import Mock, patch

import pytest

import run_browser_checks as runner
import run_browser_suite as named_runner


PHONE_NATIVE_DIALOG_SUITES = ('phone-manager', 'phone-opencode-managers')


def run_fixture(tmp_path, suite, *, real_time_markdown=False, marker='true', failed=0, exit_code=0,
                entry_point=runner, outer_timeout=False):
    """Supply the existing driver's JSON/DOM artifacts at the subprocess boundary."""
    receipt = tmp_path / 'receipts'
    receipt.mkdir()
    profile = tmp_path / 'profile'
    checks = {'passed': 14, 'failed': failed, 'checks': []}
    if marker == 'false':
        checks['error'] = 'Error: fixture wait did not settle · released send'
    attribute = f' data-test-passed="{marker}"' if marker else ''
    dom = f'<html><body{attribute}><pre id="results">{json.dumps(checks)}</pre></body></html>'

    def observe(command, **kwargs):
        if outer_timeout:
            raise subprocess.TimeoutExpired(command, kwargs['timeout'], stderr=b'observer was busy\n')
        (receipt / (suite + '.json')).write_text(json.dumps(checks))
        (receipt / (suite + '.dom')).write_text(dom)
        return subprocess.CompletedProcess(command, exit_code, stdout=dom.encode(), stderr=b'')

    args = (['run_browser_checks.py', '--receipt-dir', str(receipt), '--suite', suite]
            if entry_point is runner else ['run_browser_suite.py', '--receipt-dir', str(receipt), suite])
    if real_time_markdown:
        args.append('--real-time-markdown')
    with patch('sys.argv', args), \
            patch.object(entry_point, 'receipt_dir', return_value=receipt), \
            patch.object(entry_point, 'chrome_profile') as chrome_profile, \
            patch.object(entry_point, 'sweep_profiles'), patch.object(entry_point, 'check_nexus_md'), \
            patch.object(entry_point.http.server, 'ThreadingHTTPServer') as server, \
            patch.object(entry_point.threading, 'Thread'), patch.object(entry_point.time, 'sleep'), \
            patch.object(entry_point.subprocess, 'check_output', side_effect=AssertionError('runner startup must stay offline')), \
            patch.object(entry_point.subprocess, 'run', side_effect=observe) as process:
        server.return_value.server_port = 12345
        chrome_profile.return_value.__enter__.return_value = profile
        outcome = entry_point.main()
        server.return_value.shutdown.assert_called_once()
        server.return_value.server_close.assert_called_once()
        chrome_profile.return_value.__exit__.assert_called_once()
    return outcome, process.call_args, json.loads((receipt / 'browser.json').read_text())


@pytest.mark.parametrize('suite', PHONE_NATIVE_DIALOG_SUITES)
@pytest.mark.parametrize('real_time_markdown', [False, True])
def test_native_dialog_fixtures_use_real_frames(tmp_path, suite, real_time_markdown):
    outcome, call, results = run_fixture(tmp_path, suite, real_time_markdown=real_time_markdown)
    command = call.args[0]
    assert command[0] == runner.DEFAULT_LINUX_NODE
    assert command[1].endswith('/transcription-pane/tests/run_tap_browser.cjs')
    assert command[2] == f'http://127.0.0.1:12345/transcription-pane/tests/{suite}.html'
    assert command[5] == runner.HEADLESS_CHROME_WRAPPER
    assert command[-2:] == [suite, '90000' if suite == 'phone-manager' else '30000']
    assert call.kwargs['timeout'] == (105 if suite == 'phone-manager' else 45)
    assert not any('--virtual-time-budget' in arg for arg in command)
    assert outcome == 0
    assert results[0]['suite'] == suite
    assert results[0]['passed'] is True
    assert results[0]['checks'] == 14


@pytest.mark.parametrize('suite', PHONE_NATIVE_DIALOG_SUITES)
@pytest.mark.parametrize('entry_point', [runner, named_runner], ids=['policy', 'named'])
@pytest.mark.parametrize('marker,failed,exit_code', [
    ('false', 0, 0),  # OpenCode's caught wait exception has zero false assertions.
    ('', 0, 0),       # A positive prefix is not a completed fixture.
    ('true', 1, 0),
    ('true', 0, 1),
])
def test_native_dialog_fixtures_keep_completion_and_failure_reporting(tmp_path, suite, entry_point,
                                                                    marker, failed, exit_code):
    outcome, _, results = run_fixture(tmp_path, suite, marker=marker, failed=failed, exit_code=exit_code,
                                      entry_point=entry_point)
    assert outcome == 1
    assert results[0]['passed'] is False
    assert results[0]['checks'] == 14
    assert results[0]['failures'] == failed


@pytest.mark.parametrize('suite', PHONE_NATIVE_DIALOG_SUITES)
def test_named_native_dialog_fixtures_accept_true_completion(tmp_path, suite):
    outcome, call, results = run_fixture(tmp_path, suite, entry_point=named_runner)
    command = call.args[0]
    assert command[0] == runner.DEFAULT_LINUX_NODE
    assert command[1].endswith('/transcription-pane/tests/run_tap_browser.cjs')
    assert command[2] == f'http://127.0.0.1:12345/transcription-pane/tests/{suite}.html'
    assert command[5] == runner.HEADLESS_CHROME_WRAPPER
    assert command[-1] == suite  # The driver retains its existing default observation horizon.
    assert call.kwargs['timeout'] == 45
    assert not any('--virtual-time-budget' in arg for arg in command)
    assert outcome == 0
    assert results[0]['suite'] == suite
    assert results[0]['passed'] is True
    assert results[0]['checks'] == 14


@pytest.mark.parametrize('rows', [5700, 8700])
def test_window_scale_selects_one_size_and_keeps_the_collection_window(tmp_path, rows):
    suite = f'conversation-window-scale-{rows}'
    outcome, call, results = run_fixture(tmp_path, suite, real_time_markdown=True)
    command = call.args[0]
    assert suite not in runner.SUITES
    assert command[1].endswith('/transcription-pane/tests/run_tap_browser.cjs')
    assert command[2] == f'http://127.0.0.1:12345/transcription-pane/tests/conversation-window-scale.html?rows={rows}'
    assert command[-2:] == [suite, '240000']
    assert call.kwargs['timeout'] == 255
    assert outcome == 0
    assert [(row['suite'], row['passed']) for row in results] == [(suite, True)]


def test_window_scale_outer_timeout_has_an_explicit_non_run_receipt(tmp_path):
    suite = 'conversation-window-scale-8700'
    outcome, call, results = run_fixture(tmp_path, suite, outer_timeout=True)
    assert call.kwargs['timeout'] == 255
    assert outcome == 1
    [row] = results
    assert row['suite'] == suite
    assert row['passed'] is False
    assert row['non_run'] is True
    assert row['checks'] is None
    assert row['failures'] is None
    assert row['reason'] == 'outer collection timeout after 255 s'
    stderr = (tmp_path / 'receipts' / (suite + '.stderr')).read_text()
    assert stderr == 'observer was busy\nouter collection timeout after 255 s\n'


@pytest.mark.parametrize('suite,fixture,budget', [
    ('rounds-list', 'rounds-list.html', 90000),
    ('rounds-tags', 'rounds-tags.html', 90000),
    ('rounds-tags-scale', 'rounds-tags.html?scale=1', 240000),
])
def test_rounds_tags_and_retained_rounds_oracles_use_real_frames(tmp_path, suite, fixture, budget):
    outcome, call, results = run_fixture(tmp_path, suite)
    command = call.args[0]
    assert command[1].endswith('/transcription-pane/tests/run_tap_browser.cjs')
    assert command[2] == f'http://127.0.0.1:12345/transcription-pane/tests/{fixture}'
    assert command[-2:] == [suite, str(budget)]
    assert not any('--virtual-time-budget' in arg for arg in command)
    assert (suite in runner.SUITES) is (suite != 'rounds-tags-scale')
    assert outcome == 0 and results[0]['passed'] is True


@pytest.mark.parametrize('suite,fixture,budget', [
    ('view-tags', 'view-tags.html', 90000),
    ('view-tags-scale-3000', 'view-tags.html?scale=3000', 240000),
])
def test_view_tags_use_real_frames_and_keep_scale_opt_in(tmp_path, suite, fixture, budget):
    outcome, call, results = run_fixture(tmp_path, suite)
    command = call.args[0]
    assert command[1].endswith('/transcription-pane/tests/run_tap_browser.cjs')
    assert command[2] == f'http://127.0.0.1:12345/transcription-pane/tests/{fixture}'
    assert command[-2:] == [suite, str(budget)]
    assert (suite in runner.SUITES) is (suite == 'view-tags')
    assert not any('--virtual-time-budget' in arg for arg in command)
    assert outcome == 0 and results[0]['passed'] is True


@pytest.mark.parametrize('entry_point', [runner, named_runner], ids=['policy', 'named'])
def test_dump_dom_suites_launch_strictly_through_headless_chrome_wrapper(tmp_path, entry_point):
    outcome, call, results = run_fixture(tmp_path, 'model-picker', entry_point=entry_point)
    command = call.args[0]
    assert command[0] == 'bash'
    assert command[1] == runner.HEADLESS_CHROME_WRAPPER
    assert command[2] == '--full-chrome'
    assert '--dump-dom' in command
    assert not any(arg.startswith('--headless') for arg in command)
    assert not any(arg.startswith('--user-data-dir') for arg in command)
    assert outcome == 0 and results[0]['passed'] is True


def test_browser_pair_refuses_windows_exe_binaries():
    import argparse
    parser = argparse.ArgumentParser()
    runner.add_browser_options(parser)
    for bad in (
        ['--chrome', '/mnt/c/Program Files/Google/Chrome/Application/chrome.exe'],
        ['--node', '/mnt/c/Program Files/nodejs/node.exe'],
    ):
        args = parser.parse_args(bad)
        with pytest.raises(SystemExit):
            runner.browser_pair(parser, args)


@pytest.mark.parametrize('endpoint', ['/api/app/metadata', '/transcription-pane/tests/v2-tag-close-metadata.json'])
def test_fixture_handler_serves_the_real_builder_without_starting_the_app(endpoint):
    handler = runner.FixtureFiles.__new__(runner.FixtureFiles)
    handler.path = endpoint
    handler.wfile = io.BytesIO()
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock()
    payload = b'{"commit":"fixture builder output"}\n'
    with patch.object(runner.subprocess, 'check_output', return_value=payload) as build:
        handler.do_GET()
    command = build.call_args.args[0]
    assert command == [runner.sys.executable, '-c',
                       'import json, app_metadata; print(json.dumps(app_metadata.build_metadata()))']
    assert build.call_args.kwargs['cwd'] == runner.REPO_ROOT
    assert build.call_args.kwargs['timeout'] == 60
    handler.send_response.assert_called_once_with(200)
    handler.send_header.assert_called_once_with('Content-Type', 'application/json')
    assert handler.wfile.getvalue() == payload
