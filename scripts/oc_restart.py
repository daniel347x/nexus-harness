#!/usr/bin/env python3
"""oc_restart.py — restart OpenCode FROM INSIDE an OpenCode session (a Manager running in OpenCode).

The restart script (restart_oc_server.sh) refuses while any session is running, and the Manager's own turn IS a running
session. So this script detaches a background job and returns at once; the Manager then ends its turn. The job polls
until no session is running (with --warm: until no OpenCode Manager turn is running), runs restart_oc_server.sh once,
and tells Dan with a TOPMOST Windows pop-up:
  ✅ restarted (or restarted WITHOUT Workflowy MCP, when its daemon was unreachable) · ❌ restart failed (last lines of
  its output) · ⏱️ timed out, nothing restarted (which sessions were busy) · not run: another restart held the lock.

  oc.sh restart [--timeout 3600]    # seconds to wait for every session to go idle (default an hour: waiting is harmless)
  oc.sh restart --warm             # detached SIGTERM-only replacement once every OpenCode Manager turn (this one
                                  # included) has ended, within --timeout; workers keep running until it starts,
                                  # then interrupted turns resume.

Both hand every running shell (an idle session's background test run or `oc_seat wait`, or a busy turn's command on
--warm) to the new server where OpenCode offers its PTY handoff (2.3+), and the pop-up names the path that ran;
without the handoff those shells end and the restart script's strand sweep wakes their idle owners.

Run it as the LAST action of the turn. A detached job survives the restart (verified 161-a). Log: /tmp/opencode/oc_restart.log
"""
from __future__ import annotations

import argparse, os, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_client import oc_status  # noqa: E402

HERE = Path(__file__).resolve().parent
LOG = Path("/tmp/opencode/oc_restart.log")


def popup(title: str, text: str) -> None:
    """A topmost Windows message box, shown through powershell.exe from WSL; never blocks the caller."""
    t = text.replace("'", "''")[:1500]
    # WScript.Shell Popup with 0x1000 (system modal) shows above every window; a TopMost owner form did not (161-a).
    ps = f"[void](New-Object -ComObject WScript.Shell).Popup('{t}', 0, '{title}', 0x1000 + 0x40)"
    subprocess.Popen(["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# @beacon[
#   id=oc-restart@worker,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Detached OpenCode restart caller runs the bound snapshot's restart_oc_server.sh once after waiting for fleet idle (or OpenCode Manager turns on warm) and projects the caller-owned --receipt-file outcome, never a stdout last-line guess, including verified active plugin commit.,
# ]
def worker(timeout: int, warm: bool = False) -> None:
    from oc_receipt import read_receipt_file
    t0 = time.time()
    time.sleep(3)
    if warm:
        from opencode_server import check_running_managers
        while True:
            try:
                check_running_managers()  # raises while a Manager turn runs or the service cannot be read
                break
            except (RuntimeError, OSError, ValueError) as error:
                held = str(error)
            if time.time() - t0 > timeout:
                print(f"timed out after {timeout}s; {held}", flush=True)
                popup("OpenCode restart: TIMED OUT",
                      f"Not restarted: an OpenCode Manager turn was still running (or the service could not be read) "
                      f"after {timeout}s.\n\n{held}")
                return
            time.sleep(2)
    while not warm:
        ok, active = oc_status()
        if ok and not active:
            break
        if time.time() - t0 > timeout:
            busy = ", ".join(sorted(active)) if ok else "(could not read the server)"
            print(f"timed out after {timeout}s; still running: {busy}", flush=True)
            popup("OpenCode restart: TIMED OUT",
                  f"Not restarted: sessions were still running after {timeout}s.\n\n{busy}")
            return
        time.sleep(2)
    if not warm:
        time.sleep(2)
    with tempfile.TemporaryDirectory() as temporary:
        receipt_path = Path(temporary) / "receipt.json"
        r = subprocess.run(["bash", str(HERE / "restart_oc_server.sh"), *(['--warm'] if warm else []),
                            "--json", "--receipt-file", str(receipt_path)],
                           capture_output=True, text=True)
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        print(out, flush=True)
        try:
            receipt = read_receipt_file(receipt_path)
        except ValueError:
            receipt = None
    # Whether running shells were handed over: the path line sits above the READY tail, so it is shown first.
    path = [line for line in out.splitlines() if line.startswith(("Restart path:", "Warm path:"))]
    tail = "\n".join(path[-1:] + out.splitlines()[-8:])
    outcome = receipt.get("outcome") if isinstance(receipt, dict) else None
    if outcome == "not_run":
        popup("OpenCode restart: NOT RUN, another restart holds the lock",
              f"Another OpenCode restart was already running, so this one did not run.\n\n{tail}")
    elif r.returncode == 0 and outcome == "degraded":
        popup("OpenCode restart: DONE, NO WORKFLOWY",
              f"OpenCode restarted and its agents can be reached, but Workflowy MCP is not connected (its daemon was "
              f"unreachable). Start the daemon, then restart again.\n\n{tail}")
    elif r.returncode == 0 and outcome == "ok":
        popup("OpenCode restart: DONE", f"OpenCode restarted and is ready.\n\n{tail}")
    else:
        popup("OpenCode restart: FAILED", f"The restart script failed (exit {r.returncode}).\n\n{tail}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--timeout", type=int, default=3600,
                     help="seconds to wait for every session to go idle, or with --warm for every OpenCode Manager "
                          "turn to end (default 3600: waiting harms nothing)")
    ap.add_argument("--warm", action="store_true",
                    help="SIGTERM-only restart without waiting for workers; it waits for every OpenCode Manager turn "
                         "(this one included) to end")
    ap.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a._worker:
        worker(a.timeout, a.warm)
        return 0
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "w") as log:
        subprocess.Popen([sys.executable, "-X", "utf8", __file__, "--_worker", "--timeout", str(a.timeout),
                          *(['--warm'] if a.warm else [])],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True, env=os.environ.copy())
    if a.warm:
        print(f"🔁 warm restart queued: it runs once no OpenCode Manager turn is running (this one included), within "
              f"{a.timeout}s; workers need not be idle. END YOUR TURN NOW. Log: {LOG}")
    else:
        print(f"🔁 restart queued: it runs as soon as no OpenCode session is running (this turn included), within "
              f"{a.timeout}s, then a topmost Windows pop-up reports the outcome. END YOUR TURN NOW. Log: {LOG}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
