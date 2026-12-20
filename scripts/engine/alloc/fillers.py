"""F3 executable CoreExtensions fillers (`X1`, `X7`; Design §3.10, §3.11, §12.3).

Registered statically under `[[extension_fillers]]` in `config/field_ownership.toml` with
`piece = "F3"`, `factory = "engine.alloc.fillers:build_f3_fillers"`, `interfaces = ["X1", "X7"]`,
and `store_modules = ["alloc"]`.

- `X1` (`phase="gate"`):
  - Antigravity `start`/`resume`: delegates strictly to H2 `engine.neon_gate.require_open(tx.store, tx=tx)`.
  - OpenCode `start`/`pre_effect`: validates declared/supplied `pool` and optional `pool_read`;
    enforces Desk D-368's 5-step fail-closed OpenRouter check against `openrouter_min_remaining_usd`
    (zero stored balance, zero code default, zero env override); enforces Kimi R17's
    `unclosed_sessions` gate identifier via `allocator_providers.pool_start_gate(pool)`, counting
    `Room.active_sessions(engine='opencode', pool)` inside the transaction (`pool_at_limit`).
  - OpenCode resume from a park rechecks the stored birth pool; idle and everyday parks hold no slot.
- `X1` (`phase="record"`):
  - OpenCode `mode="start"` only (with non-null `session`): records F3's immutable birth columns
    `sessions.pool` and `sessions.pool_read` inside the enclosing `"state"` transaction. Zero writes
    on `pre_effect`/`resume`/Claude/Neon and zero writes into `"alloc"` tables (Desk D-728).
- `X7`:
  - Delegates directly to `Allocator.on_program_sealed(tx, program, caller, now=now)` inside the
    enclosing `("alloc", "state")` seal transaction.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import math
from pathlib import Path
import time
from typing import Any
import urllib.error
import urllib.request

import allocator_providers
import oc_usage_api
import oc_usage_openrouter
from ..neon_gate import store as neon_gate_store
from ..room import Room
from ..state import BoundFillerContext, StateRefused
from .store import Allocator

DEFAULT_OC_CONFIG_PATH: Path = Path(__file__).resolve().parents[2] / ".oc_config.json"

AFTER_REFUSAL_TYPED_ERROR_TYPES: frozenset[str] = frozenset({
    "provider.rate-limit",
    "provider.quota",
    "provider.budget-limit",
    "provider.model-budget-limit",
    "provider.go-limit",
    "provider.go-access",
    "provider.free-limit",
    "provider.auth",
    "provider.chatgpt-limit",
    "provider.chatgpt-workspace-limit",
})


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    return num if math.isfinite(num) else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never forward Authorization headers to a redirect target


class _OpenRouterHTTPError(oc_usage_api.ProviderError):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"HTTP {status}")


def _http_json_get(url: str, headers: dict[str, str]) -> Any:
    """Uncached stdlib no-redirect JSON GET for OpenRouter preflight; never echoes bodies or headers."""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect).open(req) as resp:
            return json.loads(resp.read(2 * 1024 * 1024))
    except urllib.error.HTTPError as exc:
        raise _OpenRouterHTTPError(int(exc.code)) from None
    except Exception as exc:  # noqa: BLE001 - never echo response bodies or headers
        raise oc_usage_api.ProviderError(f"request failed ({type(exc).__name__})") from None


def _scrub_error_detail(error: BaseException, secret: str | None = None) -> str:
    detail = oc_usage_api._safe_error(error)
    if secret and secret in detail:
        return type(error).__name__
    return detail


def _read_openrouter_min_usd(config_path: str | Path | None = None) -> float:
    """Read `openrouter_min_remaining_usd` from `scripts/.oc_config.json` (fail-closed, zero default/env)."""
    path = DEFAULT_OC_CONFIG_PATH if config_path is None else Path(config_path)
    details = {"config_path": str(path), "key": "openrouter_min_remaining_usd"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise StateRefused(
            "openrouter_config_missing",
            f"config file {path} does not exist for openrouter_min_remaining_usd",
            details=details,
        ) from None
    except (OSError, ValueError) as exc:
        raise StateRefused(
            "openrouter_config_missing",
            f"config file {path} could not be read for openrouter_min_remaining_usd: {exc}",
            details=details,
        ) from None
    if not isinstance(raw, dict) or "openrouter_min_remaining_usd" not in raw:
        raise StateRefused(
            "openrouter_config_missing",
            f"openrouter_min_remaining_usd is missing from {path}; no code default is permitted",
            details=details,
        )
    min_usd = _finite_number(raw["openrouter_min_remaining_usd"])
    if min_usd is None or min_usd < 0.0:
        raise StateRefused(
            "openrouter_config_missing",
            f"openrouter_min_remaining_usd in {path} must be a finite non-negative number, "
            f"got {raw['openrouter_min_remaining_usd']!r}",
            details=details,
        )
    return min_usd


# @beacon[
#   id=engine.alloc.fillers@read_openrouter_preflight,
#   slice_labels=opc-allocator,opc-engine,opc-provider-billing,
#   kind=ast,
#   comment=Uncached outside-SQLite OpenRouter start-act preflight (Desk D-368, Design §3.10.1): loads OpenCode's saved OpenRouter API key into memory via active_api_key, reads /api/v1/key and /api/v1/credits directly via oc_usage_openrouter._read_endpoints, and returns a secret-free bundle without cache, flock, backoff, or wake.,
# ]
def read_openrouter_preflight(
    *,
    credential_id: str | None = None,
    fetch: Callable[[str, dict[str, str]], Any] | None = None,
    credential_get: Callable[..., Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Read OpenRouter `/api/v1/key` and `/api/v1/credits` directly outside SQLite, never caching or leaking keys."""
    ts = time.time() if now is None else float(now)
    try:
        api_key, _account = oc_usage_api.active_api_key(
            "openrouter",
            credential_id=credential_id,
            get=credential_get,
        )
    except Exception as error:  # noqa: BLE001 - publish only secret-free error detail
        return {
            "ok": False,
            "key_error": _scrub_error_detail(error),
            "key": None,
            "credits": None,
            "credits_error": None,
            "read_at": ts,
        }

    eff_fetch: Callable[[str, dict[str, str]], Any] = _http_json_get if fetch is None else fetch

    try:
        raw = oc_usage_openrouter._read_endpoints(
            eff_fetch,
            oc_usage_openrouter._headers(api_key),
        )
    except Exception as error:  # noqa: BLE001 - publish only secret-free error detail
        return {
            "ok": False,
            "key_error": _scrub_error_detail(error, api_key),
            "key": None,
            "credits": None,
            "credits_error": None,
            "read_at": ts,
        }

    credits_error = raw.get("credits_error")
    if isinstance(credits_error, Mapping):
        ce = dict(credits_error)
        if isinstance(ce.get("detail"), str) and api_key and api_key in ce["detail"]:
            ce["detail"] = "credits read failed"
        credits_error = ce

    return {
        "ok": True,
        "key_error": None,
        "key": raw.get("key"),
        "credits": raw.get("credits"),
        "credits_error": credits_error,
        "read_at": ts,
    }


# @beacon[
#   id=engine.alloc.fillers@evaluate_openrouter_admission,
#   slice_labels=opc-allocator,opc-engine,opc-provider-billing,
#   kind=ast,
#   comment=Pure in-transaction 5-step fail-closed OpenRouter start-act admission gate (Desk D-368, Design §3.10.1): enforces openrouter_config_missing, openrouter_balance_not_known, openrouter_credits_not_known, openrouter_key_limit_not_known, and openrouter_below_minimum over preflight answers with zero network I/O and zero stored balances.,
# ]
def evaluate_openrouter_admission(
    openrouter_preflight: Mapping[str, Any] | None,
    *,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate Desk D-368's 5-step fail-closed OpenRouter start-act admission over preflight answers."""
    # Step 1: configured threshold (no code default, no env override).
    min_usd = _read_openrouter_min_usd(config_path)

    # Step 2: /api/v1/key answer and data object.
    if not isinstance(openrouter_preflight, Mapping):
        raise StateRefused(
            "openrouter_balance_not_known",
            "OpenRouter start-act preflight reading is missing",
        )
    if openrouter_preflight.get("ok") is False or openrouter_preflight.get("key_error"):
        detail = openrouter_preflight.get("key_error") or "key read failed"
        raise StateRefused(
            "openrouter_balance_not_known",
            f"OpenRouter /key read failed: {detail}",
            details={"key_error": detail},
        )
    key_body = openrouter_preflight.get("key")
    key_data = key_body.get("data") if isinstance(key_body, Mapping) else None
    if not isinstance(key_data, Mapping):
        raise StateRefused(
            "openrouter_balance_not_known",
            "OpenRouter /key answer carried no data object",
        )

    # Step 3: /api/v1/credits answer (HTTP 403 or any failure always refuses, even on a capped key).
    credits_error = openrouter_preflight.get("credits_error")
    if credits_error:
        raise StateRefused(
            "openrouter_credits_not_known",
            f"OpenRouter /credits read failed: {credits_error}",
            details={"credits_error": dict(credits_error) if isinstance(credits_error, Mapping) else credits_error},
        )
    credits_body = openrouter_preflight.get("credits")
    credits_data = credits_body.get("data") if isinstance(credits_body, Mapping) else None
    if not isinstance(credits_data, Mapping):
        raise StateRefused(
            "openrouter_credits_not_known",
            "OpenRouter /credits answer carried no data object",
        )
    total_credits = _finite_number(credits_data.get("total_credits"))
    total_usage = _finite_number(credits_data.get("total_usage"))
    if total_credits is None or total_usage is None:
        raise StateRefused(
            "openrouter_credits_not_known",
            "OpenRouter /credits answer missing finite non-boolean total_credits or total_usage",
        )

    # Step 4: capped key requires finite non-boolean limit and limit_remaining.
    raw_limit = key_data.get("limit")
    key_limit_remaining: float | None = None
    if raw_limit is not None:
        limit_val = _finite_number(raw_limit)
        limit_rem = _finite_number(key_data.get("limit_remaining"))
        if limit_val is None or limit_rem is None:
            raise StateRefused(
                "openrouter_key_limit_not_known",
                "OpenRouter capped key carries missing or invalid limit / limit_remaining",
            )
        key_limit_remaining = limit_rem

    # Step 5: prepaid remaining and (when capped) key limit_remaining must both meet min_usd.
    prepaid_remaining = total_credits - total_usage
    if prepaid_remaining < min_usd or (
        key_limit_remaining is not None and key_limit_remaining < min_usd
    ):
        parts = [f"prepaid_remaining_usd={prepaid_remaining:.4f}"]
        if key_limit_remaining is not None:
            parts.append(f"key_limit_remaining_usd={key_limit_remaining:.4f}")
        parts.append(f"openrouter_min_remaining_usd={min_usd:.4f}")
        raise StateRefused(
            "openrouter_below_minimum",
            f"OpenRouter remaining balance below minimum ({', '.join(parts)})",
            details={
                "prepaid_remaining_usd": prepaid_remaining,
                "key_limit_remaining_usd": key_limit_remaining,
                "openrouter_min_remaining_usd": min_usd,
            },
        )

    return {
        "admitted": True,
        "openrouter_min_remaining_usd": min_usd,
        "prepaid_remaining_usd": prepaid_remaining,
        "key_limit_remaining_usd": key_limit_remaining,
    }


# @beacon[
#   id=engine.alloc.fillers@validate_after_refusal_error,
#   slice_labels=opc-allocator,opc-engine,opc-provider-billing,
#   kind=ast,
#   comment=Design §3.10.2 --after-refusal typed provider refusal validator: admits only AFTER_REFUSAL_TYPED_ERROR_TYPES, provider.* HTTP 402/429, or provider.* HTTP 400 whose response body yields a non-null code from allocator_providers.extract_structured_refusal_code; refuses all other inputs with after_refusal_not_confirmed.,
# ]
def validate_after_refusal_error(
    error: Mapping[str, Any] | None,
    *,
    call_provider: str | None,
    pool: str | None,
    path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate an OpenCode assistant error for `--after-refusal <S>` per Design §3.10.2."""
    norm_pool = pool.strip() if isinstance(pool, str) and pool.strip() else None
    if norm_pool is None:
        raise StateRefused(
            "after_refusal_not_confirmed",
            "after_refusal_not_confirmed: error_type=None status=None code=none (missing pool)",
            details={"pool": None, "error_type": None, "status": None, "provider_code": None},
        )
    if not isinstance(error, Mapping):
        raise StateRefused(
            "after_refusal_not_confirmed",
            "after_refusal_not_confirmed: error_type=None status=None code=none",
            details={"pool": norm_pool, "error_type": None, "status": None, "provider_code": None},
        )

    raw_type = error.get("type")
    err_type = raw_type.strip() if isinstance(raw_type, str) and raw_type.strip() else None
    raw_status = error.get("status")
    status = raw_status if type(raw_status) is int else None
    resp = error.get("response")
    resp_body = resp.get("body") if isinstance(resp, Mapping) else None

    code: str | None = None
    if isinstance(resp_body, str) and isinstance(call_provider, str) and call_provider.strip():
        try:
            code = allocator_providers.extract_structured_refusal_code(
                resp_body,
                call_provider=call_provider,
                path=path,
            )
        except allocator_providers.ProviderDataError as exc:
            raise StateRefused("provider_data_unreadable", str(exc)) from None

    is_typed = err_type in AFTER_REFUSAL_TYPED_ERROR_TYPES
    is_provider_err = err_type is not None and err_type.startswith("provider.")
    is_http_refusal = is_provider_err and status in (402, 429)
    is_structured_400 = is_provider_err and status == 400 and code is not None

    if is_typed or is_http_refusal or is_structured_400:
        return {
            "refused_pool": norm_pool,
            "refused_error_type": err_type,
            "refused_status": status,
            "refused_provider_code": code,
        }

    raise StateRefused(
        "after_refusal_not_confirmed",
        f"after_refusal_not_confirmed: error_type={err_type!r} status={status!r} code={code or 'none'}",
        details={
            "pool": norm_pool,
            "error_type": err_type,
            "status": status,
            "provider_code": code,
        },
    )


def _resolve_opencode_pool(
    *,
    requested_model: str | None,
    args: Mapping[str, Any],
    pre: Mapping[str, Any],
    provider_path: str | Path | None,
) -> str | None:
    try:
        declared = allocator_providers.pool_for_model(requested_model, path=provider_path)
    except allocator_providers.ProviderDataError as exc:
        raise StateRefused("provider_data_unreadable", str(exc)) from None

    supplied = pre.get("pool") if pre.get("pool") is not None else args.get("pool")
    if supplied is not None:
        if not isinstance(supplied, str) or not supplied.strip() or supplied != supplied.strip():
            raise StateRefused(
                "invalid_argument",
                f"pool must be a trimmed non-empty string, got {supplied!r}",
            )
        if declared is not None and supplied != declared:
            raise StateRefused(
                "invalid_argument",
                f"supplied pool {supplied!r} does not match declared pool {declared!r} for {requested_model!r}",
            )
        return supplied
    return declared


def _serialize_pool_read(
    *,
    args: Mapping[str, Any],
    pre: Mapping[str, Any],
) -> str | None:
    raw = pre.get("pool_read") if "pool_read" in pre else args.get("pool_read")
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        try:
            return json.dumps(dict(raw), sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise StateRefused(
                "invalid_argument",
                f"pool_read must be a JSON-serializable finite object: {exc}",
            ) from None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise StateRefused(
                "invalid_argument",
                f"pool_read string must be valid JSON: {exc}",
            ) from None
        if not isinstance(parsed, dict):
            raise StateRefused(
                "invalid_argument",
                "pool_read JSON string must decode to an object",
            )
        try:
            return json.dumps(parsed, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise StateRefused(
                "invalid_argument",
                f"pool_read JSON object must contain only finite values: {exc}",
            ) from None
    raise StateRefused(
        "invalid_argument",
        f"pool_read must be a mapping or JSON object string, got {type(raw).__name__}",
    )


# @beacon[
#   id=engine.alloc.fillers@build_f3_fillers,
#   slice_labels=opc-allocator,opc-engine,opc-seat-lifecycle,
#   kind=ast,
#   comment=F3 CoreExtensions filler factory binding X1 (H2 Neon start/resume gate via engine.neon_gate.require_open, Desk D-368 fail-closed OpenRouter check, Kimi R17 active-session count through Room.active_sessions on start and pre_effect, and immutable OpenCode birth sessions.{pool,pool_read} recording with zero alloc table writes) and X7 (direct atomic delegation to Allocator.on_program_sealed). The Kimi pool_start_gate counts Room.active_sessions(engine='opencode', pool) and also gates an OpenCode resume-from-parked on the stored birth pool, never rewriting pool/pool_read.,
# ]
def _check_pool_start_gate(tx: Any, pool: str, *, provider_path: str | Path | None) -> None:
    """Kimi R17 pool_start_gate over Room.active_sessions(engine='opencode', pool) (a parked row holds no slot)."""
    try:
        limit = allocator_providers.pool_start_gate(pool, path=provider_path)
    except allocator_providers.ProviderDataError as exc:
        raise StateRefused("pool_start_gate_unreadable", str(exc)) from None
    if limit is None:
        return None
    ans = Room.over(tx.store).active_sessions(engine="opencode", pool=pool, tx=tx, live=False)
    if not ans["ok"]:
        raise StateRefused(str(ans["code"]), str(ans["message"]))
    ids = sorted(str(r["id"]) for r in ans["items"])
    if len(ids) >= limit:
        raise StateRefused(
            "pool_at_limit",
            f"pool {pool!r} has reached concurrency limit {limit}: "
            f"{len(ids)} active session(s) ({', '.join(ids)})",
            details={
                "pool": pool,
                "limit": limit,
                "count": len(ids),
                "sessions": ids,
            },
        )
    return None


def _parked_opencode_pool(tx: Any, session: str | None) -> tuple[bool, str | None]:
    """(parked, stored birth pool) of the resume target, read from the stored row through Room."""
    if session is None:
        return False, None
    ans = Room.over(tx.store).session(session, tx=tx, live=False)
    if not ans["ok"]:
        raise StateRefused(str(ans["code"]), str(ans["message"]))
    data = ans["data"]
    return data["parked_reason"] is not None, data["pool"]


def build_f3_fillers(ctx: BoundFillerContext) -> dict[str, Callable[..., Any]]:
    """Build F3's bound `X1` and `X7` extension fillers."""
    _ = ctx

    def x1_f3(
        tx: Any,
        *,
        phase: str,
        mode: str,
        engine: str,
        role: str,
        session: str | None = None,
        generation: int | None = None,
        model: str | None = None,
        requested_model: str | None = None,
        requested_ladder: str | None = None,
        requested_rung: int | None = None,
        parent: str | None = None,
        program: str | None = None,
        seat: str | None = None,
        caller: str | None = None,
        start_args: Mapping[str, Any] | None = None,
        native_source: str | None = None,
        preflight: Mapping[str, Any] | None = None,
        start_key: str | None = None,
        now: float | None = None,
    ) -> None:
        _ = (
            role,
            generation,
            model,
            requested_ladder,
            requested_rung,
            parent,
            program,
            seat,
            caller,
            native_source,
            start_key,
            now,
        )
        args = dict(start_args) if isinstance(start_args, Mapping) else {}
        pre = dict(preflight) if isinstance(preflight, Mapping) else {}
        config_path = pre.get("config_path") or args.get("config_path")
        provider_path = pre.get("provider_data_path") or args.get("provider_data_path")

        if phase == "gate":
            if engine == "antigravity" and mode in ("start", "resume"):
                neon_gate_store.require_open(tx.store, tx=tx)
                return None

            if engine == "opencode" and mode in ("start", "pre_effect"):
                pool = _resolve_opencode_pool(
                    requested_model=requested_model,
                    args=args,
                    pre=pre,
                    provider_path=provider_path,
                )
                # Validate pool_read before row insert so malformed payloads refuse cleanly in gate.
                _serialize_pool_read(args=args, pre=pre)

                is_openrouter = pool == "openrouter"
                if not is_openrouter and requested_model is not None:
                    try:
                        is_openrouter = allocator_providers.is_openrouter_cash_model(
                            requested_model,
                            path=provider_path,
                        )
                    except allocator_providers.ProviderDataError as exc:
                        raise StateRefused("provider_data_unreadable", str(exc)) from None
                if is_openrouter:
                    evaluate_openrouter_admission(
                        pre.get("openrouter"),
                        config_path=config_path,
                    )

                if pool is not None:
                    _check_pool_start_gate(tx, pool, provider_path=provider_path)
                return None

            if engine == "opencode" and mode == "resume":
                # Resume-from-parked re-checks the stored birth pool's gate (never rewriting pool/pool_read);
                # an ordinary resume of an unparked row already holds its slot.
                parked, stored_pool = _parked_opencode_pool(tx, session)
                if parked and stored_pool is not None:
                    _check_pool_start_gate(tx, stored_pool, provider_path=provider_path)
                return None

            return None

        if phase == "record":
            # Birth-only immutable OpenCode columns; pre_effect passes session=None and resume never rewrites birth pool.
            if mode == "start" and engine == "opencode" and session is not None:
                pool = _resolve_opencode_pool(
                    requested_model=requested_model,
                    args=args,
                    pre=pre,
                    provider_path=provider_path,
                )
                pool_read_json = _serialize_pool_read(args=args, pre=pre)
                if pool is not None or pool_read_json is not None:
                    tx.execute(
                        "UPDATE sessions SET pool = ?, pool_read = ? WHERE id = ?",
                        (pool, pool_read_json, session),
                    )
            return None

        raise StateRefused("invalid_argument", f"unknown F3 X1 phase {phase!r}")

    def x7_f3(
        tx: Any,
        *,
        program: str,
        caller: str,
        door: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        del door
        return Allocator.on_program_sealed(tx, program, caller, now=now)

    return {
        "X1": x1_f3,
        "X7": x7_f3,
    }


__all__ = [
    "AFTER_REFUSAL_TYPED_ERROR_TYPES",
    "DEFAULT_OC_CONFIG_PATH",
    "build_f3_fillers",
    "evaluate_openrouter_admission",
    "read_openrouter_preflight",
    "validate_after_refusal_error",
]
