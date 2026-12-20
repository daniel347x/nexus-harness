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
#   comment=Delegate Neon's no-argument context_status to shared handle_message/tool_result/bound_call: one I-3-verified Room snapshot returns recorded size and availability, not G7's effective window or target lines; no host socket or alternate context projection.,
# ]
def handle(message, bound_env, *, room=None):
    """Share Claude's recorded-only Room result and identity check, without a host context RPC."""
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
