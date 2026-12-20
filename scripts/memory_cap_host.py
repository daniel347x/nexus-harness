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
#   comment=For non-Claude-host callers such as opencode_server.py, re-read the current cgroup and move this PID to /init.scope through sudo -n tee only inside engine-room-tools.slice or a descendant; every other cgroup is unchanged. A read or migration error exits before exec. The Claude host uses its systemd instance, not this escape.,
# ]
def escape_host(parent: str = TOOLS_PARENT) -> None:
    try:
        origin = cgroup()
        if origin == parent or origin.startswith(parent + "/"):
            # PID 1 owns init.scope; AttachProcessesToUnit cannot target this non-delegated unit.
            # Non-Claude-host callers retain this tools-slice escape; Claude uses its template instance.
            move_to(INIT, os.getpid())
    except (OSError, subprocess.SubprocessError) as error:
        os.write(2, f"escape_failed: {error}\n".encode("utf-8", errors="replace"))
        raise SystemExit(1) from error


# @beacon[
#   id=oc-memory-cap@host_argv,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=For non-Claude-host callers, wrap argv through memory_cap_host.py only inside engine-room-tools.slice or a descendant so the child rechecks and escapes to /init.scope; otherwise return argv unchanged. Unreadable cgroup raises OSError. This is not the Claude host container or start path.,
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
