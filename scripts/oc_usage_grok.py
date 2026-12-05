"""Read Grok's subscription pool through the Grok CLI billing endpoint.

This supersedes the scratch ``grok-sub/grok_check.py billing`` reader. Public
OpenCode integration metadata selects the active xAI OAuth connection, or an
explicit credential id; the secret-bearing credential list stays in memory.
The reading itself is one read-only billing GET.

OpenCode alone refreshes its OAuth token, on its next Grok call. The meter's
declared wake (``oc_usage_wake``) makes that call when the token has lapsed or
lapses within OpenCode's five-minute refresh margin: one tiny prompt through
OpenCode on the active subscription, in a throwaway session deleted afterwards.
This module never rotates the token, writes or activates a credential itself:
OpenCode owns the refresh token, and a rotation behind its back could log it out.

The account-wide weekly percentage is coarse (whole points, rounded up), not
an API-dollar balance. At 100% Grok refuses: Dan has disabled overage.
"""
from __future__ import annotations

import math
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import oc_usage_api as api

GROK_USAGE_URL = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"
REFRESH_NOTE = "OpenCode renews it on its next Grok call, which the meter wake makes"
REJECTED = "Grok subscription access token rejected"
INACTIVE_NOTE = "xAI's active credential is not this subscription (the metered API key?)"
RENEW_MARGIN = 300        # OpenCode refreshes an OAuth token within five minutes of expiry (Credential.expiring)
WAKE_MODEL = "xai/grok-4.7#low"
WAKE_PROMPT = "Reply with the single word: ok."
WAKE_TITLE = "meter wake · grok (deleted after one call)"
WAKE_TIMEOUT = 150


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
        return (get or api._credential_get)(route, timeout=api.API_TIMEOUT)
    except Exception as error:
        kind = "integration" if route == "/api/integration" else "credential"
        raise api.ProviderError(f"OpenCode {kind} read failed ({api._error_name(error)})") from None


def _subscription_account(credential_id: str | None, get: Callable[..., Any] | None) -> dict:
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
        # The sole subscription is still readable while the metered key is active.
        selected = oauth[0]
    elif len(oauth) > 1:
        raise api.AuthNeededError("xAI has several inactive OAuth credentials; choose the subscription by credential_id")
    else:
        selected = None
    if selected is None:
        raise api.AuthNeededError("the requested xAI subscription OAuth credential is not saved in OpenCode")
    is_active = selected["id"] == active.get("id") if active.get("type") in ("credential", "env") else None
    return api._account(identity=selected["id"], active=is_active, binding="saved xAI OAuth (subscription)")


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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read the active or explicitly named xAI subscription OAuth in memory and reuse the shared identity-keyed quota cache and 429 backoff for one billing GET; expired or rejected tokens yield auth-needed or stale with the renewal note and the token expiry, which the readers hand to the meter wake (wake_due); this reader itself never refreshes, activates or calls a model.,
# ]
def grok_usage(*, credential_id: str | None = None, fetch: Callable[[str, dict], Any] | None = None,
               now: float | None = None, cache_dir: Any = api._CACHE_DEFAULT,
               credential_get: Callable[..., Any] | None = None, account: str | None = None,
               force: bool = False) -> dict:
    """One subscription reading; OAuth selection is separate from the API-key path."""
    spec = api.PROVIDERS["grok"]
    public_account = api._account(identity=credential_id)
    expires = None
    current = time.time() if now is None else now
    path = identity = None
    if account not in (None, "main"):
        return api._base_reading(spec, api._account(label=account, active=False),
                                 f"no Grok account labelled {account!r} is enrolled in this reader")
    try:
        public_account = _subscription_account(credential_id, credential_get)
        identity = api._identity(spec, public_account)
        directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
        path = api._cache_file(directory, spec, identity)
        token, expires = _oauth_access(public_account, credential_get)
        if expires is not None and expires <= current:
            raise api.AuthNeededError(f"Grok subscription access token expired; {REFRESH_NOTE}")
        if fetch is None:
            from oc_usage import http_json
            fetch = lambda url, headers: http_json(url, headers, timeout=api.API_TIMEOUT)

        def parse(body: Any) -> dict:
            parsed = parse_grok(body)
            parsed["provider_data"]["token_expires_at"] = expires
            return parsed

        rejected = False

        def billing(url: str, headers: dict) -> Any:
            nonlocal rejected
            from oc_usage import UsageHTTPError
            try:
                return fetch(url, headers)
            except UsageHTTPError as error:
                if error.status == 401:
                    rejected = True
                    raise api.AuthNeededError(f"{REJECTED} (HTTP 401); {REFRESH_NOTE}") from None
                raise

        with api._locked(path):
            reading = api._read_locked({**spec, "parse": parse}, public_account, token, identity,
                                       path, billing, current, now is not None, force)
            if rejected:
                reading["status"] = "auth_needed"
                state = api._read_state(path, identity)
                state["latest"] = reading
                try:
                    api._save(path, state)
                except Exception:
                    pass
        return _decorate(reading, expires)
    except Exception as error:
        current = time.time() if now is None else now
        good = None
        if path is not None and identity is not None:
            good = api._read_state(path, identity).get("last_good")
        elif credential_id:
            identity = api._identity(spec, public_account)
            directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
            good = api._read_state(api._cache_file(directory, spec, identity), identity).get("last_good")
        status = "stale" if good else "auth_needed" if isinstance(error, api.AuthNeededError) else "unavailable"
        return _decorate(api._cached(good, spec, public_account, current, api._safe_error(error), status=status), expires)


def wake_due(reading: dict, now: float) -> str | None:
    """Why this reading needs a wake, or None: the subscription OAuth has lapsed, was rejected (status ``auth_needed``),
    or lapses inside OpenCode's own refresh margin. Only the ACTIVE xAI credential is renewed by a call, so an inactive
    subscription (the metered key active) or an unreadable OpenCode is never woken: it stays STALE with its reason."""
    account = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    if account.get("active") is not True or reading.get("status") == "rate_limited":
        return None
    expires = (reading.get("provider_data") or {}).get("token_expires_at")
    if isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires <= now + RENEW_MARGIN:
        return "Grok OAuth token expired" if expires <= now else "Grok OAuth token expires within 5 minutes"
    if reading.get("status") == "auth_needed":
        return "Grok OAuth token rejected"
    return None


def _call_problem(client: Any, sid: str) -> str | None:
    """The wake call's own failure, if its assistant message carries one: status and kind only, never a body."""
    try:
        for message in client.oc_recent_messages(sid, 5):
            text = client.msg_error(message) if isinstance(message, dict) else ""
            if text:
                head = re.sub(r"\s+", " ", text.split(":", 1)[0]).strip()[:120]
                return f"the wake call failed: {head or 'error'}"
    except Exception:  # noqa: BLE001 - the token check below decides the outcome
        return None
    return None


# @beacon[
#   id=oc-usage-grok@wake_run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Grok's meter wake: one tiny prompt through OpenCode on the active xAI subscription (a throwaway session, always deleted) so OpenCode renews its own OAuth on the way; success is a saved token valid past OpenCode's refresh margin, reported as renewed or as already current. Never a refresh-token grant or credential write here: OpenCode owns the refresh token and a rotation behind its back could log it out.,
# ]
def wake_run(target: dict, *, client: Any = None, credential_get: Callable[..., Any] | None = None,
             clock: Callable[[], float] = time.time) -> dict:
    """One wake: create, prompt, wait for and delete one session pinned to ``WAKE_MODEL``, then read the expiry."""
    if client is None:
        import oc_client as client
    try:
        account = _subscription_account(target.get("credential_id"), credential_get)
    except api.ProviderError as error:
        return {"ok": False, "detail": str(error)}
    if account.get("active") is not True:
        return {"ok": False, "detail": "the subscription is not the active xAI credential, so a call would renew nothing"}
    try:
        _, before = _oauth_access(account, credential_get)
    except api.ProviderError:
        before = None
    status, session = client.oc_create_session(title=WAKE_TITLE, model=client.parse_model_ref(WAKE_MODEL))
    sid = session.get("id") if isinstance(session, dict) else None
    if status >= 400 or not isinstance(sid, str) or not sid:
        return {"ok": False, "detail": f"OpenCode did not create the wake session (HTTP {status})"}
    problem = None
    try:
        sent, _ = client.oc_prompt(sid, WAKE_PROMPT)
        if sent >= 400:
            problem = f"OpenCode refused the wake prompt (HTTP {sent})"
        else:
            client.oc_wait(sid, timeout=WAKE_TIMEOUT)
            problem = _call_problem(client, sid)
    except Exception as error:  # noqa: BLE001 - a timeout or a dropped connection
        problem = f"the wake call did not finish ({type(error).__name__})"
        try:
            client.oc_interrupt(sid)
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            client.oc_delete(sid)
        except Exception:  # noqa: BLE001 - a leftover session is visible, never fatal
            problem = problem or "the wake session could not be deleted"
    try:
        _, expires = _oauth_access(account, credential_get)
    except api.ProviderError as error:
        return {"ok": False, "detail": problem or str(error)}
    if isinstance(expires, (int, float)) and expires > clock() + RENEW_MARGIN:
        valid = time.strftime("%H:%M", time.localtime(expires))
        if before is not None and expires == before:  # it was already current: OpenCode had nothing to renew
            return {"ok": True, "detail": f"the subscription token was already current (valid until {valid})"}
        return {"ok": True, "detail": f"OpenCode renewed the subscription token (valid until {valid})"}
    return {"ok": False, "detail": problem or "the wake call finished but OpenCode did not renew the token"}


# @beacon[
#   id=oc-usage-grok@render_grok,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render Grok's account-wide weekly percentage and reset with its plan/label/active header, one rounding note and the overage-off hard-stop fact; auth failures and historical readings remain explicit.,
# ]
def render_grok(reading: dict) -> list[str]:
    from oc_usage import when
    title = "🛸 Grok subscription" + api.account_suffix(reading)
    if reading.get("stale"):
        title += "  ⚠️ STALE — historical reading, NOT current quota"
    if not reading.get("ok") and not reading.get("stale"):
        lines = [f"{title}: {reading.get('status') or 'unavailable'}: {reading.get('error')}"]
        lines.extend(f"   note: {note}" for note in reading.get("notes") or [])
        if reading.get("retry_at"):
            lines.append(f"   provider retry after {when(reading['retry_at'])}")
    else:
        account = reading.get("account") or {}
        lines = [title, *api.source_lines(reading),
                 f"   account: {account.get('label') or 'main'} — {account.get('binding') or 'binding unknown'}"]
        for window in reading.get("windows") or []:
            reset = window.get("resets_at")
            reset_text = ("recorded reset " if reading.get("stale") else "resets ") + when(reset) if reset is not None else "reset unknown"
            lines.append(f"   weekly pool     {api.fmt_percent(window.get('percent_used'))} used · "
                         f"{api.fmt_percent(window.get('remaining'))} left · {reset_text}")
            pace = api.pace_line(window)
            if pace:
                lines.append(f"      {pace}")
    lines.append("   at 100% Grok refuses (overage off)")
    return lines


api.register_provider({
    "id": "grok", "integration_id": "xai", "url": GROK_USAGE_URL,
    "read": grok_usage,
    "headers": lambda token: {"Authorization": f"Bearer {token}", "X-XAI-Token-Auth": "xai-grok-cli",
                              "Accept": "application/json", "User-Agent": USER_AGENT},
    "parse": parse_grok, "render": render_grok,
    "source": "cli-chat-proxy.grok.com/v1/billing · OpenCode xAI subscription OAuth",
    "cache": "grok-usage",
    "wake": {"what": "one tiny Grok call through OpenCode, which renews its own OAuth",
             "due": wake_due, "run": wake_run, "ttl": WAKE_TIMEOUT + 90, "cooldown": 900},
    "capabilities": {
        "quota_kind": "windows", "read_usage": True, "renew": "background", "switch_modes": [],
        "running_account_semantics": "unknown", "switch_spends_quota": None, "at_limit": "stop",
        "concurrency_limit": None, "model_families": ["xai/"],
    },
})
