#!/usr/bin/env python3
"""Opt-in attended U1 checkpoint delegate. No ordinary test invokes inference.

The controller's bounded coordinator records actual NEW-record, Workflowy,
ownership and exit evidence when auth/attendance permit it. Unobserved native
modal/direct-control cases remain BLOCKED, never inferred from offline mocks.
Production input remains disabled; this file has no separate transport.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_controller import main

if __name__ == "__main__":
    sys.exit(main(["preflight", *sys.argv[1:]]))
