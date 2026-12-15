#!/usr/bin/env python3
"""oc_claude_restart.py — synchronous Claude host warm restart, offline compaction, and operation status.

  oc.sh claude_restart                                          # synchronous warm restart (answers from ready line)
  oc.sh claude_restart --compact-store [--warm] [--host-already-stopped]
  oc.sh claude_restart --status <ID> | --operations [--all] [--json]
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from claude_headless import restart  # noqa: E402


# @beacon[
#   id=opc@oc_claude_restart_main,
#   slice_labels=opc-basic,opc-claude-restart,opc-runtime-code,opc-runtime-compat,
#   kind=ast,
#   comment=Synchronous CLI entry for oc.sh claude_restart delegating directly to claude_headless.restart.main (warm restart, --compact-store [--warm] [--host-already-stopped], --status ID, --operations) with zero detached subprocesses, popups, or settlement loops.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    """Run the synchronous restart CLI and return its exit code from the operation's terminal phase."""
    return restart.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
