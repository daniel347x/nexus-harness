"""Launch-snapshotted native hook entrypoint; all decisions belong to the existing host.

The random generation binding is inherited environment, never an argv or hook
JSON value. Stdout is exactly the retained native hook response. Emission is a
separate fact sent only after stdout was flushed; it is never native acceptance.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('AGY_SCRIPTS', str(Path(__file__).resolve().parents[1])))
from claude_headless.client import Client  # noqa: E402


def binding_from_env(environ=None):
    env = os.environ if environ is None else environ
    execution = env.get('AGY_CONTEXT_EXECUTION_ID')
    token, socket = env.get('AGY_CONTEXT_BINDING'), env.get('AGY_CONTEXT_HOST_SOCKET')
    try:
        generation = int(env.get('AGY_CONTEXT_GENERATION', ''))
        valid = (isinstance(execution, str) and execution.startswith('agy-') and
                 str(uuid.UUID(execution[4:])) == execution[4:] and generation > 0)
    except ValueError:
        valid = False
    if (not valid or not isinstance(token, str) or len(token) < 32 or
            not isinstance(socket, str) or not Path(socket).is_absolute()):
        raise ValueError('native generation environment binding is unavailable or invalid')
    return {'execution_id': execution, 'generation': generation, 'binding': token}, socket


# @beacon[
#   id=opc@agy_hook_main,
#   slice_labels=opc-claude-seats,opc-neon-host,opc-host-callers,
#   kind=ast,
#   comment=One native callback sends _hook, flushes its retained response and normally sends _hook_emitted unless another response owner won; emission is not native acceptance, there is no idle poll, and no possibly written request is replayed.,
# ]
def main():
    bound, socket = binding_from_env()
    raw = sys.stdin.buffer.read().decode('utf-8')
    instance = str(uuid.uuid4())
    client = Client(socket)
    try:
        result = client.call('antigravity', operation='_hook', connect_wait=True,
                             **bound, raw=raw, instance_id=instance)
        response = result['response_text']
        # Validate before writing any response byte. No unretained fallback
        # pointer and no retry of a possible callback response is introduced.
        if not isinstance(json.loads(response), dict):
            raise ValueError('native hook response is not an object')
        sys.stdout.buffer.write(response.encode('utf-8') + b'\n')
        sys.stdout.buffer.flush()
        if not result.get('duplicate_response_owner'):
            client.call('antigravity', operation='_hook_emitted', connect_wait=True, **bound,
                        callback_id=result['callback_id'], instance_id=instance,
                        response_sha256=hashlib.sha256(response.encode()).hexdigest())
    except Exception as error:
        # Independent host/native observations expose missing hook coverage.
        # Never claim a dead hook informed the model or that hook stdout is ACK.
        print('Antigravity hook did not complete: ' + type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, UnicodeError):
        print('Antigravity hook binding or input is invalid', file=sys.stderr)
        sys.exit(1)
