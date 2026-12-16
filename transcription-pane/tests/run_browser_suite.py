"""Run only the NAMED actual-markup suites (run_browser_checks.py's fixtures, flags and pass rule), never all of SUITES.

Each suite gets its own disposable Chrome profile under the shared scratch root and the same ephemeral loopback fixture server;
no production pane, host or credentials. Browser and Node are run_browser_checks.py's one explicit pair (--chrome/--node).
Usage: python3 transcription-pane/tests/run_browser_suite.py --receipt-dir ../oc-scratch/opencode-companion/receipts/a3-browser tool-inspector phone-viewer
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

from run_browser_checks import SUITES, CDP_SUITES, CDP_DRIVERS, DEVICE_SUITES, NATIVE_DIALOG_SUITES, FixtureFiles, check_nexus_md
from browser_scratch import chrome_profile, receipt_dir, sweep_profiles
from run_browser_checks import add_browser_options, browser_pair, headless_wrapper_call, write_provenance


# @beacon[
#   id=opc-pane-tests@run_browser_suite.main,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Runs named actual-markup suites with external receipts and isolated profiles; both --dump-dom and CDP suites launch strictly through scripts/headless_chrome.sh (--full-chrome, private /tmp/oc-chrome-* profile, --headless=new) with Linux Node, refusing Windows .exe binaries. Trusted-input suites share the main runner's CDP selection and native-dialog phone fixtures retain their true completion-marker requirement. Sweeps day-old crash leftovers and writes provenance.json.,
# ]
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suites', nargs='+', choices=SUITES)
    parser.add_argument('--receipt-dir', type=Path, required=True)
    add_browser_options(parser)
    args = parser.parse_args()
    native = browser_pair(parser, args)
    repo = Path(__file__).resolve().parents[2]
    receipt = receipt_dir(args.receipt_dir)
    write_provenance(receipt, args, repo, Path(__file__).name)
    sweep_profiles()
    if {'glimpse-view', 'glimpse-lightbox', 'glimpse-lightbox-sheet', 'glimpse-lightbox-desktop', 'glimpse-lightbox-live',
        'glimpse-lightbox-compare'} & set(args.suites):
        check_nexus_md()
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(FixtureFiles, directory=str(repo)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(2)  # WSL -> Windows loopback forwarding startup
    results = []
    try:
        for suite in args.suites:
            with chrome_profile('chrome-pane-check-') as profile:
                if suite in DEVICE_SUITES:
                    process = subprocess.run([args.node,
                        native(repo / 'transcription-pane/tests' / 'run_phone_device_browser.cjs'),
                        f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/{suite}.html',
                        native(receipt), native(profile), native(args.chrome), suite], capture_output=True, timeout=150)
                    (receipt / (suite + '.stderr')).write_bytes(process.stderr)
                    checks_file = receipt / (suite + '.json')
                    checks = json.loads(checks_file.read_text()) if checks_file.is_file() else {}
                    ok = process.returncode == 0 and checks.get('failed') == 0 and (checks.get('passed') or 0) > 0
                    results.append(dict(suite=suite, exit=process.returncode, passed=ok,
                                        checks=checks.get('passed'), failures=checks.get('failed'), profile=str(profile)))
                    print(json.dumps(results[-1]), flush=True)
                    (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
                    continue
                if suite in CDP_SUITES or suite in CDP_DRIVERS:
                    driver = CDP_DRIVERS.get(suite) or 'run_tap_browser.cjs'
                    process = subprocess.run([args.node,
                        native(repo / 'transcription-pane/tests' / driver),
                        f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/{suite}.html',
                        native(receipt), native(profile), native(args.chrome), suite], capture_output=True, timeout=45)
                    (receipt / (suite + '.stderr')).write_bytes(process.stderr)
                    checks_file = receipt / (suite + '.json')
                    _raw = checks_file.read_text().strip() if checks_file.is_file() else ''
                    try: checks = json.loads(_raw) if _raw else {}
                    except json.JSONDecodeError: checks = {}
                    ok = process.returncode == 0 and checks.get('failed') == 0 and (checks.get('passed') or 0) > 0
                    if suite in NATIVE_DIALOG_SUITES:
                        # Match the policy runner: a caught wait can leave a positive prefix with zero false checks.
                        dom_file = receipt / (suite + '.dom')
                        dom = dom_file.read_text(errors='replace') if dom_file.is_file() else ''
                        ok = ok and 'data-test-passed="true"' in dom and 'data-test-passed="false"' not in dom
                    results.append(dict(suite=suite, exit=process.returncode, passed=ok,
                                        checks=checks.get('passed'), failures=checks.get('failed'), profile=str(profile)))
                    print(json.dumps(results[-1]), flush=True)
                    (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
                    continue
                dump_cmd, dump_env = headless_wrapper_call(repo, args.chrome, [
                    '--disable-gpu', '--no-first-run', '--no-default-browser-check',
                    '--virtual-time-budget=16000', '--window-size=1400,1000', '--dump-dom',
                    f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/{suite}.html',
                ])
                run_kwargs = dict(capture_output=True, timeout=45)
                if dump_env is not None:
                    run_kwargs['env'] = dump_env
                process = subprocess.run(dump_cmd, **run_kwargs)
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
                results.append(dict(suite=suite, exit=process.returncode, passed=ok, dataTestPassed='data-test-passed="true"' in dom,
                                    checks=checks.get('passed'), failures=checks.get('failed'), profile=str(profile)))
                print(json.dumps(results[-1]), flush=True)
                (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
    finally:
        server.shutdown()
        server.server_close()
    return 0 if all(r['passed'] for r in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
