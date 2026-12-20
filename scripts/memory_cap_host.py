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
#   comment=At a wrapped host/daemon exec boundary, re-read the current cgroup and move this PID to /init.scope through sudo -n tee only when inside engine-room-tools.slice or a descendant. Every other cgroup, including a Neon scope, is unchanged. A cgroup-read or migration error prints escape_failed and exits before host exec.,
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
#   comment=Wrap argv through memory_cap_host.py only when this caller is in engine-room-tools.slice or a descendant, so the child rechecks and escapes before exec. Otherwise return argv unchanged: setsid and environment cleaning do not move a host out of a Neon scope. Unreadable cgroup raises OSError.,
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
