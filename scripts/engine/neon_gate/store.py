"""Single-owner writer and sole deciding gate predicate for Store module `neon_gate` (F3, Design §3.11).

- `set_gate`: sole writer inside single-module `Store.write("neon_gate")`, running §3.1 caller
  attestation (`sessions.check_caller`) and role-hold verification (`role:primary` or `role:allocator`)
  atomically inside the write transaction and advancing `version` strictly by compare-and-set
  (`expected_version = 0` for the first row; `gate_version_mismatch` on mismatch). The App open
  path attests its unit and Dan door, returns an already-open Room.neon_gate row without
  reading either fact or writing, otherwise observes one fresh status admission before the
  write, then repeats authority and reads Room.running_sessions before the same CAS.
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

from .. import identity
from ..app.pairings import is_dan_door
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


def _attested_app_open(env: Mapping[str, Any] | None, door: Any) -> str:
    """Verify this process's existing App actor, listed act and admitted Dan door."""
    try:
        kind, unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except identity.IdentityRefused as error:
        raise StateRefused(error.code, error.message) from None
    if kind != "app" or unit != "oc-manager-app":
        raise StateRefused("no_authority", "only app:oc-manager-app may perform open_neon_gate")
    row = actors.get("oc-manager-app.service")
    if row is None or "open_neon_gate" not in row["acts"]:
        raise StateRefused("act_not_listed", "app:oc-manager-app does not list act open_neon_gate")
    if not is_dan_door(door):
        raise StateRefused("dan_door_required", "opening the Neon gate requires a Dan door")
    return "app:oc-manager-app"


# @beacon[
#   id=engine.neon_gate@set_gate,
#   slice_labels=opc-host-store,opc-neon-host,
#   kind=ast,
#   comment=Sole Neon gate CAS writer preserves I-3 and primary-or-allocator authority. After unit and Dan door attestation, the App returns an open Room.neon_gate row unchanged before either fact or any write; otherwise fresh status admission precedes Store.write, repeated attestation and Room.running_sessions before CAS. Stopped sessions hold no live slot; status is never read inside the writer transaction.,
# ]
def set_gate(
    store: Store,
    *,
    state: str,
    expected_version: int,
    caller: str | None = None,
    attested_actor: bool = False,
    door: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """CAS the singleton gate via session authority or the ordered App open act.

    An attested App press returns an already-open recorded gate before either fact.
    Otherwise fresh login admission precedes the write; repeated App authority and
    the running-session fact are checked inside it. Session callers read neither fact.
    """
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
    if attested_actor:
        if state != "open":
            raise StateRefused("app_open_only", "the App act only opens the Neon gate")
        _attested_app_open(env, door)

        answer = Room.over(store).neon_gate()
        if not answer.get("ok"):
            error = answer.get("error") or {}
            raise StateRefused(
                answer.get("code") or error.get("code") or "unknown_coverage",
                answer.get("message") or error.get("message") or "Room.neon_gate failed",
            )
        row = answer.get("data")
        if row is not None and row["state"] == "open":
            return {**row, "already_open": True}

        import oc_subscriptions

        context = oc_subscriptions.Context(store=store)
        rows = oc_subscriptions.status(ctx=context)
        login = context.neon_login()
        if login.get("status") != "known" or not login.get("identity"):
            reason = login.get("reason")
            raise StateRefused(
                "login_not_known", f"native Neon login is not known: {reason}",
                details={"reason": reason},
            )
        neon_rows = [row for row in rows if row["provider"] == "neon"]
        active = [row for row in neon_rows if row["enabled"] is True and row["active"] is True]
        if not active:
            raise StateRefused(
                "login_not_enrolled", "native Neon login has no enabled active enrolled row",
                details={"row_ids": [row["id"] for row in neon_rows],
                         "active_null_ids": [row["id"] for row in neon_rows if row["active"] is None]},
            )
        if len(active) > 1:
            raise StateRefused(
                "login_ambiguous", "native Neon login matches more than one enabled active row",
                details={"row_ids": [row["id"] for row in active]},
            )

    ensure(store)

    with store.write("neon_gate") as tx:
        if attested_actor:
            caller_id = _attested_app_open(env, door)
            answer = Room.over(store).running_sessions(engine="antigravity", tx=tx)
            if not answer.get("ok"):
                error = answer.get("error") or {}
                raise StateRefused(
                    answer.get("code") or error.get("code") or "unknown_coverage",
                    answer.get("message") or error.get("message") or "Room.open_sessions failed",
                )
            blocking = [{"id": row["id"], "process": row.get("process")}
                        for row in answer["items"] if row.get("process") != "gone"]
            if blocking:
                raise StateRefused(
                    "neon_session_live", "open Antigravity sessions have blocking process facts",
                    details={"sessions": blocking},
                )
        else:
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
