#!/usr/bin/env python3
"""Test actual detachment and closed caller pipes using a harmless fake server."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest


class LaunchTests(unittest.TestCase):
    def test_launcher_returns_while_child_survives_and_pipe_is_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake = root/'fake-opencode'
            fake.write_text('#!/bin/sh\nexec sleep 60\n')
            fake.chmod(0o700)
            script_dir = Path(__file__).resolve().parent
            code = ('import sys; sys.path.insert(0,sys.argv[1]); from pathlib import Path; '
                    'import opencode_server as s; p=s.spawn_server(Path(sys.argv[2]),Path(sys.argv[3])); print(p.pid)')
            result = subprocess.run([sys.executable,'-c',code,str(script_dir),str(fake),str(root/'log')],
                                    capture_output=True,text=True,timeout=5,check=True)
            pid = int(result.stdout.strip())
            try:
                os.kill(pid,0)
                self.assertEqual(os.getsid(pid), pid)
                self.assertEqual(os.readlink(f'/proc/{pid}/fd/0'), '/dev/null')
                self.assertEqual(os.readlink(f'/proc/{pid}/fd/1'), str(root/'log'))
                self.assertEqual(os.readlink(f'/proc/{pid}/fd/2'), str(root/'log'))
            finally:
                os.kill(pid,signal.SIGTERM)


if __name__ == '__main__':
    unittest.main()
