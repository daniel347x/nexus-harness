#!/usr/bin/env python3
"""Keep the proxy and Manager App outside the agent tool that started them."""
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
#   comment=For the proxy and Manager App, re-read the current cgroup and move this PID to /init.scope through sudo -n tee only inside engine-room-tools.slice or a descendant; every other cgroup is unchanged. A read or migration error exits before exec.,
# ]
def escape_host(parent: str = TOOLS_PARENT) -> None:
    try:
        origin = cgroup()
        if origin == parent or origin.startswith(parent + "/"):
            # PID 1 owns init.scope; AttachProcessesToUnit cannot target this non-delegated unit.
            # The proxy and Manager App retain this tools-slice escape.
            move_to(INIT, os.getpid())
    except (OSError, subprocess.SubprocessError) as error:
        os.write(2, f"escape_failed: {error}\n".encode("utf-8", errors="replace"))
        raise SystemExit(1) from error


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: memory_cap_host.py COMMAND [ARG ...]")
    escape_host()
    os.execvpe(sys.argv[1], sys.argv[1:], os.environ)
