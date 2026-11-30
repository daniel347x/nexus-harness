#!/usr/bin/env python3
"""oc.sh engine: the Engine Room's engine (spec [ap:D0GOY0] §5), its one loop, the keeper.

    oc.sh engine status [--json]     the keeper's last pass (when, its steps, its errors) and the system unit's state
    oc.sh engine pass                one pass by hand (what the service runs every five seconds)
    oc.sh engine run [--passes N]    the loop itself: the system unit oc-engine.service runs this
    oc.sh engine install [--print]   write oc-engine.service into /etc/systemd/system (sudo -n), reload, enable it at
                                     boot; never started here (`sudo systemctl start oc-engine` starts it). --print shows
                                     the unit and the commands, changing nothing.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
UNIT = "oc-engine"
UNIT_FILE = HERE / "systemd" / f"{UNIT}.service"
UNIT_DIR = Path("/etc/systemd/system")


def _at(ts) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if ts else "never"


def unit_text(*, user: str | None = None, home: str | None = None) -> str:
    """The unit as it is installed: the repository's file with this user, home and launcher filled in."""
    entry = pwd.getpwuid(os.getuid())
    user, home = user or entry.pw_name, home or entry.pw_dir
    return (UNIT_FILE.read_text(encoding="utf-8").replace("@OC_SH@", str(HERE / "oc.sh"))
            .replace("@USER@", user).replace("@HOME@", home).replace("@REPO@", str(HERE.parent)))


def install_commands(unit_dir: Path = UNIT_DIR) -> list[list[str]]:
    """What `install` runs, in order (each through sudo -n): write the unit, reload, enable it at boot (not start)."""
    target = unit_dir / f"{UNIT}.service"
    return [["sudo", "-n", "tee", str(target)], ["sudo", "-n", "chmod", "0644", str(target)],
            ["sudo", "-n", "systemctl", "daemon-reload"], ["sudo", "-n", "systemctl", "enable", f"{UNIT}.service"]]


def unit_state() -> dict:
    """systemctl's reading of the unit (installed, enabled, active), or what could not be read."""
    def ask(verb):
        try:
            done = subprocess.run(["systemctl", verb, f"{UNIT}.service"], capture_output=True, text=True, timeout=20)
            return (done.stdout or done.stderr).strip().splitlines()[0] if (done.stdout or done.stderr) else "?"
        except (OSError, subprocess.SubprocessError) as error:
            return f"unreadable ({type(error).__name__})"
    return {"installed": (UNIT_DIR / f"{UNIT}.service").exists(), "enabled": ask("is-enabled"),
            "active": ask("is-active")}


# @beacon[
#   id=oc-engine@main,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh engine status · pass · run · install (spec D0GOY0 §5): status reads the keeper's heartbeat (last pass, steps, errors; stale past five minutes) and the unit's state; pass runs one keeper pass by hand; run is the loop oc-engine.service keeps alive; install writes the system unit (sudo -n, this user's User/HOME and launcher), reloads and enables it at boot without starting it (--print changes nothing).,
# ]
def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="oc.sh engine", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    status = verbs.add_parser("status", help="the keeper's last pass and the unit's state")
    status.add_argument("--json", action="store_true")
    verbs.add_parser("pass", help="one keeper pass by hand")
    run = verbs.add_parser("run", help="the keeper's loop (the service)")
    run.add_argument("--passes", type=int, help="stop after this many passes")
    install = verbs.add_parser("install", help="install oc-engine.service as a system unit, enabled, not started")
    install.add_argument("--print", action="store_true", help="show the unit and the commands; change nothing")
    args = parser.parse_args(argv)

    if args.verb == "install":
        text, commands = unit_text(), install_commands()
        if args.print:
            print(text)
            for command in commands:
                print("$ " + " ".join(command))
            return 0
        if os.getuid() == 0:
            print("oc.sh engine install: run it as the user the keeper runs as (it uses sudo -n itself)",
                  file=sys.stderr)
            return 2
        for command in commands:
            done = subprocess.run(command, input=text if command[2] == "tee" else None, capture_output=True,
                                  text=True, timeout=120)
            if done.returncode:
                print(f"oc.sh engine install: {' '.join(command)}: {(done.stderr or done.stdout).strip()[:300]}",
                      file=sys.stderr)
                return 2
        print(f"{UNIT}.service installed and enabled at boot (not started): sudo systemctl start {UNIT}")
        return 0

    from engine.keeper import Keeper, line
    from engine.seats.health import STALE_AFTER
    from engine.store import Store
    store = Store.open()
    if args.verb == "run":
        Keeper(store).run(passes=args.passes, out=lambda text: print(text, flush=True))
        return 0
    if args.verb == "pass":
        report = Keeper(store).run_pass()
        print(line(report))
        return 2 if report["errors"] else 0
    beat = Keeper(store, boot_at=None).heartbeat()
    unit = unit_state()
    fresh = beat is not None and time.time() - max(beat["started_at"] or 0, beat["ended_at"] or 0) <= STALE_AFTER
    if args.json:
        print(json.dumps({"heartbeat": beat, "fresh": fresh, "unit": unit}, ensure_ascii=False, indent=1))
        return 0 if fresh else 2
    if beat is None:
        print("Keeper: has never run on this store (nothing wakes the standing roles' duties)")
    else:
        print(f"Keeper: pass {beat['pass']} · started {_at(beat['started_at'])} · ended {_at(beat['ended_at'])}"
              + ("" if fresh else f" · ⚠️ silent over {STALE_AFTER // 60:.0f} minutes: every role reads unknown"))
        for name, said in (beat.get("steps") or {}).items():
            print(f"  {name}: " + "; ".join(said))
        for name, errors in (beat.get("errors") or {}).items():
            print(f"  ⚠️ {name}: " + "; ".join(errors))
    print(f"Unit: {UNIT}.service · installed {'yes' if unit['installed'] else 'no'} · enabled {unit['enabled']} · "
          f"active {unit['active']}")
    return 0 if fresh else 2


if __name__ == "__main__":
    sys.exit(main())
