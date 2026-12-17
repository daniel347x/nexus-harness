#!/usr/bin/env python3
"""oc_unbog.py — operator host-native interrupt tool (`oc.sh unbog`).

Run in WSL:

    bash scripts/oc.sh unbog interrupt cc-AAAA cc-BBBB  # host-native interrupt of exact session ids

`interrupt` resolves each named session's current generation from `Room.session(execution_id, live=False)` and
dispatches the Claude host's native `interrupt` control over the fixed host socket (`Client()`). It never scans
process trees, never invokes raw signals, and never retries a host refusal blindly.
(`show`, `stop-covered`, and `watch` rebuilds stay with Unit 3 3l.)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_headless.client import Client, HostError  # noqa: E402

AUTHORITY = (
    "Dan explicit operator interrupt (oc.sh unbog): ending a stuck turn so the guarded host restart can run"
)
INTERRUPT_REASON = "operator unbog: stuck turn ended; guarded host restart pending"
_DEFERRED_VERBS = frozenset({"show", "stop-covered", "watch"})


def interrupt(client, ids: list[str], *, room=None) -> int:
    """Send host-native `interrupt` for exact session ids using their Room-recorded current generation."""
    owned_room = None
    if room is None:
        from engine.room import Room
        owned_room = Room.open()
        active_room = owned_room
    else:
        active_room = room

    failures = 0
    try:
        for execution_id in ids:
            ans = active_room.session(execution_id, live=False)
            if not isinstance(ans, dict) or not ans.get("ok"):
                code = ans.get("code") if isinstance(ans, dict) else "invalid_reply"
                err = ans.get("error") if isinstance(ans, dict) else repr(ans)
                if code == "not_found":
                    print(f"✗ {execution_id}: not found in Room; skipped")
                else:
                    print(f"✗ {execution_id}: Room read failed ({code}: {err}); skipped")
                failures += 1
                continue
            row = ans.get("data")
            generation = row.get("generation") if isinstance(row, dict) else None
            if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
                print(f"✗ {execution_id}: invalid generation {generation!r} in Room; skipped")
                failures += 1
                continue
            print(f"→ interrupting {execution_id} (generation {generation}) …", flush=True)
            try:
                reply = client.call(
                    "interrupt",
                    execution_id=execution_id,
                    generation=generation,
                    authority=AUTHORITY,
                    cancel_queued=True,
                    reason=INTERRUPT_REASON,
                )
            except (HostError, OSError, ValueError) as error:
                print(f"✗ {execution_id}: host refused: {type(error).__name__}: {error}")
                failures += 1
                continue
            if isinstance(reply, dict) and ("request_id" in reply or "state" in reply):
                settled = (reply.get("settlement") or {}).get("settled") if isinstance(reply.get("settlement"), dict) else None
                print(f"  receipt request_id={reply.get('request_id')} state={reply.get('state')} settled={settled}")
            else:
                print(f"  reply {json.dumps(reply, ensure_ascii=False)}")
    finally:
        if owned_room is not None:
            store = getattr(owned_room, "store", None)
            if store is not None and hasattr(store, "close"):
                store.close()
    return 0 if failures == 0 else 1


# @beacon[
#   id=oc-unbog@main,
#   slice_labels=opc-basic,opc-claude-host-sessions,
#   kind=ast,
#   comment=CLI for `oc.sh unbog interrupt <session_id...>`: resolves each exact session generation via Room.session and dispatches host-native interrupt over the fixed host socket with zero process-tree scanning, raw signals, or env socket overrides (show/stop-covered/watch deferred to 3l).,
# ]
def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    verb = argv[0]
    if verb == "interrupt":
        if len(argv) < 2:
            print("usage: oc.sh unbog interrupt <session_id ...>")
            return 2
        return interrupt(Client(), argv[1:])
    if verb in _DEFERRED_VERBS:
        print(f"oc.sh unbog {verb}: deferred to Unit 3 3l (pending Room.open_sessions / Unit 2 cmd_close)")
        return 2
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
