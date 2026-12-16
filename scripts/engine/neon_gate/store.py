"""Single-owner writer and sole deciding gate predicate for Store module `neon_gate` (F3, Design §3.11).

- `set_gate`: sole writer inside single-module `Store.write("neon_gate")`, running §3.1 caller
  attestation (`sessions.check_caller`) and role-hold verification (`role:primary` or `role:allocator`)
  atomically inside the write transaction and advancing `version` strictly by compare-and-set
  (`expected_version = 0` for the first row; `gate_version_mismatch` on mismatch).
- `require_open`: sole deciding Neon start/attach gate predicate, reading strictly via
  `Room.neon_gate(tx=tx)` and failing closed (`unknown_coverage` if table absent,
  `no_neon_gate_recorded` on empty table, `neon_gate_closed` on `'closed'`).
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import math
import time
from typing import Any

from ..room import Room
from ..state import StateRefused, sessions as session_writers
from ..store import Store
from .schema import ensure

_VALID_STATES = frozenset({"open", "closed"})


def _now_iso(now: float | None = None) -> str:
    if now is None:
        ts = time.time()
    else:
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
            raise StateRefused("invalid_argument", f"now must be a finite number, got {now!r}")
        ts = float(now)
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError) as exc:
        raise StateRefused("invalid_argument", f"now timestamp out of range: {exc}") from None


# @beacon[
#   id=engine.neon_gate@set_gate,
#   slice_labels=opc-host-store,opc-neon-host,
#   kind=ast,
#   comment=Sole F3 neon_gate writer inside single-module Store.write('neon_gate'): attests caller via sessions.check_caller and verifies role:primary or role:allocator hold atomically in-tx, then advances singleton row version by strict compare-and-set (expected_version=0 for first row; gate_version_mismatch on mismatch).,
# ]
def set_gate(
    store: Store,
    *,
    state: str,
    expected_version: int,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Write `'open'` or `'closed'` to singleton `neon_gate` via strict CAS inside `Store.write('neon_gate')`."""
    if not isinstance(state, str) or state not in _VALID_STATES:
        raise StateRefused("invalid_argument", f"state must be 'open' or 'closed', got {state!r}")
    if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
        raise StateRefused(
            "invalid_argument",
            f"expected_version must be a non-negative integer, got {expected_version!r}",
        )
    if caller is not None and (not isinstance(caller, str) or not caller.strip()):
        raise StateRefused("invalid_argument", f"caller must be a non-empty string or None, got {caller!r}")

    caller_arg = caller.strip() if isinstance(caller, str) else None
    set_at = _now_iso(now)
    ensure(store)

    with store.write("neon_gate") as tx:
        caller_row = session_writers.check_caller(tx, caller_arg, env)
        caller_id = str(caller_row["id"])
        if not (
            session_writers.holds(tx, caller_id, "role:primary")
            or session_writers.holds(tx, caller_id, "role:allocator")
        ):
            raise StateRefused(
                "no_authority",
                f"neon_gate requires role:primary or role:allocator hold; session {caller_id!r} holds neither",
                details={"caller": caller_id},
            )

        row = tx.execute("SELECT state, set_at, set_by, version FROM neon_gate WHERE id = 1").fetchone()
        current_version = 0 if row is None else int(row["version"])
        if current_version != expected_version:
            raise StateRefused(
                "gate_version_mismatch",
                f"neon_gate moved: currently version {current_version} "
                f"(state={None if row is None else row['state']!r}), expected version {expected_version}",
                details={
                    "version": current_version,
                    "expected_version": expected_version,
                    "state": None if row is None else row["state"],
                },
            )

        new_version = current_version + 1
        if row is None:
            tx.execute(
                "INSERT INTO neon_gate (id, state, set_at, set_by, version) VALUES (1, ?, ?, ?, 1)",
                (state, set_at, caller_id),
            )
        else:
            cur = tx.execute(
                "UPDATE neon_gate SET state = ?, set_at = ?, set_by = ?, version = ? "
                "WHERE id = 1 AND version = ?",
                (state, set_at, caller_id, new_version, expected_version),
            )
            if cur.rowcount != 1:
                raise StateRefused(
                    "gate_version_mismatch",
                    f"neon_gate CAS update affected {cur.rowcount} rows (expected version {expected_version})",
                    details={"expected_version": expected_version},
                )

        saved = tx.execute("SELECT state, set_at, set_by, version FROM neon_gate WHERE id = 1").fetchone()
        return {
            "state": saved["state"],
            "set_at": saved["set_at"],
            "set_by": saved["set_by"],
            "version": int(saved["version"]),
        }


# @beacon[
#   id=engine.neon_gate@require_open,
#   slice_labels=opc-neon-host,opc-room-api,
#   kind=ast,
#   comment=Sole deciding F3 Neon start/attach gate predicate (published for A5 X1 filler and called inside antigravity Runtime.launch and Runtime._attach BEGIN IMMEDIATE transactions): reads strictly via Room.neon_gate(tx=tx) and fails closed with unknown_coverage, no_neon_gate_recorded, or neon_gate_closed.,
# ]
def require_open(store_or_room: Any, *, tx: Any = None) -> dict[str, Any]:
    """Require an open `neon_gate` row via `Room.neon_gate(tx=tx)`, failing closed on absent/closed/unreadable."""
    room = store_or_room if isinstance(store_or_room, Room) else Room.over(store_or_room)
    ans = room.neon_gate(tx=tx)
    if not ans.get("ok"):
        raise StateRefused(
            str(ans.get("code") or "unknown_coverage"),
            str(ans.get("message") or "Room.neon_gate failed"),
        )
    gate = ans.get("data")
    if gate is None:
        raise StateRefused(
            "no_neon_gate_recorded",
            "Neon start gate has no recorded row; run oc.sh neon_switch gate open first",
        )
    state = gate.get("state")
    if state == "closed":
        raise StateRefused(
            "neon_gate_closed",
            "Neon start gate is closed",
            details={"gate": dict(gate)},
        )
    if state != "open":
        raise StateRefused(
            "neon_gate_invalid",
            f"unexpected neon_gate state: {state!r}",
            details={"gate": dict(gate)},
        )
    return dict(gate)
