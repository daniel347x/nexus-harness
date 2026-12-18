"""Read Grok's subscription pool directly at the act, plus R19 explicit token refresh.

Public OpenCode integration metadata selects the active xAI OAuth connection (or an
explicit credential id); the secret-bearing credential list stays in memory only.
``grok_usage`` makes one direct read-only billing GET with zero cache, flock, backoff,
or wake.

OpenCode alone refreshes its xAI OAuth token, on its next Grok call. ``refresh`` (R19,
``oc.sh usage --provider grok --renew``) is the one explicit operator act that
dispatches a single rowed OpenCode worker session via ``oc_seat.dispatch_two_tx``
(``close_on_done=0``, fail-closed ``check_in_s`` lookup from ``config/seat_roles.toml``)
and immediately reads the live Grok billing meter at the act. Never called on a read
or timer.
"""
from __future__ import annotations

import math
import time
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4

import oc_usage_api as api

GROK_USAGE_URL = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"
REJECTED = "Grok subscription access token rejected"
INACTIVE_NOTE = "xAI's active credential is not this subscription (the metered API key?)"
RENEW_HINT = "run `oc.sh usage --provider grok --renew` to dispatch one Grok turn through OpenCode"
REFRESH_LAUNCHER = "oc_usage_grok.refresh"
REFRESH_MODEL = "xai/grok-4.7#low"
REFRESH_PROMPT = "Reply with the single word: ok."
SEAT_ROLES_PATH = Path(__file__).resolve().parent.parent / "config" / "seat_roles.toml"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, OverflowError):
        return None


def _epoch(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.timestamp() if stamp.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


# @beacon[
#   id=oc-usage-grok@parse_grok,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Project the Grok CLI billing config into one coarse weekly window; values over 100 clamp to an exhausted 100/0 with a note, unknown stays null, and prepaid credit never becomes subscription overage.,
# ]
def parse_grok(body: Any) -> dict:
    """Normalize the coarse weekly meter; missing or invalid numbers stay unknown."""
    config = body.get("config") if isinstance(body, dict) else None
    if not isinstance(config, dict):
        raise api.ProviderError("Grok billing endpoint returned no config object")
    period = config.get("currentPeriod")
    period = period if isinstance(period, dict) else {}
    start = _epoch(config.get("billingPeriodStart"))
    end = _epoch(config.get("billingPeriodEnd"))
    if start is None:
        start = _epoch(period.get("start"))
    if end is None:
        end = _epoch(period.get("end"))
    raw_percent = _number(config.get("creditUsagePercent"))
    percent = (100 if raw_percent is not None and raw_percent > 100 else
               math.ceil(raw_percent) if raw_percent is not None and 0 <= raw_percent <= 100 else None)
    products = config.get("productUsage")
    product_usage = []
    for row in products if isinstance(products, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("product"), str):
            continue
        usage = _number(row.get("usagePercent"))
        product_usage.append({"product": row["product"],
                              "usage_percent": round(usage, 2) if usage is not None else None})
    prepaid = config.get("prepaidBalance")
    unified = config.get("isUnifiedBillingUser")
    top_up = config.get("topUpMethod")
    notes = ["account-wide weekly pool; whole points, rounded up"]
    if raw_percent is not None and raw_percent > 100:
        notes.append("provider reports over 100%; pool exhausted")
    if percent is None:
        notes.append("weekly usage percentage is not reported or is invalid; it is unknown, not zero")
    if end is None:
        notes.append("billing period end is not reported; reset is unknown")
    return {
        "windows": [{
            "id": "weekly", "label": "weekly pool", "kind": "weekly", "seconds": 604800,
            "unit": "percent", "used": percent, "limit": 100,
            "remaining": 100 - percent if percent is not None else None,
            "percent_used": percent, "percent_resolution": 1, "resets_at": end,
            "reset_semantics": "timestamp" if end is not None else "unknown",
            "scope": "account", "model": None,
        }],
        "balances": [],
        "provider_data": {
            "product_usage": product_usage,
            "unified_billing": unified if isinstance(unified, bool) else None,
            "period_start": start, "period_end": end,
            "prepaid_balance_usd": _number(prepaid.get("val")) if isinstance(prepaid, dict) else None,
            "top_up_method": top_up if isinstance(top_up, str) else None,
            "token_expires_at": None,
        },
        "notes": notes,
    }


def _credential_data(route: str, get: Callable[..., Any] | None) -> Any:
    try:
        return (get or api._credential_get)(route)
    except Exception as error:
        kind = "integration" if route == "/api/integration" else "credential"
        raise api.ProviderError(f"OpenCode {kind} read failed ({api._error_name(error)})") from None


def _subscription_account(credential_id: str | None, get: Callable[..., Any] | None,
                          label: str | None = None) -> dict:
    integrations = _credential_data("/api/integration", get)
    integration = next((row for row in integrations if isinstance(row, dict) and row.get("id") == "xai"), None) \
        if isinstance(integrations, list) else None
    connections = integration.get("connections") if isinstance(integration, dict) else None
    connections = connections if isinstance(connections, list) else []
    saved = [row for row in connections if isinstance(row, dict) and row.get("type") == "credential"
             and isinstance(row.get("id"), str) and row["id"]]
    active = connections[0] if connections and isinstance(connections[0], dict) else {}
    oauth = [row for row in saved if row.get("method") == "oauth"]
    if credential_id is not None:
        selected = next((row for row in oauth if row["id"] == credential_id), None)
    elif active in oauth:
        selected = active
    elif len(oauth) == 1:
        selected = oauth[0]
    elif len(oauth) > 1:
        raise api.AuthNeededError("xAI has several inactive OAuth credentials; choose the subscription by credential_id")
    else:
        selected = None
    if selected is None:
        raise api.AuthNeededError("the requested xAI subscription OAuth credential is not saved in OpenCode")
    is_active = selected["id"] == active.get("id") if active.get("type") in ("credential", "env") else None
    return api._account(label=label, identity=selected["id"], active=is_active,
                        binding="saved xAI OAuth (subscription)")


def _oauth_access(account: dict, get: Callable[..., Any] | None) -> tuple[str, float | None]:
    rows = _credential_data("/api/credential", get)
    matches = [row for row in rows if isinstance(row, dict) and row.get("integrationID") == "xai"
               and row.get("id") == account["identity"]] if isinstance(rows, list) else []
    value = matches[0].get("value") if len(matches) == 1 else None
    if not isinstance(value, dict) or value.get("type") != "oauth" or not isinstance(value.get("access"), str) or not value["access"]:
        raise api.AuthNeededError("the saved xAI subscription OAuth credential has no usable access token")
    expires_ms = _number(value.get("expires"))
    return value["access"], expires_ms / 1000 if expires_ms is not None else None


def _decorate(reading: dict, expires: float | None) -> dict:
    reading["provider_data"]["token_expires_at"] = expires
    if reading["account"].get("active") is False:
        reading["notes"].append(INACTIVE_NOTE)
    return reading


# @beacon[
#   id=oc-usage-grok@grok_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Direct stateless read of the Grok CLI billing endpoint using the active or explicitly named xAI subscription OAuth token in memory; zero cache, flock, backoff, read-time wake, or hardcoded local read deadline; expired or rejected tokens return auth_needed naming oc.sh usage --provider grok --renew.,
# ]
def grok_usage(*, credential_id: str | None = None, fetch: Callable[[str, dict], Any] | None = None,
               now: float | None = None, credential_get: Callable[..., Any] | None = None,
               account: str | None = None) -> dict:
    """Perform one direct uncached Grok billing read in memory; never rotates or wakes."""
    spec = api.PROVIDERS["grok"]
    fixed_now = now is not None
    current = time.time() if now is None else now
    public_account = api._account(label=account, identity=credential_id)
    expires: float | None = None
    try:
        public_account = _subscription_account(credential_id, credential_get, label=account)
        token, expires = _oauth_access(public_account, credential_get)
        if expires is not None and expires <= current:
            raise api.AuthNeededError(f"Grok subscription access token expired; {RENEW_HINT}")
        if fetch is None:
            fetch = api.http_json
        try:
            body = fetch(spec["url"], spec["headers"](token))
        except api.UsageHTTPError as error:
            if error.status in (401, 403):
                raise api.AuthNeededError(f"{REJECTED} (HTTP {error.status}); {RENEW_HINT}") from None
            raise
        parsed = parse_grok(body)
        observed_at = current if fixed_now else time.time()
        return _decorate(api._success(spec, public_account, parsed, observed_at), expires)
    except Exception as error:  # noqa: BLE001 - secret-free failure reading
        observed_at = current if fixed_now else time.time()
        error_status = (error.status if isinstance(error, api.UsageHTTPError)
                        and isinstance(error.status, int) and not isinstance(error.status, bool) else None)
        status = "auth_needed" if isinstance(error, api.AuthNeededError) or error_status in (401, 403) else "not_known"
        reading = api._base_reading(spec, public_account, api._safe_error(error),
                                    status=status, error_status=error_status, observed_at=observed_at)
        return _decorate(reading, expires)


def _refresh_check_in_s(seat_roles_path: Path | None = None) -> int:
    """Read check_in_s strictly for 'oc_usage_grok.refresh' in config/seat_roles.toml; zero default."""
    target = SEAT_ROLES_PATH if seat_roles_path is None else Path(seat_roles_path)
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise api.ProviderError(
            f"grok_refresh_check_in_s_not_configured: cannot read {target} ({type(error).__name__})"
        ) from None
    table = data.get("check_in_s") if isinstance(data, dict) else None
    raw = table.get(REFRESH_LAUNCHER) if isinstance(table, dict) else None
    if type(raw) is not int or raw <= 0:
        raise api.ProviderError(
            f'grok_refresh_check_in_s_not_configured: declare [check_in_s]."{REFRESH_LAUNCHER}" '
            f"as a positive integer in {target}"
        )
    return raw


# @beacon[
#   id=oc-usage-grok@refresh,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=R19 explicit Grok refresh act (oc.sh usage --provider grok --renew): reads check_in_s strictly for oc_usage_grok.refresh from config/seat_roles.toml (fail-closed, zero default), dispatches ONE rowed OpenCode worker session (row='MGR_TOOL') via oc_seat.dispatch_two_tx threading check_in_s into Tx 1 start_args["until"] (close_on_done=0, no_wait=True) without polling or scraping outcome, then reads grok_usage directly at the act.,
# ]
def refresh(
    *,
    model: str = REFRESH_MODEL,
    store: Any = None,
    room: Any = None,
    seat_roles_path: Path | None = None,
    credential_id: str | None = None,
    fetch: Callable[[str, dict], Any] | None = None,
    credential_get: Callable[..., Any] | None = None,
    dispatch: Callable[..., Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict:
    """Explicit R19 refresh: dispatch one rowed Grok worker turn via dispatch_two_tx, then read grok_usage."""
    check_in_s = _refresh_check_in_s(seat_roles_path)
    if not isinstance(model, str) or not model.strip():
        raise api.ProviderError("grok_refresh_model_invalid: explicit Grok model is required")

    owned_store = None
    active_store = store
    active_room = room
    try:
        if dispatch is None:
            import oc_seat
            if active_store is None:
                from engine.store import Store
                owned_store = Store.open()
                active_store = owned_store
            if active_room is None:
                from engine.room import Room
                active_room = Room(active_store)
            dispatcher = oc_seat.dispatch_two_tx
        else:
            dispatcher = dispatch

        dispatched = dispatcher(
            store=active_store,
            room=active_room,
            engine="opencode",
            role="worker",
            program=None,
            socket=None,
            model=model,
            requested_model=model,
            title="grok-refresh · explicit token refresh",
            row="MGR_TOOL",
            body=REFRESH_PROMPT,
            m1_key=f"grok-refresh:{uuid4().hex}",
            close_on_done=0,
            no_wait=True,
            check_in_s=check_in_s,
            dispatch_args={"launcher": REFRESH_LAUNCHER, "check_in_s": check_in_s},
            env=env,
            now=now,
        )
    finally:
        if owned_store is not None:
            owned_store.close()

    reading = grok_usage(
        credential_id=credential_id,
        fetch=fetch,
        now=now,
        credential_get=credential_get,
    )
    return {
        "ok": bool(reading.get("ok")),
        "dispatched_session": dispatched.get("session") if isinstance(dispatched, dict) else None,
        "m1_id": dispatched.get("message_id") if isinstance(dispatched, dict) else None,
        "model": model,
        "check_in_s": check_in_s,
        "reading": reading,
    }


# @beacon[
#   id=oc-usage-grok@render_grok,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render Grok's live account-wide weekly percentage and reset with its label/identity header and overage-off hard-stop fact; auth and network failures remain explicit.,
# ]
def render_grok(reading: dict) -> list[str]:
    title = "🛸 Grok subscription" + api.account_suffix(reading)
    if not reading.get("ok"):
        lines = [f"{title}: {reading.get('status') or 'not_known'}: {reading.get('error')}"]
        lines.extend(f"   note: {note}" for note in reading.get("notes") or [])
    else:
        account = reading.get("account") or {}
        lines = [title, *api.source_lines(reading),
                 f"   account: {api.account_label(account)} — {account.get('binding') or 'binding unknown'}"]
        for window in reading.get("windows") or []:
            reset = window.get("resets_at")
            reset_text = ("resets " + api.when(reset)) if reset is not None else "reset unknown"
            lines.append(f"   weekly pool     {api.fmt_percent(window.get('percent_used'))} used · "
                         f"{api.fmt_percent(window.get('remaining'))} left · {reset_text}")
    lines.append("   at 100% Grok refuses (overage off)")
    return lines


api.register_provider({
    "id": "grok",
    "url": GROK_USAGE_URL,
    "read": grok_usage,
    "headers": lambda token: {"Authorization": f"Bearer {token}", "X-XAI-Token-Auth": "xai-grok-cli",
                              "Accept": "application/json", "User-Agent": USER_AGENT},
    "parse": parse_grok,
    "render": render_grok,
    "source": "cli-chat-proxy.grok.com/v1/billing · OpenCode xAI subscription OAuth",
})
