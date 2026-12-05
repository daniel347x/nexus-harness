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
        start = Path(__file__).resolve().parents[1] / 'start.sh'
        formatter = re.search(r"awk '([^']+)'", start.read_text()).group(1)
        source = 'App started\nTraceback:\n  a stack line\nan error\n'
        result = subprocess.run(['awk', formatter], input=source, text=True,
                                capture_output=True, check=True, timeout=5)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 4)
        for line in lines:
            self.assertRegex(line, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} ')
        self.assertEqual('\n'.join(line.split(' ', 1)[1] for line in lines) + '\n', source)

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
