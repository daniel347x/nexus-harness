"""F8 `CoreExtensions` filler factory (`build_f8_fillers`, Design §5.1, §12.3, CH-W & X-13).

Registered in `config/field_ownership.toml` under `piece = "F8"`,
`factory = "engine.operations.fillers:build_f8_fillers"`,
`interfaces = ["X1", "X5", "X7", "X21"]`, `store_modules = ["operations"]`.

Every filler executes inside the calling core act's already-open transaction or read snapshot,
never opens its own `Store.write`, and never performs file I/O inside SQLite transactions.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import math
from pathlib import Path
import time
from typing import Any

from ..msg.worker import DEFAULT_HALT_LOCK, read_halt_lock
from ..room import Room
from ..state import BoundFillerContext, StateRefused, sessions
from .store import record_halt_recovery_session

_VALID_HALT_STATES: frozenset[str] = frozenset({"absent", "active", "unreadable"})


def _parse_halt_recovery_flag(start_args: Mapping[str, Any] | None) -> bool:
    if start_args is None:
        return False
    if not isinstance(start_args, Mapping):
        raise StateRefused("invalid_argument", "start_args must be a mapping or None")
    raw = start_args.get("halt_recovery")
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise StateRefused("invalid_argument", f"start_args.halt_recovery must be bool or None, got {raw!r}")
    return raw


def _parse_halt_lock_preflight(preflight: Mapping[str, Any] | None) -> tuple[str, str | None] | None:
    if preflight is None:
        return None
    if not isinstance(preflight, Mapping):
        raise StateRefused("invalid_argument", "preflight must be a mapping or None")
    halt_pf = preflight.get("halt_lock")
    if halt_pf is None:
        return None
    if not isinstance(halt_pf, Mapping):
        raise StateRefused("invalid_argument", f"preflight['halt_lock'] must be a mapping, got {halt_pf!r}")
    state = halt_pf.get("state")
    if not isinstance(state, str) or state not in _VALID_HALT_STATES:
        raise StateRefused(
            "invalid_argument",
            f"preflight['halt_lock']['state'] must be one of {sorted(_VALID_HALT_STATES)}, got {state!r}",
        )
    incident_id = halt_pf.get("incident_id")
    if state == "active":
        if not isinstance(incident_id, str) or not incident_id.strip():
            raise StateRefused(
                "invalid_argument",
                "active preflight['halt_lock'] requires a non-empty string incident_id",
            )
        return ("active", incident_id.strip())
    return (state, None)


# @beacon[
#   id=engine.operations.fillers@read_halt_recovery_preflight,
#   slice_labels=opc-engine,opc-data-map,opc-seat-lifecycle,
#   kind=ast,
#   comment=Preflight reader run strictly outside SQLite before sessions.start: reuses engine.msg.worker.read_halt_lock with zero duplicate halt.lock parser and returns {'state': 'absent'|'active'|'unreadable', 'incident_id': str|None}.,
# ]
def read_halt_recovery_preflight(halt_lock_path: Path | str = DEFAULT_HALT_LOCK) -> dict[str, Any]:
    """Read `halt.lock` outside SQLite via `engine.msg.worker.read_halt_lock` for `sessions.start` preflight."""
    state, incident_id = read_halt_lock(halt_lock_path)
    return {"state": state, "incident_id": incident_id}


# @beacon[
#   id=engine.operations.fillers@build_f8_fillers,
#   slice_labels=opc-engine,opc-data-map,opc-seat-lifecycle,
#   kind=ast,
#   comment=F8 CoreExtensions filler factory binding X1 (halt-recovery gate and incident-scoped registration/inheritance), X5 (OpenCode restart waiting->ready transition and non-sealing lead done program_waits clear), X7 (seal program_waits clear, CH-W Rule 7), and strictly read-only X21 (two-case halt-delivery gate over both Tx and Mail.step _ReadOnlyTxView).,
# ]
def build_f8_fillers(ctx: BoundFillerContext) -> dict[str, Callable[..., Any]]:
    """Build F8's 4 executable `CoreExtensions` hooks (`X1`, `X5`, `X7`, `X21`)."""
    del ctx

    def x1_halt_recovery(
        tx: Any,
        *,
        phase: str,
        mode: str,
        engine: str,
        role: str,
        session: str | None,
        generation: int | None,
        model: str | None,
        requested_model: str | None,
        requested_ladder: str | None,
        requested_rung: int | None,
        parent: str | None,
        program: str | None,
        seat: str | None,
        caller: str | None,
        start_args: Mapping[str, Any] | None = None,
        native_source: str | None = None,
        preflight: Mapping[str, Any] | None = None,
        start_key: str | None = None,
        now: float | None = None,
    ) -> None:
        del engine, generation, model, requested_model, requested_ladder, requested_rung
        del parent, program, seat, native_source, start_key

        if mode == "resume":
            return None

        halt_req = _parse_halt_recovery_flag(start_args)
        halt_pf = _parse_halt_lock_preflight(preflight)

        if phase == "gate":
            if halt_pf is None:
                if halt_req:
                    raise StateRefused(
                        "halt_lock_not_preflighted",
                        "halt_recovery=True requires preflight['halt_lock'] read outside SQLite",
                    )
                return None
            state, _incident_id = halt_pf
            if state == "unreadable":
                if halt_req:
                    raise StateRefused(
                        "halt_lock_unreadable",
                        "halt.lock is unreadable or malformed; refusing halt_recovery start",
                    )
                return None
            if state == "absent":
                if halt_req:
                    raise StateRefused(
                        "no_active_halt",
                        "halt_recovery=True requires an active halt.lock incident",
                    )
                return None
            if halt_req:
                if role != "manager_fork":
                    raise StateRefused(
                        "halt_recovery_requires_manager_fork",
                        f"halt_recovery=True requires role='manager_fork', got {role!r}",
                    )
                if caller is None or not sessions.holds(tx, caller, "role:primary"):
                    raise StateRefused(
                        "no_authority",
                        f"halt_recovery=True requires a caller holding role:primary, got {caller!r}",
                    )
            return None

        if phase == "record":
            if mode != "start" or session is None or halt_pf is None:
                return None
            state, incident_id = halt_pf
            if state != "active" or incident_id is None:
                return None
            if halt_req:
                if caller is None:
                    raise StateRefused("no_authority", "halt_recovery=True requires an attested caller")
                record_halt_recovery_session(
                    tx,
                    incident_id=incident_id,
                    session_id=session,
                    granted_by=caller,
                    now=now,
                )
            elif caller is not None:
                ans = Room.over(tx.store).halt_recovery_session(incident_id, caller, tx=tx)
                if ans["ok"]:
                    record_halt_recovery_session(
                        tx,
                        incident_id=incident_id,
                        session_id=session,
                        granted_by=caller,
                        now=now,
                    )
                elif ans["code"] != "not_found":
                    raise StateRefused(str(ans["code"]), str(ans["message"]))
            return None

        return None

    def x5_stop_operations(
        tx: Any,
        *,
        caller: str,
        kind: str,
        covers: int,
        owes_work: bool,
        close: bool,
        now: float,
    ) -> None:
        del covers, owes_work, close

        if now is None:
            ts = time.time()
        elif isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
            raise StateRefused("invalid_argument", f"now must be a finite number, got {now!r}")
        else:
            ts = float(now)

        srow = tx.execute(
            "SELECT generation, program, seat, holds_seat FROM sessions WHERE id = ?",
            (caller,),
        ).fetchone()
        stop_gen = srow["generation"] if srow is not None else None

        tx.execute(
            """UPDATE opencode_restart_requests
               SET admission_state = 'ready', ready_at = ?, stop_generation = ?
               WHERE admission_state = 'waiting' AND requested_by = ?""",
            (ts, stop_gen, caller),
        )

        if (
            kind == "done"
            and srow is not None
            and srow["program"] is not None
            and srow["seat"] == f"program:{srow['program']}"
            and srow["holds_seat"] == 1
            and sessions.holds(tx, caller, f"program:{srow['program']}")
        ):
            tx.execute("DELETE FROM program_waits WHERE program = ?", (srow["program"],))

    def x7_seal_clear_program_wait(
        tx: Any,
        *,
        program: str,
        caller: str,
        door: str | None,
        now: float,
    ) -> None:
        del caller, door, now
        tx.execute("DELETE FROM program_waits WHERE program = ?", (program,))

    def x21_halt_delivery_gate(
        tx: Any,
        *,
        resolved_to: str,
        incident_id: str,
    ) -> None:
        if not isinstance(resolved_to, str) or not resolved_to.strip():
            raise StateRefused("invalid_argument", f"resolved_to must be a non-empty string, got {resolved_to!r}")
        if not isinstance(incident_id, str) or not incident_id.strip():
            raise StateRefused("invalid_argument", f"incident_id must be a non-empty string, got {incident_id!r}")
        rto = resolved_to.strip()
        iid = incident_id.strip()

        if sessions.holds(tx, rto, "role:primary"):
            return None

        store = getattr(tx, "store", None)
        reader_tx: Any = tx
        if store is None:
            snap = getattr(tx, "_snap", None)
            store = getattr(snap, "store", None) if snap is not None else None
            reader_tx = snap
        if store is None:
            raise StateRefused(
                "unknown_coverage",
                "X21 cannot resolve Store from transaction or read snapshot",
            )

        ans = Room.over(store).halt_recovery_session(iid, rto, tx=reader_tx)
        if ans["ok"]:
            return None
        if ans["code"] == "not_found":
            raise StateRefused(
                "halt_in_force",
                f"session {rto!r} is not admitted during halt incident {iid!r}",
            )
        raise StateRefused(str(ans["code"]), str(ans["message"]))

    return {
        "X1": x1_halt_recovery,
        "X5": x5_stop_operations,
        "X7": x7_seal_clear_program_wait,
        "X21": x21_halt_delivery_gate,
    }
