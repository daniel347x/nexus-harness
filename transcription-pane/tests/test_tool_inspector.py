"""Scratch-path, bounded-JSON, and static tool-record-text.js contracts (9h; ToolMailbox removed).

Never uses live OpenCode, installed service credentials, browser actions or paid requests.
"""
import scratch_settings
import email.message
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import browser_scratch as scratch_paths

spec = importlib.util.spec_from_file_location("tool_inspector_pane", pathlib.Path(__file__).resolve().parents[1] / "server.py")
pane = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pane)

ORIGIN = "http://127.0.0.1:9899"
PANE_ORIGIN = "http://127.0.0.1:9911"
SESSION_PATH = "/api/session/ses_fixture"
MESSAGE_PATH = SESSION_PATH + "/message/msg_fixture"


def selection(**extra):
    result = {
        "origin": ORIGIN, "instanceId": "instance-fixture", "sessionId": "ses_fixture",
        "messageId": "msg_fixture", "partId": "part_fixture", "selectorId": "selector_fixture",
        "sequence": 1, "observedAt": 1000000, "toolName": "workflowy_node",
        "sessionTitle": "selected session", "workspaceName": "offline workspace",
        "association": {"sessionCreated": 100, "directory": "/fixture/project",
                        "messageCreated": 200, "toolName": "workflowy_node", "callId": "call_fixture"},
    }
    result.update(extra)
    return result


def records():
    part = {"id": "part_fixture", "type": "tool", "name": "workflowy_node", "callID": "call_fixture",
            "state": {"status": "completed", "input": {"verb": "read", "params": {"node_handle": "fixture"}},
                      "output": "saved output", "metadata": {"provenance": "unchanged"}}}
    session = {"id": "ses_fixture", "time": {"created": 100}, "location": {"directory": "/fixture/project"}}
    message = {"id": "msg_fixture", "sessionID": "ses_fixture", "time": {"created": 200, "completed": 300},
               "content": [{"id": "other_part", "type": "text", "text": "not returned"}, part]}
    return session, message


class ScratchPathsTests(unittest.TestCase):
    """The shared fixture/browser scratch contract, without launching Chrome."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=scratch_paths.scratch_dir('fixtures'))
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name) / 'override'
        env = patch.dict(os.environ, OC_SCRATCH=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def test_external_default_override_parts_and_receipt_containment(self):
        self.assertEqual(scratch_paths.DEFAULT_ROOT.parent.name, 'oc-scratch')
        self.assertEqual(scratch_paths.scratch_root(), self.root)
        for part in ('profiles', 'receipts', 'fixtures/inspector'):
            self.assertTrue(scratch_paths.scratch_dir(part).is_dir())
        receipt = scratch_paths.receipt_dir(self.root / 'receipts' / 'check')
        self.assertTrue(receipt.is_dir())
        with self.assertRaises(ValueError):
            scratch_paths.receipt_dir(pathlib.Path(self.temp.name) / 'outside')

    def test_profile_cleanup_success_and_failure_preserve_receipts(self):
        receipt = scratch_paths.receipt_dir(self.root / 'receipts' / 'check') / 'result.json'
        receipt.write_text('{}')
        with scratch_paths.chrome_profile('chrome-check-') as profile:
            self.assertEqual(profile.parent, self.root / 'profiles')
            (profile / 'Chrome state').write_text('disposable')
        self.assertFalse(profile.exists())
        with self.assertRaisesRegex(RuntimeError, 'suite failed'):
            with scratch_paths.chrome_profile('chrome-shot-') as failed:
                raise RuntimeError('suite failed')
        self.assertFalse(failed.exists())
        self.assertEqual(receipt.read_text(), '{}')

    def test_profile_removal_retries_a_windows_lock(self):
        with patch.object(scratch_paths.shutil, 'rmtree', side_effect=[PermissionError('locked'), None]) as remove, \
                patch.object(scratch_paths.time, 'sleep') as sleep:
            self.assertTrue(scratch_paths.remove_profile(self.root / 'profiles' / 'locked'))
        self.assertEqual(remove.call_count, 2)
        sleep.assert_called_once_with(0.1)

    def test_locked_profile_is_left_for_next_sweep_without_masking_failure(self):
        with patch.object(scratch_paths.shutil, 'rmtree', side_effect=PermissionError('locked')) as remove, \
                patch.object(scratch_paths.time, 'sleep'), patch('sys.stderr', new=io.StringIO()) as stderr:
            with self.assertRaisesRegex(RuntimeError, 'original failure'):
                with scratch_paths.chrome_profile('chrome-locked-') as profile:
                    raise RuntimeError('original failure')
        self.assertEqual(remove.call_count, 6)
        self.assertTrue(profile.is_dir())
        self.assertIn('left for the next sweep', stderr.getvalue())

    def test_startup_sweep_only_removes_old_profiles(self):
        profiles = scratch_paths.scratch_dir('profiles')
        stale = profiles / 'chrome-crashed'
        fresh = profiles / 'chrome-running'
        stale.mkdir()
        fresh.mkdir()
        os.utime(stale, (1, 1))
        receipt = scratch_paths.receipt_dir(self.root / 'receipts' / 'old') / 'result.json'
        receipt.write_text('{}')
        os.utime(receipt.parent, (1, 1))
        scratch_paths.sweep_profiles()
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.is_dir())
        self.assertTrue(receipt.is_file())

    def test_all_five_runners_cleanup_profiles_on_browser_timeout(self):
        import capture_pane_shots
        import capture_phone_shots
        import run_browser_checks
        import run_browser_suite
        import run_diff_view_browser
        for runner, args in (
                (run_browser_checks, ['--receipt-dir', str(self.root / 'receipts/checks'), '--suite', 'tool-inspector']),
                (run_browser_suite, ['--receipt-dir', str(self.root / 'receipts/suite'), 'tool-inspector']),
                (capture_phone_shots, ['--out', str(self.root / 'receipts/phone'), '--shots', 'chat']),
                (capture_pane_shots, ['--out', str(self.root / 'receipts/pane'), '--shots', 'collapsed']),
                (run_diff_view_browser, [])):
            with self.subTest(runner=runner.__name__), \
                    patch('sys.argv', [runner.__name__, *args]), \
                    patch.object(runner.http.server, 'ThreadingHTTPServer') as srv, \
                    patch.object(runner.threading, 'Thread'), patch.object(runner.time, 'sleep'), \
                    patch.object(runner.subprocess, 'run', side_effect=subprocess.TimeoutExpired('chrome', 1)):
                with self.assertRaises(subprocess.TimeoutExpired):
                    runner.main()
                self.assertEqual(list((self.root / 'profiles').iterdir()), [])
                srv.return_value.shutdown.assert_called_once()
                srv.return_value.server_close.assert_called_once()


class InspectorHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), pane.Handler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=2)

        cls.addClassCleanup(cleanup)
        cls.base = f"http://127.0.0.1:{srv.server_port}"

    def call(self, path, method="GET", data=None, headers=None):
        h = dict(headers or {})
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as e:
            response = e
        with response:
            raw = response.read()
            return response.status, json.loads(raw) if raw and "application/json" in response.headers.get("Content-Type", "") else raw, response.headers

    def test_shared_browser_snapshot_script_exists_and_no_general_escape(self):
        expected = pathlib.Path(pane.__file__).resolve().parent / "static/tool-record-text.js"
        self.assertTrue(expected.is_file())
        self.assertIn(b"opcToolText", expected.read_bytes())
        # Unversioned asset routes and path-traversal attempts are refused (404).
        self.assertEqual(self.call("/tool-record-text.js")[0], 404)
        self.assertEqual(self.call("/../server.py")[0], 404)

    def test_removed_mailbox_routes_are_absent(self):
        self.assertFalse(hasattr(pane, "ToolMailbox"))
        self.assertFalse(hasattr(pane, "OPENCODE_BASE"))
        for path, method in (("/api/tool-selection", "GET"), ("/api/tool-selection", "POST"),
                             ("/api/tool-selection/clear", "POST"), ("/api/tool-record", "GET")):
            self.assertEqual(self.call(path, method)[0], 404, (path, method))

    def test_bounded_body_reader_rejects_bad_lengths_and_transfer_encoding(self):
        handler = object.__new__(pane.Handler)
        for headers in ({}, {"Content-Length": "-1"}, {"Content-Length": "bad"},
                        {"Content-Length": "1" * 5000},
                        {"Content-Length": "10", "Transfer-Encoding": "chunked"}):
            handler.headers = headers
            handler.rfile = io.BytesIO(b"{}")
            with self.assertRaises(pane.ToolError) as caught:
                handler._bounded_json(32 * 1024)
            self.assertEqual(caught.exception.code, 400)
        handler.headers = {"Content-Length": "999999"}
        with self.assertRaises(pane.ToolError) as caught:
            handler._bounded_json(32 * 1024)
        self.assertEqual(caught.exception.code, 413)
        handler.headers = email.message.Message()
        handler.headers.add_header("Content-Length", "2")
        handler.headers.add_header("Content-Length", "20")
        with self.assertRaises(pane.ToolError) as caught:
            handler._bounded_json(32 * 1024)
        self.assertEqual(caught.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
