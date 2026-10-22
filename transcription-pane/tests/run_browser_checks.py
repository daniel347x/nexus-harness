"""Actual-markup checks with inert IO, isolated Chrome and ephemeral loopback HTTP.

HTTP supplies real same-origin postMessage semantics (unlike file://).
No production pane, native host, credentials or browser profile is used.
"""
import argparse
import functools
import html
import http.server
import json
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

SUITES = ('claude-live-sessions', 'claude-manager', 'claude-sessions', 'claude-mode',
          'claude-voice', 'tool-inspector', 'claude-target-stability', 'message-markdown',
          'claude-follow', 'refine-context', 'phone-manager', 'phone-programs', 'phone-viewer', 'phone-glare', 'opencode-conversations',
          'teams-break', 'diff-view')


class FixtureFiles(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith('/sessions'):
            self.send_response(204)  # Initial lazy navigation; fixture replaces it.
            self.end_headers()
            return
        try:
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt-dir', type=Path, required=True)
    parser.add_argument('--chrome', default='/mnt/c/Program Files/Google/Chrome/Application/chrome.exe')
    parser.add_argument('--real-time-markdown', action='store_true',
                        help='Run Markdown via Windows Node/Chrome CDP without virtual time for real timing receipts')
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    receipt = args.receipt_dir.resolve()
    receipt.relative_to(repo / 'tmp')
    receipt.mkdir(parents=True, exist_ok=True)
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(FixtureFiles, directory=str(repo)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(2)  # Fixture-only: WSL's Windows loopback port forwarding startup.
    results = []
    try:
        for suite in SUITES:
            profile = repo / 'tmp' / ('chrome-pane-check-' + uuid.uuid4().hex)
            if suite == 'message-markdown' and args.real_time_markdown:
                windows = lambda p: str(p).replace('/mnt/e/', 'E:/').replace('/mnt/c/', 'C:/')
                process = subprocess.run(['/mnt/c/Program Files/nodejs/node.exe',
                    windows(repo / 'transcription-pane/tests/run_markdown_browser.cjs'),
                    f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/{suite}.html',
                    windows(receipt), windows(profile), windows(args.chrome)], capture_output=True, timeout=45)
                (receipt / (suite + '.stderr')).write_bytes(process.stderr)
                checks_file = receipt / (suite + '.json')
                checks = json.loads(checks_file.read_text()) if checks_file.is_file() else {}
                ok = process.returncode == 0 and checks.get('failed') == 0
                results.append(dict(suite=suite, exit=process.returncode, passed=ok,
                                    checks=checks.get('passed'), failures=checks.get('failed'),
                                    timings=checks.get('timings'), profile=str(profile)))
                print(json.dumps(results[-1]), flush=True)
                (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
                continue
            process = subprocess.run([args.chrome, '--headless=new', '--disable-gpu', '--no-first-run',
                '--no-default-browser-check', '--virtual-time-budget=16000', '--window-size=1400,1000',
                '--user-data-dir=' + str(profile).replace('/mnt/e/', 'E:/'), '--dump-dom',
                f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/{suite}.html'],
                capture_output=True, timeout=45)
            (receipt / (suite + '.dom')).write_bytes(process.stdout)
            (receipt / (suite + '.stderr')).write_bytes(process.stderr)
            dom = process.stdout.decode('utf-8', errors='replace')
            match = re.search(r'<pre id="results">(.*?)</pre>', dom, re.S)
            checks = json.loads(html.unescape(match[1])) if match else {}
            if isinstance(checks, list):
                checks = dict(passed=sum(c.get('passed') is True for c in checks),
                              failed=sum(c.get('passed') is not True for c in checks))
            ok = (process.returncode == 0 and 'data-test-passed="true"' in dom and
                  'data-test-passed="false"' not in dom and checks.get('failed') == 0)
            results.append(dict(suite=suite, exit=process.returncode, passed=ok,
                                checks=checks.get('passed'), failures=checks.get('failed'), profile=str(profile)))
            print(json.dumps(results[-1]), flush=True)
            (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
    finally:
        server.shutdown()
        server.server_close()
    return 0 if len(results) == len(SUITES) and all(r['passed'] for r in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
