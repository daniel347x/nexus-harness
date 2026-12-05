"""Serve the actual App list route on an inert host for a browser-client contract check.

Run with the SDK Python, --ready pointing into the caller's scratch directory.
This is a fixture server, not a test runner or a production App startup.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import time
import uuid

os.environ['OPENCODE_BASE'] = 'http://127.0.0.1:1'
os.environ['OPENCODE_PASSWORD'] = 'inert-list-fixture'
import scratch_settings  # noqa: E402,F401
from test_claude_list import Host, NOW, row  # noqa: E402
from claude_live import ClaudeFacade  # noqa: E402
from claude_reader import ClaudeReader  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402


class NoLaunchRows:
    """The fixture never opens production host or usage databases."""
    def rows(self, ids):
        return {}

    def attach(self, rows, key):
        return rows


# @beacon[
#   id=opc-pane-tests@serve_list_fixture,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Scratch-only actual Handler and ClaudeList fixture for a Node client: full pages since deltas and exact held or indexed rows on an inert host. No live App host OpenCode or native-history source is read or restarted; ready JSON names the ephemeral address and test identities.,
# ]
def main():
    parser = argparse.ArgumentParser(description='Serve an inert actual App list route')
    parser.add_argument('--ready', type=Path, required=True)
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--rows', type=int, default=450)
    parser.add_argument('--seconds', type=float, default=180)
    args = parser.parse_args()
    scratch = Path('/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion')
    with tempfile.TemporaryDirectory(prefix='b1-http-fixture-', dir=scratch) as root:
        os.environ['CLAUDE_HISTORY_ROOT'] = root
        import server
        started = time.monotonic()
        outside = row(args.rows + 100, age=200 * 86400)
        host = Host([row(n, manager=n == 0) for n in range(args.rows)] + [outside])
        facade = ClaudeFacade(ClaudeReader([]), host, clock=lambda: NOW + time.monotonic() - started)
        httpd = ThreadingHTTPServer(('127.0.0.1', args.port), server.Handler)
        httpd.daemon_threads = True
        httpd.claude_reader, httpd.launch_rows = facade, NoLaunchRows()
        facade.list_launch_rows = httpd.launch_rows
        first = facade.sessions(storeRef=facade.store_ref)
        identity = first['sessions'][0]
        metadata = {'baseUrl': f'http://127.0.0.1:{httpd.server_port}', 'rows': args.rows,
                    'executionId': identity['executionId'], 'uuid': identity['uuid'],
                    'outsideExecutionId': outside['execution_id'], 'outsideUuid': outside['native_uuid'],
                    'unknownUuid': str(uuid.UUID(int=args.rows + 1_000_000)),
                    'version': facade.claude_list.snapshot.version}
        args.ready.write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(metadata), flush=True)
        timer = threading.Timer(args.seconds, httpd.shutdown)
        timer.daemon = True
        timer.start()
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=httpd.shutdown, daemon=True).start())
        try:
            httpd.serve_forever()
        finally:
            facade.claude_list.close()
            timer.cancel()
            httpd.server_close()
            args.ready.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
