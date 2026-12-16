"""Neon's no-argument context MCP entry point on the shared Room and I-3 adapter."""
from __future__ import annotations

from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from claude_context_mcp import handle_message, main as context_main  # noqa: E402


# @beacon[
#   id=opc-neon-host@handle,
#   slice_labels=opc-neon-host,opc-host-callers,
#   kind=ast,
#   comment=Answer Neon's no-argument context_status through the shared Room.session reader and core I-3 verifier, with structured errors and honest null context fields; no host socket, source cache or alternate projection remains.,
# ]
def handle(message, bound_env, *, room=None):
    """Use the same identity verification, read snapshot and MCP result as the Claude entry point."""
    return handle_message(message, bound_env, room=room, server_name="antigravity-context")


# @beacon[
#   id=opc@agy_context_mcp_main,
#   slice_labels=opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=Run the shared stdio adapter with Neon's sole AGY_CONTEXT identity, generation and private binding; every tool call verifies that binding against the recorded session before reading Room, without importing a host client or waiting on a socket.,
# ]
def main():
    """Run the no-argument Room-backed Neon MCP server."""
    return context_main(engine="antigravity", server_name="antigravity-context")


if __name__ == "__main__":
    sys.exit(main())
