"""Single-module ``Store.write("refusals")`` writers and 30-day bounded retention (F4 O27 #9, §3.14.6)."""
from __future__ import annotations

from collections.abc import Mapping
import math
import sqlite3
import sys
import time
from typing import Any

from .. import identity
from ..identity import IdentityRefused
from ..state import StateRefused
from ..store import (
    RETENTION_DELETE_LIMIT,
    RETENTION_EXAMINE_LIMIT,
    Store,
    StoreError,
    step_retention_delete,
)

RETENTION_DAYS: int = 30
RETENTION_SECONDS: int = RETENTION_DAYS * 86400

_VALID_ENGINES: frozenset[str] = frozenset({"claude", "opencode", "antigravity"})


def _require_non_empty_str(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string, got {value!r}")
    return value.strip()


def _optional_str(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string or None, got {value!r}")
    return value


def _validate_engine(engine: Any) -> str | None:
    if engine is None:
        return None
    if not isinstance(engine, str) or engine not in _VALID_ENGINES:
        raise ValueError(f"engine must be one of {sorted(_VALID_ENGINES)} or None, got {engine!r}")
    return engine


def _validate_epoch(name: str, value: float | None) -> float:
    if value is None:
        return time.time()
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite numeric epoch, got {value!r}")
    return float(value)


# @beacon[
#   id=engine.refusals.store@record_refusal,
#   slice_labels=opc-data-map,opc-stores,
#   kind=ast,
#   comment=Single-module Store.write('refusals') writer appending one structured local refusal row into refusals_events and returning its 13-key dict; never runs inside Store.write('state') and never fabricates unknown fields.,
# ]
def record_refusal(
    store: Store,
    *,
    act: str,
    code: str,
    engine: str | None = None,
    provider: str | None = None,
    pool: str | None = None,
    login: str | None = None,
    model: str | None = None,
    program: str | None = None,
    session: str | None = None,
    caller: str | None = None,
    detail: str | None = None,
    at: float | None = None,
) -> dict[str, Any]:
    """Append one local refusal row inside its own short single-module ``Store.write("refusals")`` transaction."""
    act_val = _require_non_empty_str("act", act)
    code_val = _require_non_empty_str("code", code)
    engine_val = _validate_engine(engine)
    provider_val = _optional_str("provider", provider)
    pool_val = _optional_str("pool", pool)
    login_val = _optional_str("login", login)
    model_val = _optional_str("model", model)
    program_val = _optional_str("program", program)
    session_val = _optional_str("session", session)
    caller_val = _optional_str("caller", caller)
    detail_val = _optional_str("detail", detail)
    ts = _validate_epoch("at", at)

    with store.write("refusals") as tx:
        cur = tx.execute(
            """INSERT INTO refusals_events
               (at, act, code, engine, provider, pool, login, model, program, session, caller, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                ts,
                act_val,
                code_val,
                engine_val,
                provider_val,
                pool_val,
                login_val,
                model_val,
                program_val,
                session_val,
                caller_val,
                detail_val,
            ),
        )
        row_id = int(cur.lastrowid)

    return {
        "id": row_id,
        "at": ts,
        "act": act_val,
        "code": code_val,
        "engine": engine_val,
        "provider": provider_val,
        "pool": pool_val,
        "login": login_val,
        "model": model_val,
        "program": program_val,
        "session": session_val,
        "caller": caller_val,
        "detail": detail_val,
    }


def record_refusal_after_rollback(
    store: Store,
    *,
    act: str,
    code: str,
    engine: str | None = None,
    provider: str | None = None,
    pool: str | None = None,
    login: str | None = None,
    model: str | None = None,
    program: str | None = None,
    session: str | None = None,
    caller: str | None = None,
    detail: str | None = None,
    at: float | None = None,
) -> dict[str, Any] | None:
    """Record one refusal strictly AFTER a refused act's ``Store.write("state")`` transaction has exited/rolled back.

    If writing fails, emits one loud diagnostic line to ``sys.stderr`` and returns ``None`` so the refusing act
    never hides or overturns its original refusal (§3.14.6).
    """
    try:
        return record_refusal(
            store,
            act=act,
            code=code,
            engine=engine,
            provider=provider,
            pool=pool,
            login=login,
            model=model,
            program=program,
            session=session,
            caller=caller,
            detail=detail,
            at=at,
        )
    except (OSError, sqlite3.Error, StoreError, ValueError) as err:
        print(
            f"refusals_events write failed for act={act!r} code={code!r}: {err}",
            file=sys.stderr,
        )
        return None


# @beacon[
#   id=engine.refusals.store@prune_refusals,
#   slice_labels=opc-data-map,opc-stores,
#   kind=ast,
#   comment=Bounded 30-day retention step over refusals_events inside single-module Store.write('refusals') using engine.store.step_retention_delete (LIMIT <= 500, optional job:oc-engine-retention kernel attestation, preserving AUTOINCREMENT monotonicity).,
# ]
def prune_refusals(
    store: Store,
    *,
    now: float | None = None,
    after: tuple[float, int] | None = None,
    delete_limit: int = RETENTION_DELETE_LIMIT,
    examine_limit: int = RETENTION_EXAMINE_LIMIT,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
) -> dict[str, Any]:
    """Delete at most ``delete_limit`` (<= 500) ``refusals_events`` rows older than 30 days in one short tx."""
    now_ts = _validate_epoch("now", now)
    if isinstance(delete_limit, bool) or not isinstance(delete_limit, int) or not (1 <= delete_limit <= RETENTION_DELETE_LIMIT):
        raise ValueError(f"delete_limit must be an integer in 1..{RETENTION_DELETE_LIMIT}, got {delete_limit!r}")
    if isinstance(examine_limit, bool) or not isinstance(examine_limit, int) or examine_limit < 1:
        raise ValueError(f"examine_limit must be a positive integer, got {examine_limit!r}")

    if attested_actor:
        try:
            unit_kind, bare_unit = identity.attested_unit(environ=env)
        except IdentityRefused as err:
            raise StateRefused(err.code, err.message) from None
        if (unit_kind, bare_unit) != ("job", "oc-engine-retention"):
            raise StateRefused(
                "no_authority",
                f"only job:oc-engine-retention may prune refusals_events, got {unit_kind}:{bare_unit}",
            )

    cutoff = now_ts - RETENTION_SECONDS
    with store.write("refusals") as tx:
        step = step_retention_delete(
            tx,
            table="refusals_events",
            age_expr="at",
            cutoff=cutoff,
            after=after,
            delete_limit=delete_limit,
            examine_limit=examine_limit,
        )
    return {
        "examined": step.examined,
        "deleted": step.deleted,
        "cursor": step.cursor,
        "exhausted": step.exhausted,
        "cutoff": cutoff,
    }
