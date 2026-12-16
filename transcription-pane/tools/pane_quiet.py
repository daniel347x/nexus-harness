#!/usr/bin/env python3
"""Read the App's own in-flight mutations once before a restart, or its source once after.

This cannot see browser-only work such as editing or a non-Claude browser Refine call.
Claude Refine uses POST /api/note-writer and is visible as an in-flight request.
No Manager state, browser lease, grace period or quiet-time heuristic is consulted.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request

PANE = "http://127.0.0.1:9911"


class QuietReadError(RuntimeError):
    """The live unit or HTTP source could not be read."""


def _read():
    try:
        with urllib.request.urlopen(PANE + "/api/pane-quiet") as response:
            payload = json.loads(response.read())
    except (OSError, ValueError) as error:
        raise QuietReadError(f"pane_quiet_read_failed: {error}") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("busy"), list):
        raise QuietReadError("pane_quiet_read_failed: missing busy paths")
    if not all(isinstance(path, str) for path in payload["busy"]):
        raise QuietReadError("pane_quiet_read_failed: invalid busy paths")
    return payload


# @beacon[
#   id=opc-pane@pane_quiet.wait,
#   slice_labels=opc-app-surface,
#   kind=ast,
#   comment=Checks systemd once and reads the App's own in-flight mutation paths once; stopped is quiet and failed reads are named errors.,
# ]
def wait():
    state = subprocess.run(["systemctl", "is-active", "oc-manager-app.service"],
                           capture_output=True, text=True)
    active = state.stdout.strip()
    if active in ("inactive", "failed"):
        return 0
    if state.returncode != 0 or active != "active":
        raise QuietReadError(f"pane_unit_state_not_known: {active or state.stderr.strip()}")
    busy = _read()["busy"]
    if busy:
        print("pane restart: in-flight requests: " + ", ".join(busy), file=sys.stderr)
        return 1
    return 0


def ready(expect_companion=None, expect_nexus=None):
    """One source read after systemd's synchronous start or restart, with no retry."""
    payload = _read()
    for name, expected in (("companion_source", expect_companion), ("nexus_source", expect_nexus)):
        if expected is None:
            continue
        source = payload.get(name)
        observed = source.get("commit") if isinstance(source, dict) else None
        if observed != expected:
            raise QuietReadError(
                f"pane_source_mismatch: {name} expected {expected}, observed {observed or 'not recorded'}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ready", action="store_true")
    parser.add_argument("--expect-companion")
    parser.add_argument("--expect-nexus")
    args = parser.parse_args(argv)
    try:
        return ready(args.expect_companion, args.expect_nexus) if args.ready else wait()
    except (QuietReadError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
