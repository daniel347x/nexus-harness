"""Single-module ``Store.write("proxy")`` writers and config-gated retention (F3 R11/H8, Design §3.10.5)."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
from typing import Any

from .. import identity
from ..identity import IdentityRefused
from ..state import StateRefused
from ..store import (
    RETENTION_DELETE_LIMIT,
    RETENTION_EXAMINE_LIMIT,
    Store,
    step_retention_delete,
)

DEFAULT_OC_CONFIG_PATH: Path = Path(__file__).resolve().parents[2] / ".oc_config.json"
PROXY_RETENTION_KEY: str = "proxy_exchange_retention_days"

VALID_WIRE_ACCOUNT_KINDS: frozenset[str] = frozenset({
    "chatgpt_account_id",
    "opencode_credential_id",
})
VALID_STREAM_OUTCOMES: frozenset[str] = frozenset({
    "normal_end",
    "read_error",
    "write_error",
    "unknown",
})

_ROW_COLS: str = (
    "exchange_id, session_id, route, requested_model, response_model, "
    "wire_account_id, wire_account_kind, state, http_status, stream_outcome, "
    "error_type, forwarded_at, ended_at"
)


class ProxyConfigError(StateRefused):
    """Fail-closed configuration refusal for proxy store settings (zero code defaults, zero env overrides)."""


def utc_now_iso(ts: float | int | str | None = None) -> str:
    """Fixed-width UTC ISO-8601 timestamp (``YYYY-MM-DDTHH:MM:SS.ffffffZ``) so SQLite TEXT compares chronologically."""
    if ts is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(ts, bool):
        raise ValueError("timestamp must be a finite epoch number, timezone-aware ISO-8601 string, or None")
    if isinstance(ts, (int, float)):
        val = float(ts)
        if not math.isfinite(val):
            raise ValueError(f"timestamp must be finite, got {ts!r}")
        return datetime.fromtimestamp(val, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(ts, str):
        text = ts.strip()
        if not text:
            raise ValueError("timestamp string must be non-empty")
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError(f"timestamp string must include an explicit UTC/offset timezone, got {ts!r}")
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    raise ValueError(f"unsupported timestamp value: {ts!r}")


def _require_non_empty_str(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string, got {value!r}")
    return value.strip()


def _optional_non_empty_str(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string or None, got {value!r}")
    return value.strip()


def _validate_session_id(session_id: Any) -> str | None:
    if session_id is None:
        return None
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError(f"session_id must be a non-empty string or None, got {session_id!r}")
    cleaned = session_id.strip()
    if cleaned == "-":
        raise ValueError("session_id must be None when absent, never '-'")
    return cleaned


def _validate_wire_account(wire_account_id: Any, wire_account_kind: Any) -> tuple[str | None, str | None]:
    if wire_account_id is None and wire_account_kind is None:
        return None, None
    if wire_account_id is None or wire_account_kind is None:
        raise ValueError("wire_account_id and wire_account_kind must either both be set or both be None")
    acct = _require_non_empty_str("wire_account_id", wire_account_id)
    kind = _require_non_empty_str("wire_account_kind", wire_account_kind)
    if kind not in VALID_WIRE_ACCOUNT_KINDS:
        raise ValueError(
            f"wire_account_kind must be one of {sorted(VALID_WIRE_ACCOUNT_KINDS)}, got {kind!r}"
        )
    return acct, kind


def read_proxy_retention_days(*, config_path: str | Path | None = None) -> int:
    """Read ``proxy_exchange_retention_days`` from ``scripts/.oc_config.json`` (fail-closed, zero default/env)."""
    path = DEFAULT_OC_CONFIG_PATH if config_path is None else Path(config_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ProxyConfigError(
            "config_file_missing",
            f"proxy retention config file {path} does not exist; no code default is permitted",
        ) from None
    except (OSError, ValueError) as exc:
        raise ProxyConfigError(
            "config_file_unreadable",
            f"proxy retention config file {path} could not be read: {exc}",
        ) from None
    if not isinstance(raw, dict):
        raise ProxyConfigError(
            "config_file_invalid",
            f"proxy retention config file {path} must hold a JSON object",
        )
    if PROXY_RETENTION_KEY not in raw:
        raise ProxyConfigError(
            "config_key_missing",
            f"config key {PROXY_RETENTION_KEY!r} is missing from {path}",
        )
    val = raw[PROXY_RETENTION_KEY]
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise ProxyConfigError(
            "config_key_invalid",
            f"config key {PROXY_RETENTION_KEY!r} in {path} must be a positive integer, got {val!r}",
        )
    return val


# @beacon[
#   id=engine.proxy.store@ProxyStore,
#   slice_labels=opc-data-map,opc-stores,opc-proxy-plugins,
#   kind=ast,
#   comment=Single-module Store.write('proxy') owner of proxy_exchanges: INSERTs one 'forwarded' row per upstream attempt (strict plain INSERT, never overwriting an existing row), CAS-transitions to 'completed' or 'failed', and prunes aged rows via fail-closed proxy_exchange_retention_days.,
# ]
class ProxyStore:
    """Sole writer for ``proxy_exchanges`` inside single-module ``Store.write("proxy")`` transactions."""

    @staticmethod
    def record_forwarded(
        store: Store,
        *,
        exchange_id: str,
        session_id: str | None = None,
        route: str,
        requested_model: str | None = None,
        wire_account_id: str | None = None,
        wire_account_kind: str | None = None,
        forwarded_at: float | int | str | None = None,
    ) -> dict[str, Any]:
        """Insert one new per-attempt ``'forwarded'`` row before upstream connect (strict plain INSERT, never overwriting)."""
        eid = _require_non_empty_str("exchange_id", exchange_id)
        sid = _validate_session_id(session_id)
        route_val = _require_non_empty_str("route", route)
        req_model = _optional_non_empty_str("requested_model", requested_model)
        acct_id, acct_kind = _validate_wire_account(wire_account_id, wire_account_kind)
        fwd_iso = utc_now_iso(forwarded_at)

        with store.write("proxy") as tx:
            tx.execute(
                """INSERT INTO proxy_exchanges (
                    exchange_id, session_id, route, requested_model, response_model,
                    wire_account_id, wire_account_kind, state, http_status,
                    stream_outcome, error_type, forwarded_at, ended_at
                ) VALUES (?, ?, ?, ?, NULL, ?, ?, 'forwarded', NULL, NULL, NULL, ?, NULL)""",
                (eid, sid, route_val, req_model, acct_id, acct_kind, fwd_iso),
            )
        return {
            "exchange_id": eid,
            "session_id": sid,
            "route": route_val,
            "requested_model": req_model,
            "response_model": None,
            "wire_account_id": acct_id,
            "wire_account_kind": acct_kind,
            "state": "forwarded",
            "http_status": None,
            "stream_outcome": None,
            "error_type": None,
            "forwarded_at": fwd_iso,
            "ended_at": None,
        }

    @staticmethod
    def complete_exchange(
        store: Store,
        *,
        exchange_id: str,
        http_status: int,
        stream_outcome: str,
        response_model: str | None = None,
        ended_at: float | int | str | None = None,
    ) -> dict[str, Any]:
        """CAS one ``'forwarded'`` attempt row to ``'completed'`` with status, outcome, optional response_model, and ended_at."""
        eid = _require_non_empty_str("exchange_id", exchange_id)
        if isinstance(http_status, bool) or not isinstance(http_status, int):
            raise ValueError(f"http_status must be an integer, got {http_status!r}")
        outcome = _require_non_empty_str("stream_outcome", stream_outcome)
        if outcome not in VALID_STREAM_OUTCOMES:
            raise ValueError(
                f"stream_outcome must be one of {sorted(VALID_STREAM_OUTCOMES)}, got {outcome!r}"
            )
        resp_model = _optional_non_empty_str("response_model", response_model)
        end_iso = utc_now_iso(ended_at)

        with store.write("proxy") as tx:
            cur = tx.execute(
                """UPDATE proxy_exchanges
                   SET state = 'completed',
                       http_status = ?,
                       response_model = ?,
                       stream_outcome = ?,
                       ended_at = ?
                   WHERE exchange_id = ? AND state = 'forwarded'""",
                (http_status, resp_model, outcome, end_iso, eid),
            )
            if cur.rowcount != 1:
                existing = tx.execute(
                    "SELECT state FROM proxy_exchanges WHERE exchange_id = ?",
                    (eid,),
                ).fetchone()
                if existing is None:
                    raise StateRefused("not_found", f"proxy exchange not found: {eid}")
                raise StateRefused(
                    "invalid_transition",
                    f"proxy exchange {eid} is in state {existing['state']!r}, expected 'forwarded'",
                )
            row = tx.execute(
                f"SELECT {_ROW_COLS} FROM proxy_exchanges WHERE exchange_id = ?",
                (eid,),
            ).fetchone()
        return dict(row)

    @staticmethod
    def fail_exchange(
        store: Store,
        *,
        exchange_id: str,
        error_type: str,
        ended_at: float | int | str | None = None,
    ) -> dict[str, Any]:
        """CAS one ``'forwarded'`` attempt row to ``'failed'`` on pre-status connect/transport error."""
        eid = _require_non_empty_str("exchange_id", exchange_id)
        err_val = _require_non_empty_str("error_type", error_type)
        end_iso = utc_now_iso(ended_at)

        with store.write("proxy") as tx:
            cur = tx.execute(
                """UPDATE proxy_exchanges
                   SET state = 'failed',
                       error_type = ?,
                       ended_at = ?
                   WHERE exchange_id = ? AND state = 'forwarded'""",
                (err_val, end_iso, eid),
            )
            if cur.rowcount != 1:
                existing = tx.execute(
                    "SELECT state FROM proxy_exchanges WHERE exchange_id = ?",
                    (eid,),
                ).fetchone()
                if existing is None:
                    raise StateRefused("not_found", f"proxy exchange not found: {eid}")
                raise StateRefused(
                    "invalid_transition",
                    f"proxy exchange {eid} is in state {existing['state']!r}, expected 'forwarded'",
                )
            row = tx.execute(
                f"SELECT {_ROW_COLS} FROM proxy_exchanges WHERE exchange_id = ?",
                (eid,),
            ).fetchone()
        return dict(row)

    # @beacon[
    #   id=engine.proxy.store@prune_older_than,
    #   slice_labels=opc-data-map,opc-stores,opc-proxy-plugins,
    #   kind=ast,
    #   comment=Bounded single-module Store.write('proxy') retention step deleting proxy_exchanges rows with COALESCE(ended_at, forwarded_at) older than fail-closed proxy_exchange_retention_days from scripts/.oc_config.json (LIMIT <= 500, indexed by proxy_exchanges_retention_idx, optional job:oc-engine-retention attestation).,
    # ]
    @staticmethod
    def prune_older_than(
        store: Store,
        *,
        config_path: str | Path | None = None,
        now: float | int | None = None,
        after: tuple[str, int] | None = None,
        delete_limit: int = RETENTION_DELETE_LIMIT,
        examine_limit: int = RETENTION_EXAMINE_LIMIT,
        env: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
    ) -> dict[str, Any]:
        """Delete at most ``delete_limit`` (<= 500) aged ``proxy_exchanges`` rows in one short ``"proxy"`` tx."""
        days = read_proxy_retention_days(config_path=config_path)
        if (
            isinstance(delete_limit, bool)
            or not isinstance(delete_limit, int)
            or not (1 <= delete_limit <= RETENTION_DELETE_LIMIT)
        ):
            raise ValueError(
                f"delete_limit must be an integer in 1..{RETENTION_DELETE_LIMIT}, got {delete_limit!r}"
            )
        if isinstance(examine_limit, bool) or not isinstance(examine_limit, int) or examine_limit < 1:
            raise ValueError(f"examine_limit must be a positive integer, got {examine_limit!r}")
        if now is None:
            now_ts = time.time()
        else:
            if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
                raise ValueError(f"now must be a finite numeric epoch or None, got {now!r}")
            now_ts = float(now)
        if after is not None:
            if (
                not isinstance(after, tuple)
                or len(after) != 2
                or not isinstance(after[0], str)
                or not after[0].strip()
                or isinstance(after[1], bool)
                or not isinstance(after[1], int)
            ):
                raise ValueError(f"after must be a (timestamp_str, rowid_int) tuple or None, got {after!r}")

        if attested_actor:
            try:
                unit_kind, bare_unit = identity.attested_unit(environ=env)
            except IdentityRefused as err:
                raise StateRefused(err.code, err.message) from None
            if (unit_kind, bare_unit) != ("job", "oc-engine-retention"):
                raise StateRefused(
                    "no_authority",
                    f"only job:oc-engine-retention may prune proxy_exchanges, got {unit_kind}:{bare_unit}",
                )

        cutoff_iso = utc_now_iso(now_ts - days * 86400)
        with store.write("proxy") as tx:
            step = step_retention_delete(
                tx,
                table="proxy_exchanges",
                age_expr="COALESCE(ended_at, forwarded_at)",
                cutoff=cutoff_iso,
                after=after,
                delete_limit=delete_limit,
                examine_limit=examine_limit,
            )
        return {
            "examined": step.examined,
            "deleted": step.deleted,
            "cursor": step.cursor,
            "exhausted": step.exhausted,
            "cutoff": cutoff_iso,
            "retention_days": days,
        }


def record_forwarded(
    store: Store,
    *,
    exchange_id: str,
    session_id: str | None = None,
    route: str,
    requested_model: str | None = None,
    wire_account_id: str | None = None,
    wire_account_kind: str | None = None,
    forwarded_at: float | int | str | None = None,
) -> dict[str, Any]:
    """Module-level convenience wrapper for ``ProxyStore.record_forwarded``."""
    return ProxyStore.record_forwarded(
        store,
        exchange_id=exchange_id,
        session_id=session_id,
        route=route,
        requested_model=requested_model,
        wire_account_id=wire_account_id,
        wire_account_kind=wire_account_kind,
        forwarded_at=forwarded_at,
    )


def complete_exchange(
    store: Store,
    *,
    exchange_id: str,
    http_status: int,
    stream_outcome: str,
    response_model: str | None = None,
    ended_at: float | int | str | None = None,
) -> dict[str, Any]:
    """Module-level convenience wrapper for ``ProxyStore.complete_exchange``."""
    return ProxyStore.complete_exchange(
        store,
        exchange_id=exchange_id,
        http_status=http_status,
        stream_outcome=stream_outcome,
        response_model=response_model,
        ended_at=ended_at,
    )


def fail_exchange(
    store: Store,
    *,
    exchange_id: str,
    error_type: str,
    ended_at: float | int | str | None = None,
) -> dict[str, Any]:
    """Module-level convenience wrapper for ``ProxyStore.fail_exchange``."""
    return ProxyStore.fail_exchange(
        store,
        exchange_id=exchange_id,
        error_type=error_type,
        ended_at=ended_at,
    )


def prune_older_than(
    store: Store,
    *,
    config_path: str | Path | None = None,
    now: float | int | None = None,
    after: tuple[str, int] | None = None,
    delete_limit: int = RETENTION_DELETE_LIMIT,
    examine_limit: int = RETENTION_EXAMINE_LIMIT,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
) -> dict[str, Any]:
    """Module-level convenience wrapper for ``ProxyStore.prune_older_than``."""
    return ProxyStore.prune_older_than(
        store,
        config_path=config_path,
        now=now,
        after=after,
        delete_limit=delete_limit,
        examine_limit=examine_limit,
        env=env,
        attested_actor=attested_actor,
    )
