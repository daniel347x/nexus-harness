#!/usr/bin/env python3
"""oc_claude_restart.py — the guarded Claude host restart, queued FROM INSIDE a Claude Code Manager's own turn.

claude_restart.sh refuses (exit 3) while any session is unsettled, and the Manager's own turn IS one. So this script
detaches a background job and returns at once; the Manager then ends its turn. The job retries claude_restart.sh until
it stops refusing, and tells Dan with a TOPMOST Windows pop-up (the same one oc_restart.py uses):
  ✅ restarted (and the requested --resume / --launch-manager done) · ❌ failed after the SIGTERM (exit 1; inspect
  the state) · ⏱️ still refused at the timeout, nothing signalled (which session was holding it).

  oc.sh claude_restart --close-idle                                   # restart only; Dan opens a New Manager
  oc.sh claude_restart --close-idle --resume ‹uuid›                    # and resume this same conversation
  oc.sh claude_restart --close-idle --launch-manager --model claude-opus-5-5 --effort high

Every argument except --timeout and --interval is passed to claude_restart.sh unchanged. Run it as the LAST action of
the turn. Log: /tmp/opencode/oc_claude_restart.log
"""
from __future__ import annotations

import argparse, os, subprocess, sys, time, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_restart import popup  # noqa: E402
from claude_headless.restart import RestartControl, CANCELLED_EXIT  # noqa: E402

HERE = Path(__file__).resolve().parent
LOG = Path("/tmp/opencode/oc_claude_restart.log")
REFUSED = 3


def refusal_reason(out: str) -> str:
    """The first line of a REFUSED message, without the long list of dead historical records."""
    for line in out.splitlines():
        if "REFUSED" in line or "refusing" in line:
            return line.split(" dead historical records")[0][:600]
    return (out.strip().splitlines() or ["(no output)"])[-1][:600]


# @beacon[
#   id=opc@queued_claude_restart_worker,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Retry guarded restarts with one stable observer-recovery operation ID; a pane-owned durable gate cancels before effects. Partial stop receipts persist across retries/timeouts and are never described as still armed or nothing touched.,
# ]
def worker(script: str, args: list[str], timeout: int, interval: int, control=None) -> int:
    """Queue the existing restart; observe cancellation during waits and after in-flight attempts."""
    def cancelled():
        return control is not None and control.phase() == 'cancelled'

    def wait(seconds):
        deadline = time.monotonic() + seconds
        while True:
            if cancelled():
                return True
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(left, 0.2) if control is not None else left)

    t0, attempt = time.time(), 0
    if '--account' in args and '--_operation-id' not in args:
        args = [*args, '--_operation-id', str(uuid.uuid4())]
    if wait(3):
        return CANCELLED_EXIT
    while True:
        if cancelled():
            return CANCELLED_EXIT
        attempt += 1
        gate = ['--_control', str(control.path)] if control is not None else []
        r = subprocess.run(["bash", script, *args, *gate], capture_output=True, text=True)
        out = (r.stdout + r.stderr).strip()
        print(f"=== attempt {attempt} {time.strftime('%H:%M:%S')} exit {r.returncode}\n{out}", flush=True)
        if cancelled():
            return CANCELLED_EXIT
        if r.returncode != REFUSED:
            break
        if time.time() - t0 > timeout:
            popup("Claude host restart: NOT DONE (timed out)",
                  f"The guarded restart still refused after {timeout}s; inspect retained stop receipts if stopping began "
                  f"({attempt} attempts).\n\n{refusal_reason(out)}")
            return REFUSED
        if wait(interval):
            return CANCELLED_EXIT
    tail = "\n".join(out.splitlines()[-6:])
    if r.returncode == 0:
        follow = ("and the Manager was resumed" if "--resume" in args
                  else "and a fresh Manager was launched" if "--launch-manager" in args
                  else "You can open a New Manager in the pane now")
        popup("Claude host restart: DONE", f"The Claude host restarted and is healthy; {follow}.\n\n{tail}")
    else:
        popup("Claude host restart: FAILED",
              f"claude_restart.sh exited {r.returncode} after {attempt} attempt(s). Inspect the state before "
              f"retrying.\n\n{tail}")
    return r.returncode


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--timeout", type=int, default=3600,
                    help="seconds to keep retrying while the restart refuses (default 3600: waiting harms nothing)")
    ap.add_argument("--interval", type=int, default=15, help="seconds between attempts (default 15)")
    ap.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_script", default=str(HERE / "claude_restart.sh"), help=argparse.SUPPRESS)
    ap.add_argument('--_control', type=Path, default=None, help=argparse.SUPPRESS)
    a, passthrough = ap.parse_known_args()
    if a._worker:
        return worker(a._script, passthrough, a.timeout, a.interval,
                      **({'control': RestartControl(a._control)} if a._control else {}))
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "w") as log:
        subprocess.Popen([sys.executable, "-X", "utf8", __file__, "--_worker", "--timeout", str(a.timeout),
                          "--interval", str(a.interval), "--_script", a._script,
                          *(['--_control', str(a._control)] if a._control else []), *passthrough],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True, env=os.environ.copy())
    print(f"🔁 Claude host restart queued (claude_restart.sh {' '.join(passthrough) or '(no options)'}): it retries "
          f"every {a.interval}s until no session holds it (this turn included), within {a.timeout}s, then a topmost "
          f"Windows pop-up reports the outcome. END YOUR TURN NOW. Log: {LOG}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
