"""F2 static core extension fillers (X6 close-pending, X12 purge fence & sole purge_uses writer) and boot-id reconciliation."""
from __future__ import annotations

from datetime import datetime, timezone
import math
import sqlite3
from typing import Any, Callable

from ..state import BoundFillerContext, StateRefused
from ..state import process as state_process

_VALID_ENGINES: frozenset[str] = frozenset({"claude", "opencode", "antigravity"})


def _non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StateRefused("invalid_argument", f"{name} must be a non-empty string")
    return value.strip()


def _valid_engine(value: Any) -> str:
    eng = _non_empty_str(value, "engine")
    if eng not in _VALID_ENGINES:
        raise StateRefused("invalid_argument", f"engine must be one of {sorted(_VALID_ENGINES)}, got {value!r}")
    return eng


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise StateRefused("invalid_argument", f"{name} must be a positive integer, got {value!r}")
    return value


def _utc_iso(now: float | int | str | None, *, required: bool = False) -> str:
    if now is None:
        if required:
            raise StateRefused("invalid_argument", "now must be provided")
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(now, bool):
        raise StateRefused("invalid_argument", "now must be an ISO UTC string or finite epoch timestamp")
    if isinstance(now, str):
        text = now.strip()
        if not text:
            raise StateRefused("invalid_argument", "now must be a non-empty string")
        return text
    if isinstance(now, (int, float)):
        val = float(now)
        if not math.isfinite(val):
            raise StateRefused("invalid_argument", "now must be finite")
        return datetime.fromtimestamp(val, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    raise StateRefused("invalid_argument", f"unsupported now value: {now!r}")


def _require_boot_id() -> str:
    boot_id = state_process._read_boot_id(state_process.BOOT_ID_PATH)
    if boot_id is None:
        raise StateRefused(
            "boot_id_unavailable",
            f"kernel boot_id unreadable at {state_process.BOOT_ID_PATH}",
        )
    return boot_id


def _deleting_target_for_native(tx: Any, engine: str, native_id: str) -> str | None:
    row = tx.execute(
        "SELECT target FROM purges INDEXED BY purges_native_idx "
        "WHERE engine = ? AND engine_session_id = ? AND engine_session_id IS NOT NULL "
        "AND state = 'deleting' LIMIT 1",
        (engine, native_id),
    ).fetchone()
    return row["target"] if row is not None else None


# @beacon[
#   id=engine.purge.fillers@on_session_close,
#   slice_labels=opc-engine-stores,opc-trim,opc-data-map,
#   kind=ast,
#   comment=F2 X6 close hook: reads closed session (engine, engine_session_id) inside core's ('purge','state') close transaction and inserts purges.pending with ON CONFLICT(target) DO NOTHING (preserving NULL engine_session_id on Antigravity); writes zero purge_uses rows.,
# ]
def on_session_close(
    tx: Any,
    *,
    session: str,
    closer: str | None = None,
    door: str | None = None,
    now: float | int | str | None = None,
) -> None:
    """Insert a `purges.pending` row atomically inside a core close transaction (X6; zero `purge_uses` writes)."""
    del closer, door, now
    sid = _non_empty_str(session, "session")
    row = tx.execute(
        "SELECT engine, engine_session_id FROM sessions WHERE id = ?",
        (sid,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"X6 close hook: session {sid!r} has no row")
    eng = _valid_engine(row["engine"])
    native_id = row["engine_session_id"] if eng == "antigravity" else sid
    tx.execute(
        "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
        "VALUES (?, ?, ?, 'pending', 0) "
        "ON CONFLICT(target) DO NOTHING",
        (sid, eng, native_id),
    )


# @beacon[
#   id=engine.purge.fillers@on_purge_fence,
#   slice_labels=opc-engine-stores,opc-trim,opc-data-map,
#   kind=ast,
#   comment=F2 X12 purge fence and sole purge_uses writer: read-only SELECT-only program_fence/session_fence refusing purge_in_progress strictly on purges.state='deleting' (safe inside Store.write('mark')), active purge_uses insert on pre_effect and start (requiring explicit integer generation), and act-time purge_uses ending on outcome (created, error, refused:code, drained, failed_start).,
# ]
def on_purge_fence(
    tx: Any,
    *,
    phase: str,
    session: str | None = None,
    program: str | None = None,
    source: str | None = None,
    start_key: str | None = None,
    engine: str | None = None,
    outcome: str | None = None,
    generation: int | None = None,
    now: float | int | str | None = None,
) -> None:
    """Enforce the F2 `deleting` purge fence and act-time `purge_uses` lifecycle (X12)."""
    if phase == "program_fence":
        prog = _non_empty_str(program, "program")
        rows = tx.execute(
            "SELECT id, engine, engine_session_id FROM sessions WHERE program = ?",
            (prog,),
        ).fetchall()
        for srow in rows:
            sid = srow["id"]
            hit = tx.execute(
                "SELECT target FROM purges WHERE target = ? AND state = 'deleting' LIMIT 1",
                (sid,),
            ).fetchone()
            if hit is not None:
                raise StateRefused(
                    "purge_in_progress",
                    f"program {prog} has session {sid} under active purge {hit['target']}",
                    details={"program": prog, "session": sid, "target": hit["target"]},
                )
            s_engine = srow["engine"]
            native_id = srow["engine_session_id"] if s_engine == "antigravity" else sid
            if native_id is not None:
                native_hit = _deleting_target_for_native(tx, s_engine, native_id)
                if native_hit is not None:
                    raise StateRefused(
                        "purge_in_progress",
                        f"program {prog} session {sid} shares native conversation under active purge {native_hit}",
                        details={"program": prog, "session": sid, "target": native_hit},
                    )
        return

    if phase == "session_fence":
        sid = _non_empty_str(session, "session")
        hit = tx.execute(
            "SELECT target FROM purges WHERE target = ? AND state = 'deleting' LIMIT 1",
            (sid,),
        ).fetchone()
        if hit is not None:
            raise StateRefused(
                "purge_in_progress",
                f"session {sid} is under active purge {hit['target']}",
                details={"session": sid, "target": hit["target"]},
            )
        srow = tx.execute(
            "SELECT engine, engine_session_id FROM sessions WHERE id = ?",
            (sid,),
        ).fetchone()
        if srow is not None:
            s_engine = srow["engine"]
            native_id = srow["engine_session_id"] if s_engine == "antigravity" else sid
            if native_id is not None:
                native_hit = _deleting_target_for_native(tx, s_engine, native_id)
                if native_hit is not None:
                    raise StateRefused(
                        "purge_in_progress",
                        f"session {sid} shares native conversation under active purge {native_hit}",
                        details={"session": sid, "target": native_hit},
                    )
        elif engine in ("claude", "opencode"):
            native_hit = _deleting_target_for_native(tx, engine, sid)
            if native_hit is not None:
                raise StateRefused(
                    "purge_in_progress",
                    f"session {sid} shares native conversation under active purge {native_hit}",
                    details={"session": sid, "target": native_hit},
                )
        return

    if phase == "pre_effect":
        skey = _non_empty_str(start_key, "start_key")
        eng = _valid_engine(engine)
        src = _non_empty_str(source, "source")
        deleting = _deleting_target_for_native(tx, eng, src)
        if deleting is not None:
            raise StateRefused(
                "purge_in_progress",
                f"source native conversation ({eng}, {src}) is under active purge {deleting}",
                details={"engine": eng, "source": src, "target": deleting},
            )
        boot_id = _require_boot_id()
        now_iso = _utc_iso(now)
        try:
            tx.execute(
                "INSERT INTO purge_uses ("
                "use_id, engine, source_native_id, started_session, started_generation, "
                "boot_id, state, created_at, ended_at, ended_why"
                ") VALUES (?, ?, ?, NULL, NULL, ?, 'active', ?, NULL, NULL)",
                (skey, eng, src, boot_id, now_iso),
            )
        except sqlite3.IntegrityError:
            raise StateRefused("duplicate_use_id", f"purge_uses row {skey!r} already exists") from None
        return

    if phase == "start":
        sid = _non_empty_str(session, "session")
        eng = _valid_engine(engine)
        src = _non_empty_str(source, "source")
        gen = _positive_int(generation, "generation")
        deleting = _deleting_target_for_native(tx, eng, src)
        if deleting is not None:
            raise StateRefused(
                "purge_in_progress",
                f"source native conversation ({eng}, {src}) is under active purge {deleting}",
                details={"engine": eng, "source": src, "target": deleting},
            )
        boot_id = _require_boot_id()
        now_iso = _utc_iso(now)
        use_id = f"{sid}:{gen}"
        try:
            tx.execute(
                "INSERT INTO purge_uses ("
                "use_id, engine, source_native_id, started_session, started_generation, "
                "boot_id, state, created_at, ended_at, ended_why"
                ") VALUES (?, ?, ?, ?, ?, ?, 'active', ?, NULL, NULL)",
                (use_id, eng, src, sid, gen, boot_id, now_iso),
            )
        except sqlite3.IntegrityError:
            raise StateRefused("duplicate_use_id", f"purge_uses row {use_id!r} already exists") from None
        return

    if phase == "outcome":
        out = _non_empty_str(outcome, "outcome")
        now_iso = _utc_iso(now)
        if out in ("created", "error") or (out.startswith("refused:") and bool(out[len("refused:") :].strip())):
            skey = _non_empty_str(start_key, "start_key")
            ended_why = "gate_refused" if out.startswith("refused:") else "engine_replied"
            started_sess = session.strip() if isinstance(session, str) and session.strip() else None
            tx.execute(
                "UPDATE purge_uses "
                "SET state = 'ended', started_session = COALESCE(started_session, ?), "
                "ended_at = ?, ended_why = ? "
                "WHERE use_id = ? AND state = 'active'",
                (started_sess, now_iso, ended_why, skey),
            )
            return
        if out == "drained":
            sid = _non_empty_str(session, "session")
            gen = _positive_int(generation, "generation")
            tx.execute(
                "UPDATE purge_uses "
                "SET state = 'ended', ended_at = ?, ended_why = 'drained' "
                "WHERE started_session = ? AND started_generation <= ? AND state = 'active'",
                (now_iso, sid, gen),
            )
            return
        if out == "failed_start":
            sid = _non_empty_str(session, "session")
            tx.execute(
                "UPDATE purge_uses "
                "SET state = 'ended', ended_at = ?, ended_why = 'failed_start' "
                "WHERE started_session = ? AND state = 'active'",
                (now_iso, sid),
            )
            return
        raise StateRefused("invalid_argument", f"unknown X12 outcome: {outcome!r}")

    raise StateRefused("invalid_argument", f"unknown X12 phase: {phase!r}")


# @beacon[
#   id=engine.purge.fillers@reconcile_purge_uses_for_boot,
#   slice_labels=opc-engine-stores,opc-trim,opc-data-map,
#   kind=ast,
#   comment=Purge-precheck boot-id reconciliation (§3.9.1:47, §3.9.2:26): ends active purge_uses rows whose boot_id differs from current_boot_id with ended_why='reboot' and performs zero drained_generation reconciliation.,
# ]
def reconcile_purge_uses_for_boot(tx: Any, *, current_boot_id: str, now: str) -> int:
    """End active `purge_uses` rows from prior kernel boots with `ended_why = 'reboot'`."""
    boot = _non_empty_str(current_boot_id, "current_boot_id")
    now_iso = _utc_iso(now, required=True)
    cur = tx.execute(
        "UPDATE purge_uses "
        "SET state = 'ended', ended_at = ?, ended_why = 'reboot' "
        "WHERE state = 'active' AND boot_id != ?",
        (now_iso, boot),
    )
    return int(cur.rowcount)


# @beacon[
#   id=engine.purge.fillers@build_f2_fillers,
#   slice_labels=opc-engine-stores,opc-trim,opc-data-map,
#   kind=ast,
#   comment=Static F2 filler factory loaded by engine.identity.load_extension_fillers() returning strictly X6 and X12 hooks (zero X1/X2 registration).,
# ]
def build_f2_fillers(ctx: BoundFillerContext) -> dict[str, Callable[..., Any]]:
    """Return F2's static core fillers narrowed strictly to `X6` and `X12`."""
    del ctx
    return {
        "X6": on_session_close,
        "X12": on_purge_fence,
    }
