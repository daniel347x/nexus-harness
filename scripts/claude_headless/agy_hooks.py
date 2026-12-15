"""Launch-snapshotted Neon hook entrypoint (Unit 3 U3-P18; packet-u3u9-seam).

The random generation binding comes strictly from inherited environment variables, never argv or
hook JSON. Retained delivery runs through ``agy_delivery.DeliveryQueue`` with zero banner reads,
zero ``_hook_emitted`` state callbacks, and zero retry loops.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import sys
from typing import Any
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get("AGY_SCRIPTS", str(Path(__file__).resolve().parents[1])))
from claude_headless.agy_delivery import DeliveryQueue  # noqa: E402
from claude_headless.client import Client  # noqa: E402


def binding_from_env(environ: Mapping[str, str] | None = None) -> tuple[dict[str, Any], str]:
    """Read and validate the generation's inherited Neon environment binding."""
    env = os.environ if environ is None else environ
    execution = env.get("AGY_CONTEXT_EXECUTION_ID")
    token = env.get("AGY_CONTEXT_BINDING")
    socket = env.get("AGY_CONTEXT_HOST_SOCKET")
    try:
        generation = int(env.get("AGY_CONTEXT_GENERATION", ""))
        valid = (
            isinstance(execution, str)
            and execution.startswith("agy-")
            and str(uuid.UUID(execution[4:])) == execution[4:]
            and generation > 0
        )
    except ValueError:
        valid = False
    if (
        not valid
        or not isinstance(token, str)
        or len(token) < 32
        or not isinstance(socket, str)
        or not Path(socket).is_absolute()
    ):
        raise ValueError("native generation environment binding is unavailable or invalid")
    return {"execution_id": execution, "generation": generation, "binding": token}, socket


def handle_hook(
    event_name: str,
    payload: Mapping[str, Any],
    *,
    queue: DeliveryQueue,
) -> dict[str, Any]:
    """Dispatch one Neon hook event synchronously through ``queue`` and return native stdout JSON."""
    if event_name == "PostToolUse":
        queue.post_tool_use_sync(payload)
        return {}
    if event_name == "PreInvocation":
        outcome = queue.pre_invocation_sync(payload)
        response = outcome.get("response")
        return response if isinstance(response, dict) else {}
    return {}


# @beacon[
#   id=opc@agy_hook_main,
#   slice_labels=opc-claude-seats,opc-neon-host,opc-host-callers,
#   kind=ast,
#   comment=Single-shot Neon hook entrypoint: validates inherited generation binding and stdin JSON, forwards one hook call without _hook_emitted callbacks or connect-wait retries, and flushes validated JSON object response to stdout.,
# ]
def main() -> int:
    bound, socket = binding_from_env()
    raw = sys.stdin.buffer.read().decode("utf-8")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("native hook input must be a JSON object")
    client = Client(socket)
    try:
        result = client.call("antigravity", operation="_hook", **bound, raw=raw)
        response = result["response_text"] if isinstance(result, dict) and "response_text" in result else json.dumps(result)
        if not isinstance(json.loads(response), dict):
            raise ValueError("native hook response is not an object")
        sys.stdout.buffer.write(response.encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()
    except Exception as error:
        print("Antigravity hook did not complete: " + type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, UnicodeError):
        print("Antigravity hook binding or input is invalid", file=sys.stderr)
        sys.exit(1)
