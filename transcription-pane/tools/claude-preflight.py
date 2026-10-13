#!/usr/bin/env python3
"""Opt-in attended N1/N2 or --phase N3 delegate. No ordinary test invokes inference.

The controller's bounded coordinator records actual NEW-record, Workflowy,
ownership and exit evidence when auth/attendance permit it. Unobserved native
modal/direct-control cases remain BLOCKED, never inferred from offline mocks.
N3 requires separate --persistence-consent and --control-model/--control-effort,
then actual per-operation terminal/browser assertions. Only exact committed-source,
build, process/generation, native record and integrated effective-control proof
confers scoped capability. An isolated attempt is never restored after restart.
This file has no separate transport, reader, server or qualification boolean.
Completed N3 seals durable build-level evidence before owned exit/cleanup.
--qualify-build runs the bounded N1-N2 checkpoint and N3 in one attended command.
Ordinary launch --production adopts that proof after its own zero-inference
self-check; same-major updates are trusted. --continue-production optionally
retains and publishes this live process after the additional attended assertion.
No per-launch N4 restart or old target/arm inheritance is required or permitted.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_controller import main

if __name__ == "__main__":
    sys.exit(main(["preflight", *sys.argv[1:]]))
