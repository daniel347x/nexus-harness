"""The actual App log formatter, without launching or restarting the live App."""
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch
from io import StringIO

import scratch_settings
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class PaneLoggingTests(unittest.TestCase):
    def test_every_line_including_traceback_lines_gets_a_clock(self):
        import logging
        import tempfile
        scripts_dir = Path(__file__).resolve().parents[2] / 'scripts'
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        import diagnostic_log

        # start.sh must not spawn un-scrubbed awk or process-substitution log pipe helpers.
        start_text = (Path(__file__).resolve().parents[1] / 'start.sh').read_text(encoding='utf-8')
        self.assertNotIn("awk '", start_text)
        self.assertNotIn('> >(', start_text)
        self.assertIn('--log-file "$LOG"', start_text)

        source = 'App started\nTraceback:\n  a stack line\nan error\n'
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / 'pane.log'
            stream = server._TimestampedDiagnosticStream(diagnostic_log.DiagnosticLog(log_path))
            stream.write(source)
            stream.flush()
            lines = log_path.read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 4)
            for line in lines:
                self.assertRegex(line, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} ')
            self.assertEqual('\n'.join(line.split(' ', 1)[1] for line in lines) + '\n', source)

            # _install_diagnostic_log wires stdout, stderr, and root StreamHandlers cleanly without pipes.
            orig_out, orig_err = sys.stdout, sys.stderr
            root_logger = logging.getLogger()
            handler = logging.StreamHandler(orig_err)
            root_logger.addHandler(handler)
            try:
                installed = server._install_diagnostic_log(log_path)
                self.assertIs(sys.stderr, installed)
                self.assertIs(handler.stream, installed)
                print('installed stdout line', flush=True)
                sys.stderr.write('installed stderr line\n')
            finally:
                root_logger.removeHandler(handler)
                sys.stdout, sys.stderr = orig_out, orig_err
            final_text = log_path.read_text(encoding='utf-8')
            self.assertIn('installed stdout line', final_text)
            self.assertIn('installed stderr line', final_text)

    def test_departed_list_request_logs_one_line_and_no_store_failure(self):
        handler = object.__new__(server.Handler)
        handler.headers = {}
        handler.command = 'GET'
        output = StringIO()
        with patch.object(handler, '_claude_origin'), \
                patch.object(handler, '_history_connected', return_value=False), \
                patch.object(server.sys, 'stderr', output):
            handler._claude_route('/api/claude/sessions', 'role=Manager')
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0].removeprefix('claude list '))
        self.assertEqual(record['route'], '/api/claude/sessions?role=Manager')
        self.assertEqual((record['rows'], record['outcome'], record['client_gone']), (0, 'client left', True))
        self.assertEqual((record['host_ms'], record['waited_ms']), (0, 0))
        self.assertGreaterEqual(record['app_ms'], 0)

    def _stub_reader(self):
        return type('R', (), {k: None for k in ('sessions', 'events', 'subagents', 'context', 'artifact', 'snapshot')})()

    def test_delivered_list_answer_logs_client_gone_false_after_post_send_fin(self):
        handler = object.__new__(server.Handler)
        handler.headers = {'X-Pane-Tab': 'fin-check'}
        handler.command = 'GET'
        handler.server = type('S', (), {'claude_reader': self._stub_reader()})()
        connected = {'ok': True}
        sent = []
        output = StringIO()

        def fake_send(code, body, *args, **kwargs):
            sent.append((code, body))
            connected['ok'] = False  # fast loopback client sends HTTP/1.0 FIN immediately after receiving the reply

        with patch.object(handler, '_claude_origin'), \
                patch.object(handler, '_history_connected', side_effect=lambda: connected['ok']), \
                patch.object(handler, '_claude_history_read', return_value={'sessions': [{'id': '1'}], 'delta': True}), \
                patch.object(handler, '_send', side_effect=fake_send), \
                patch.object(server.sys, 'stderr', output):
            handler._claude_route('/api/claude/sessions', 'role=Manager&since=abc.1')
        self.assertEqual(len(sent), 1)
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0].removeprefix('claude list '))
        self.assertEqual((record['rows'], record['outcome'], record['client_gone']), (1, 'answered', False))

    def test_client_departed_before_send_skips_send_and_logs_client_gone_true(self):
        handler = object.__new__(server.Handler)
        handler.headers = {'X-Pane-Tab': 'pre-send-gone'}
        handler.command = 'GET'
        handler.server = type('S', (), {'claude_reader': self._stub_reader()})()
        connected = {'ok': True}
        output = StringIO()

        def fake_read(*args, **kwargs):
            connected['ok'] = False  # client left after read, before response send
            return {'sessions': [{'id': '1'}], 'delta': True}

        with patch.object(handler, '_claude_origin'), \
                patch.object(handler, '_history_connected', side_effect=lambda: connected['ok']), \
                patch.object(handler, '_claude_history_read', side_effect=fake_read), \
                patch.object(handler, '_send', side_effect=AssertionError('must not send to departed client')), \
                patch.object(server.sys, 'stderr', output):
            handler._claude_route('/api/claude/sessions', 'role=Manager&since=abc.1')
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0].removeprefix('claude list '))
        self.assertEqual((record['outcome'], record['client_gone']), ('client left', True))
