#!/usr/bin/env python3
"""The environment the OpenCode service and the payload proxy are started with: the caller's, minus the caller's own
session identity.

`opencode service start | restart | set` spawns the new server with the caller's environment, under the service's
registered env (`opencode service get` → env, which wins: OpenCode's client spawns `{...process.env, ...registered}`,
client/src/service-contender.ts), and `proxy/oc_payload_proxy.sh` starts the proxy with its own. Every OpenCode shell,
terminal and MCP child then inherits the server's. So a restart run from an agent's shell would hand that session's
identity to the new server and to every shell after it. SESSION_IDENTITY_ENV is exactly that identity; everything
else is kept: credentials (ANTHROPIC_*, OPENAI_*, WORKFLOWY_*), PATH, HOME, XDG_*, proxy settings, Claude Code's
settings env (CLAUDE_CODE_MAX_OUTPUT_TOKENS, MCP_TIMEOUT …: configuration, not identity) and OpenCode's own
OPENCODE_PTY_HANDOFF (its client sets it on every start).

    python3 scripts/service_env.py CMD [ARG ...]   # exec CMD with that environment (start_after_reboot.sh)
"""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping

SESSION_IDENTITY_ENV = (
    # A Claude Code session's own context: the names the Claude host strips from every child it starts
    # (claude_headless/launch.py _CLAUDE_PARENT_ENV_NAMES; the host's mirror list, _OPENCODE_PARENT_ENV_NAMES,
    # strips an OpenCode caller's) ...
    'CLAUDECODE', 'CLAUDE_CODE_CHILD_SESSION', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_EXECPATH',
    'CLAUDE_CODE_CHILD_NOTES_DIR', 'CLAUDE_CODE_LAUNCHED_BY_SESSION_IDS',
    'CLAUDE_CODE_MESSAGING_SOCKET', 'CLAUDE_CODE_MESSAGING_TOKEN', 'CLAUDE_CODE_RESUME_SOURCE_ALIVE',
    'CLAUDE_CODE_SESSION_ATTENDED', 'CLAUDE_CODE_SESSION_ID',
    'CLAUDE_CODE_STARTER_MAY_HOLD_CONNECTOR_FILE', 'CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS',
    'CLAUDE_CODE_STARTER_SAVES_NOTHING', 'CLAUDE_EFFORT', 'CLAUDE_PID',
    # ... the host's binding of that session to its execution (launch.py _REMOVED_ENV_NAMES) ...
    'CC_CONTEXT_EXECUTION_ID', 'CC_CONTEXT_BINDING', 'CC_CONTEXT_HOST_SOCKET',
    # ... and the agent marker Claude Code gives its shells (claude-code_<version>_agent): OpenCode's shell tool sets
    # its own only where none was inherited (AI_AGENT ||= "opencode", core/src/tool/plugin/shell.ts).
    'AI_AGENT',
    # An OpenCode session's id: its shell tool exports it to each agent shell, but nothing replaces an inherited one
    # in the server itself, its terminals (core/src/pty.ts) or its MCP children.
    'OPENCODE_SESSION_ID',
)
"""The caller's session identity, never passed to the OpenCode service or the payload proxy."""


# @beacon[
#   id=service-env@clean_env,
#   slice_labels=opc-runtime-compat,
#   kind=ast,
#   comment=The one environment rule a service start has today: a copy of the caller's environment minus the names in SESSION_IDENTITY_ENV (a Claude session's own context, the host's CC_CONTEXT binding, AI_AGENT, OPENCODE_SESSION_ID). Every other name is kept. The OpenCode service, the payload proxy, the Manager App and the Desk's detached children start through it, in code or as the command-line wrapper; the Claude host does not.,
# ]
def clean_env(environ: Mapping[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    """→ (a copy of `environ` (default os.environ) without SESSION_IDENTITY_ENV, the names it dropped, in order)."""
    environ = os.environ if environ is None else environ
    dropped = [name for name in SESSION_IDENTITY_ENV if name in environ]
    return {k: v for k, v in environ.items() if k not in SESSION_IDENTITY_ENV}, dropped


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit('usage: service_env.py CMD [ARG ...]')
    os.execvpe(sys.argv[1], sys.argv[1:], clean_env()[0])
