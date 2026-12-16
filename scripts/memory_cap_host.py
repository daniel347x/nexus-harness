#!/usr/bin/env python3
"""Keep just the new engine process outside the agent tool that started it."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from memory_cap_exec import Profile, TOOLS, cgroup, move_to


TOOLS_PARENT = Profile(Path("/"), TOOLS).parent
INIT = "/init.scope"


# @beacon[
#   id=oc-memory-cap@escape_host,
#   slice_labels=opc-basic,opc-claude-restart,opc-runtime-code,
#   kind=ast,
#   comment=At the exec boundary of host/daemon launchers, moves the current PID out of /engine-room-tools.slice back into /init.scope via sudo -n tee /sys/fs/cgroup/init.scope/cgroup.procs; fails closed on any cgroup or migration error by writing escape_failed to stderr and exiting non-zero without executing the host inside the tools slice.,
# ]
def escape_host(parent: str = TOOLS_PARENT) -> None:
    try:
        origin = cgroup()
        if origin == parent or origin.startswith(parent + "/"):
            # PID 1 owns init.scope; AttachProcessesToUnit cannot target this non-delegated unit.
            # This narrowly scoped re-entry retains the existing host placement rather than adding new units.
            move_to(INIT, os.getpid())
    except (OSError, subprocess.SubprocessError) as error:
        os.write(2, f"escape_failed: {error}\n".encode("utf-8", errors="replace"))
        raise SystemExit(1) from error


# @beacon[
#   id=oc-memory-cap@host_argv,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Checks whether the current process sits inside /engine-room-tools.slice (propagating OSError loudly on unreadable cgroup) and wraps argv through memory_cap_host.py so the child escapes to /init.scope before exec.,
# ]
def host_argv(args: list[str]) -> list[str]:
    origin = cgroup()
    if origin != TOOLS_PARENT and not origin.startswith(TOOLS_PARENT + "/"):
        return args
    return [sys.executable, str(Path(__file__).resolve()), *args]


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: memory_cap_host.py COMMAND [ARG ...]")
    escape_host()
    os.execvpe(sys.argv[1], sys.argv[1:], os.environ)
