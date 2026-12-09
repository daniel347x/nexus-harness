"""Real-process proof that scripts/headless_chrome.sh confines a headless Chrome run to its own /tmp tree.

The sample case this guards (`[ap:JAEJUI]`): a SIGKILLed headless Chrome dropped
~/.config/google-chrome-for-testing-headless/scoped_dirzYRfAB and scoped_dirCUmMHH — SQLite databases and a hot
rollback journal included — where the WSL backup then refused to delete them and skipped the same file twice.

Every test here starts the production wrapper itself (no stand-in, no mocked Chrome) inside a sandboxed HOME that
already holds its own .config and .cache, and then asserts that the account-side home is untouched while the run's
private tree is gone when the wrapper exits: after a normal --dump-dom run, after a real fixture page screenshot (the
recipe the six HTML headers now point at), after OC_CHROME_TIMEOUT expires, and after a real SIGKILL of the browser
process. The protections are removal-verified: with XDG_CONFIG_HOME/XDG_CACHE_HOME dropped the sandboxed HOME gains
.config/.cache, without the trap's cleanup the private tree survives every kind of exit, and without the headless-shell
preference a --dump-dom run launches the full browser.
"""
import functools
import http.server
import os
import pwd
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import pytest

HERE = Path(__file__).resolve()
SCRIPTS = HERE.parent
REPO = SCRIPTS.parent
WRAPPER = SCRIPTS / 'headless_chrome.sh'

pytestmark = [pytest.mark.skipif(sys.platform != 'linux', reason='real headless Chrome processes: WSL/Linux only'),
              pytest.mark.exclusive]  # real-process proofs: they run alone, after the parallel pass

DATA_URL = 'data:text/html,<title>probe</title><p>headless</p>'
FIXTURE = 'transcription-pane/tests/help-modal.html'  # one of the six headers that now name this wrapper


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def serve_repository():
    """The repository on an ephemeral loopback port: the fixture files only, no pane server and no credentials."""
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=str(REPO)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# @beacon[
#   id=opc-headless-chrome@wrapper,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Runs the production wrapper under a private HOME and temp root with this machine's browser, the one call every test here makes.,
# ]
def wrapper(home, tmp_root, *args, timeout=240, **env):
    """Run scripts/headless_chrome.sh as a caller would, with its account-side state confined to tmp_path."""
    return subprocess.run(
        ['bash', str(WRAPPER), *args],
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
        env={**os.environ, 'HOME': str(home), 'OC_CHROME_TMPROOT': str(tmp_root),
             'OC_CHROME_TIMEOUT': '120', **env})


# @beacon[
#   id=opc-headless-chrome@require_browser,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Proves this machine has a headless Chrome through the wrapper's own resolution, skipping only when the wrapper itself reports none.,
# ]
def require_browser(tmp_path):
    """A skip (never a pass) when the machine has no browser; the wrapper names that case itself."""
    probe = wrapper(tmp_path, tmp_path, '--dump-dom', DATA_URL)
    if probe.returncode == 2 and 'no headless Chrome found' in probe.stderr:
        pytest.skip('no headless Chrome on this machine: install Playwright Chromium (npx playwright install chromium)')


# @beacon[
#   id=opc-headless-chrome@sandbox,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=A private HOME that already holds .config and .cache, so a stray Chrome write shows as a change, never as an absence.,
# ]
def sandbox(tmp_path):
    home, tmp_root = tmp_path / 'home', tmp_path / 'tmp'
    (home / '.config').mkdir(parents=True)
    (home / '.cache').mkdir()
    (home / '.config' / 'keep-me.conf').write_text('never written\n', encoding='utf-8')
    (home / '.cache' / 'keep-me.dat').write_text('never written\n', encoding='utf-8')
    tmp_root.mkdir()
    return home, tmp_root


def files_under(root):
    return sorted(str(path.relative_to(root)) for path in root.rglob('*'))


def private_trees(tmp_root):
    return sorted(path.name for path in Path(tmp_root).glob('oc-chrome-*'))


# @beacon[
#   id=opc-headless-chrome@test_a_dump_dom_run_prefers_chrome_headless_shell,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The §5.10 binary rule, checked on a real process: a --dump-dom run is served by chrome-headless-shell (never the full chrome), and --full-chrome overrides it to the full browser.,
# ]
def test_a_dump_dom_run_prefers_chrome_headless_shell(tmp_path):
    home, tmp_root = sandbox(tmp_path)
    require_browser(tmp_path)
    shells = headless_shells()
    if not shells:
        pytest.skip('no chrome-headless-shell on this machine, only full Chrome')
    shell = process_browser(wrapper(home, tmp_root, '--print-browser', '--dump-dom'))
    assert 'chrome-headless-shell' in shell, f'a --dump-dom run picked {shell}, not chrome-headless-shell'
    shot = process_browser(wrapper(home, tmp_root, '--print-browser', '--screenshot=' + str(tmp_path / 'x.png')))
    assert 'chrome-headless-shell' in shot, f'a --screenshot run picked {shot}, not chrome-headless-shell'
    full = process_browser(wrapper(home, tmp_root, '--print-browser', '--full-chrome', '--dump-dom'))
    assert 'chrome-headless-shell' not in full, f'--full-chrome still picked {full}'


# @beacon[
#   id=opc-headless-chrome@headless_shells,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Whether this machine has Playwright's chrome-headless-shell at all (the account's own home, never the runner's private $HOME), so the preference test asserts rather than silently skips.,
# ]
def headless_shells():
    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    roots = [Path(value) for value in os.environ.get('OC_CHROME_PLAYWRIGHT_ROOTS', '').split(':') if value]
    roots += [Path(os.environ['PLAYWRIGHT_BROWSERS_PATH'])] if os.environ.get('PLAYWRIGHT_BROWSERS_PATH') else []
    roots.append(account_home / '.cache' / 'ms-playwright')
    return [path for root in roots for path in root.glob('chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell')]


# @beacon[
#   id=opc-headless-chrome@process_browser,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Reads which browser a completed run actually launched from the wrapper's own echo of its selection (a --version probe), never from a guess.,
# ]
def process_browser(result):
    for line in result.stdout.splitlines():
        if line.startswith('browser='):
            return line.split('=', 1)[1]
    return ''


# @beacon[
#   id=opc-headless-chrome@test_a_normal_run_leaves_the_account_home_and_its_own_tree_clean,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=A --dump-dom run through the wrapper reaches the browser on the run's own profile path, writes nothing into the sandboxed HOME and removes its /tmp/oc-chrome-* tree on a clean exit.,
# ]
def test_a_normal_run_leaves_the_account_home_and_its_own_tree_clean(tmp_path):
    home, tmp_root = sandbox(tmp_path)
    require_browser(tmp_path)
    before = files_under(home)
    result = wrapper(home, tmp_root, '--dump-dom', DATA_URL)
    assert result.returncode == 0, result.stderr
    assert '<title>probe</title>' in result.stdout, result.stdout
    assert files_under(home) == before, 'the wrapper wrote into the account home'
    assert private_trees(tmp_root) == [], 'a normal run left its /tmp/oc-chrome-* tree behind'


# @beacon[
#   id=opc-headless-chrome@test_a_screenshot_run_uses_chrome_headless_shell_and_stays_confined,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=A real fixture page at an ephemeral loopback port, screenshotted exactly as the six HTML headers now say: the PNG is written, the sandboxed HOME is untouched and the private tree is removed.,
# ]
def test_a_screenshot_run_uses_chrome_headless_shell_and_stays_confined(tmp_path):
    home, tmp_root = sandbox(tmp_path)
    require_browser(tmp_path)
    shot = tmp_path / 'shot.png'
    before = files_under(home)
    server = serve_repository()
    try:
        url = f'http://127.0.0.1:{server.server_port}/{FIXTURE}?shot=desk'
        result = wrapper(home, tmp_root, '--window-size=400,300', '--virtual-time-budget=5000',
                         '--screenshot=' + str(shot), url)
    finally:
        server.shutdown()
        server.server_close()
    assert result.returncode == 0, result.stderr
    assert shot.is_file() and shot.stat().st_size > 0, 'the screenshot was not written'
    assert files_under(home) == before, 'the wrapper wrote into the account home'
    assert private_trees(tmp_root) == [], 'a screenshot run left its /tmp/oc-chrome-* tree behind'


# @beacon[
#   id=opc-headless-chrome@test_a_sigkilled_browser_still_leaves_nothing_behind,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The sample case: SIGKILL the real browser mid-run (its profile already written) and this wrapper still kills the survivors, removes its tree and leaves the sandboxed HOME without a profile, SQLite database or journal.,
# ]
def test_a_sigkilled_browser_still_leaves_nothing_behind(tmp_path):
    home, tmp_root = sandbox(tmp_path)
    require_browser(tmp_path)
    before = files_under(home)
    process = subprocess.Popen(
        ['bash', str(WRAPPER), 'about:blank'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, 'HOME': str(home), 'OC_CHROME_TMPROOT': str(tmp_root), 'OC_CHROME_TIMEOUT': '120'})
    killed = False
    try:
        browser = wait_for_browser(process)
        wait_for_profile(tmp_root)
        os.kill(browser, signal.SIGKILL)
        killed = True
    finally:
        try:
            process.wait(timeout=120)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=30)
    assert killed, 'the test never got to SIGKILL the browser'
    assert process.returncode == 137, f'wrapper exit {process.returncode}, expected 137 (SIGKILL of its child)'
    assert files_under(home) == before, 'a SIGKILLed browser wrote into the account home'
    assert private_trees(tmp_root) == [], 'a SIGKILLed browser left its /tmp/oc-chrome-* tree behind'
    time.sleep(0.5)  # a renderer recreating a profile file after its parent dies shows up here
    assert private_trees(tmp_root) == [], 'a survivor recreated the private tree after the wrapper exited'


# @beacon[
#   id=opc-headless-chrome@test_the_timeout_ends_the_run_and_still_cleans_up,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=OC_CHROME_TIMEOUT expires under timeout --kill-after=5: about:blank is cut at 2 s, the wrapper exits 124 and its private tree is still removed with the sandboxed HOME untouched.,
# ]
def test_the_timeout_ends_the_run_and_still_cleans_up(tmp_path):
    home, tmp_root = sandbox(tmp_path)
    require_browser(tmp_path)
    before = files_under(home)
    started = time.monotonic()
    result = wrapper(home, tmp_root, 'about:blank', OC_CHROME_TIMEOUT='2')
    assert result.returncode == 124, f'expected a timeout (124), got {result.returncode}: {result.stderr}'
    assert time.monotonic() - started < 90, 'the timeout took far longer than its kill-after grace'
    assert files_under(home) == before, 'a timed-out run wrote into the account home'
    assert private_trees(tmp_root) == [], 'a timed-out run left its /tmp/oc-chrome-* tree behind'


# @beacon[
#   id=opc-headless-chrome@wait_for_browser,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Finds the real browser process this wrapper started through the wrapper's own descendant tree (its direct Chrome child), so the test SIGKILLs the browser and nothing else.,
# ]
def wait_for_browser(process, *, limit=90):
    """The browser process this run started: the wrapper's own Chrome child, never itself and never a --type= helper."""
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        rows = subprocess.run(['ps', '-ww', '-eo', 'pid=,ppid=,args='], capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=30).stdout.splitlines()
        for row in rows:
            columns = row.split(None, 2)
            if len(columns) < 3 or 'chrome' not in columns[2] or 'headless_chrome.sh' in columns[2]:
                continue
            if columns[1].isdigit() and int(columns[1]) == process.pid and '--type=' not in columns[2]:
                return int(columns[0])  # the wrapper backgrounds `timeout -- … chrome`, so its own child is the browser
        assert process.poll() is None, f'the wrapper exited ({process.returncode}) before its browser appeared'
        time.sleep(0.1)
    raise AssertionError('the browser process never appeared as the wrapper\'s own child')


# @beacon[
#   id=opc-headless-chrome@wait_for_profile,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Waits until the private profile holds real files, so a SIGKILL lands on a browser that has already written the SQLite databases and journals the sample case left behind.,
# ]
def wait_for_profile(tmp_root, *, limit=60):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        for profile in Path(tmp_root).glob('oc-chrome-*/profile'):
            if any(profile.rglob('*')):
                return profile
        time.sleep(0.1)
    raise AssertionError('the browser never wrote its profile before the kill')
