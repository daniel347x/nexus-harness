"""Capture PNG screenshots of the Claude-mode right pane from the offline visual fixture.

Serves the repository on an ephemeral loopback port (fixture files only; no pane server,
host or credentials) and drives an isolated headless Chrome profile under <repo>/tmp.
Usage: python3 transcription-pane/tests/capture_pane_shots.py --out tmp/pane-round2/shots
"""
import argparse
import functools
import http.server
from pathlib import Path
import subprocess
import threading
import time
import uuid

SHOTS = ('collapsed', 'expanded', 'sidebar', 'paused', 'activity', 'folded', 'hover', 'child')


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--chrome', default='/mnt/c/Program Files/Google/Chrome/Application/chrome.exe')
    parser.add_argument('--size', default='1500,950')
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    out = args.out.resolve()
    out.relative_to(repo / 'tmp')
    out.mkdir(parents=True, exist_ok=True)
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=str(repo)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(2)  # WSL -> Windows loopback forwarding startup
    windows = lambda p: str(p).replace('/mnt/e/', 'E:/').replace('/mnt/c/', 'C:/')
    try:
        for shot in SHOTS:
            profile = repo / 'tmp' / ('chrome-pane-shot-' + uuid.uuid4().hex)
            target = out / ('right-pane-' + shot + '.png')
            subprocess.run([args.chrome, '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
                            '--hide-scrollbars', '--virtual-time-budget=6000', '--window-size=' + args.size,
                            '--user-data-dir=' + windows(profile), '--screenshot=' + windows(target),
                            f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/pane-ui-demo.html?shot={shot}'],
                           capture_output=True, timeout=60)
            print(target, target.is_file() and target.stat().st_size)
    finally:
        server.shutdown()


if __name__ == '__main__':
    main()
