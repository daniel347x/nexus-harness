#!/usr/bin/env python3
"""Opt-in attended U1 checkpoint delegate. No ordinary test invokes inference.

This launch delegate intentionally does NOT declare N1/N2 PASS. The owner must
record actual identity/Workflowy/acceptance/modal/control evidence. Production
input remains disabled. Use the controller's one guarded transport, never tmux
keystrokes from a second preflight implementation.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_controller import main

if __name__ == "__main__":
    sys.exit(main(["launch", *sys.argv[1:]]))
