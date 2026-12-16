"""Stateless direct provider seam for subscription usage meters.

Each provider lives in its own ``oc_usage_<name>.py`` module and calls
``register_provider`` once at import. Every read goes straight to the
provider's own endpoint at the act with no local cache, flock, retry
backoff state machine, or wake hook.

Only public account metadata and normalized readings leave this module.
OpenCode credential responses and raw provider bodies never reach logs,
files, or stdout.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import inspect
import json
import math
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

_RETIRED_READ_KWARGS = frozenset({"cache_dir", "force", "wake", "renew", "force_refresh"})

PROVIDERS: dict[str, dict[str, Any]] = {}


class UsageHTTPError(RuntimeError):
    """Fixed, secret-free HTTP status/code error shared across usage meters."""

    def __init__(self, status: int, code: str = "", retry_after: float | None = None):
        self.status, self.code, self.retry_after = status, code, retry_after
        super().__init__(f"HTTP {status}" + (f" ({code})" if code else ""))


def _retry_after(value: str | None) -> float | None:
    """Retry-After's delta seconds or HTTP date; malformed/non-finite values are absent."""
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            seconds = max(0.0, date.timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never forward credentials to a redirect target


def _request_json(url: str, headers: dict, body: dict | None = None, timeout: float | None = None) -> Any:
    req = urllib.request.Request(url, headers=headers, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            return json.loads(r.read(2 * 1024 * 1024))
    except urllib.error.HTTPError as e:
        code = ""
        try:
            data = json.loads(e.read(65536) or b"{}")
            err = data.get("error") if isinstance(data, dict) else None
            candidate = (err.get("code") or err.get("type")) if isinstance(err, dict) else err
            if candidate in {"invalid_grant", "refresh_token_expired", "refresh_token_reused", "refresh_token_invalidated",
                              "rejected_by_access_enforcement", "no_matching_rule"}:
                code = candidate
        except Exception:  # noqa: BLE001
            pass
        raise UsageHTTPError(e.code, code, _retry_after((e.headers or {}).get("Retry-After"))) from None
    except Exception as e:  # do not echo server bodies, request headers or tokens
        raise RuntimeError(f"request failed ({type(e).__name__})") from None


def http_json(url: str, headers: dict, timeout: float | None = None) -> Any:
    return _request_json(url, headers, timeout=timeout)


def _epoch(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            fval = float(value)
            return fval if math.isfinite(fval) else None
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def when(value: Any, now: float | None = None) -> str:
    """Local weekday/time, with the date included when a reset is over six days out; '?' when unreadable."""
    try:
        if isinstance(value, bool):
            return "?"
        if isinstance(value, (int, float)):
            ts = float(value)
        else:
            ts = datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        current = time.time() if now is None else now
        pattern = "%a %m-%d %H:%M" if ts - current > 6 * 86400 else "%a %H:%M"
        return time.strftime(pattern, time.localtime(round(ts / 60) * 60))
    except (TypeError, ValueError, OverflowError):
        return "?"


def _as_of(reading: dict) -> str:
    at = reading.get("observed_at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return "as of unknown"
    age = reading.get("age_seconds")
    if type(age) not in (int, float):
        return f"as of {when(at)} (age unknown)"
    age = max(0, age)
    age_text = f"{age:.0f}s" if age < 60 else f"{age / 60:.0f}m" if age < 3600 else f"{age / 3600:.1f}h"
    return f"as of {datetime.fromtimestamp(at).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')} ({age_text} old)"


class ProviderError(RuntimeError):
    """A fixed, secret-free reading error that is safe to show."""


class AuthNeededError(ProviderError):
    """A missing or unusable saved credential, mapped to contract auth_needed."""


def register_provider(spec: dict[str, Any]) -> None:
    """Register one built-in provider adapter; called explicitly by its module."""
    name = spec["id"]
    if name in PROVIDERS:
        raise RuntimeError(f"duplicate usage provider: {name}")
    PROVIDERS[name] = _catalog_defaults(name, spec)


def _catalog_defaults(name: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Fill a built-in provider's integration id and capabilities from the one provider catalog.

    A registration that is not a built-in meter (the synthetic providers the tests register) is
    kept exactly as it was given: the catalog is the source for the built-ins, never a filter.
    """
    import allocator_providers
    if name not in allocator_providers.subscription_providers():
        return spec
    provider = allocator_providers.provider_spec(name)
    filled = dict(spec)
    if "integration_id" not in filled and provider.get("call_provider"):
        filled["integration_id"] = provider["call_provider"]
    if "capabilities" not in filled:
        filled["capabilities"] = copy.deepcopy(provider["capabilities"])
    return filled


def _credential_get(route: str, timeout: float | None = None) -> Any:
    import oc_client
    if timeout is None:
        return oc_client.oc_get(route)
    return oc_client.oc_get(route, timeout=timeout)


def _call_credential_get(get: Callable[..., Any] | None, route: str) -> Any:
    if get is None:
        return _credential_get(route)
    try:
        sig = inspect.signature(get)
        params = list(sig.parameters.values())
        timeout_param = sig.parameters.get("timeout")
        if timeout_param is not None:
            if timeout_param.kind == inspect.Parameter.POSITIONAL_ONLY:
                return get(route, None)
            return get(route, timeout=None)
        required_pos = [
            p for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            and p.default is inspect.Parameter.empty
        ]
        if len(required_pos) >= 2:
            return get(route, None)
    except (TypeError, ValueError):
        pass
    return get(route)


def _error_name(error: BaseException) -> str:
    status = getattr(error, "status", None)
    return f"HTTP {status}" if isinstance(status, int) and not isinstance(status, bool) else type(error).__name__


def _account(label: str | None = None, identity: str | None = None, active: bool | None = None,
             binding: str = "OpenCode credential reference (unverified)", plan: str | None = None) -> dict:
    return {"label": label, "identity": identity, "active": active, "binding": binding,
            "plan": plan, "origin": "discovered"}


def account_label(account: dict | None) -> str:
    """Explicit account label, else credential identity, else 'not recorded' (never 'main')."""
    if isinstance(account, dict):
        for field in ("label", "identity"):
            value = account.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return "not recorded"


def _reading_id(spec: dict[str, Any], account: dict) -> str:
    return f"{spec['id']}:{account_label(account)}"


# @beacon[
#   id=oc-usage-api@active_api_key,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Read OpenCode's credential list into memory without a hardcoded local read deadline and return only the active or explicitly named integration key plus unlabelled contract account metadata (credential id as identity, never 'main'); missing, ambiguous or unreadable credentials raise secret-free AuthNeededError or ProviderError.,
# ]
def active_api_key(integration_id: str, credential_id: str | None = None,
                   get: Callable[..., Any] | None = None) -> tuple[str, dict]:
    """Resolve public active/id metadata, then read only that saved key in memory."""
    try:
        integrations = _call_credential_get(get, "/api/integration")
    except Exception as error:  # noqa: BLE001 - server messages can contain sensitive material
        raise ProviderError(f"OpenCode integration read failed ({_error_name(error)})") from None
    integration = next((item for item in integrations if isinstance(item, dict) and item.get("id") == integration_id), None) \
        if isinstance(integrations, list) else None
    connections = integration.get("connections") if isinstance(integration, dict) else None
    if not isinstance(connections, list):
        raise AuthNeededError(f"OpenCode lists no saved credentials for {integration_id}")
    public = [item for item in connections if isinstance(item, dict) and item.get("type") == "credential"
              and isinstance(item.get("id"), str) and item["id"]]
    active_id = public[0]["id"] if public and connections and connections[0] is public[0] else None
    selected_id = credential_id or active_id
    selected = next((item for item in public if item["id"] == selected_id), None)
    if selected is None:
        raise AuthNeededError(f"saved OpenCode credential is missing for {integration_id}: {selected_id or 'active'}")
    try:
        credentials = _call_credential_get(get, "/api/credential")
    except Exception as error:  # noqa: BLE001 - server messages can contain sensitive material
        raise ProviderError(f"OpenCode credential read failed ({_error_name(error)})") from None
    matches = [item for item in credentials if isinstance(item, dict)
               and item.get("integrationID") == integration_id and item.get("id") == selected_id] \
        if isinstance(credentials, list) else []
    if len(matches) != 1:
        raise AuthNeededError(f"saved OpenCode credential is unreadable for {integration_id}: {selected_id}")
    value = matches[0].get("value")
    key = value.get("key") if isinstance(value, dict) else None
    if not isinstance(key, str) or not key:
        raise AuthNeededError(f"the selected OpenCode credential for {integration_id} has no usable API key")
    cred_label = selected.get("label") if isinstance(selected.get("label"), str) and selected.get("label") else "saved credential"
    active = selected_id == active_id
    binding = f"OpenCode {'active' if active else 'saved'} credential · {cred_label}"
    return key, _account(label=None, identity=selected_id, active=active, binding=binding)


def _capabilities(spec: dict[str, Any], parsed: dict | None) -> dict:
    result = copy.deepcopy(spec["capabilities"])
    if parsed and parsed.get("wallet_enabled") is True:
        result["at_limit"] = "extra_usage"
    return result


def _window(row: dict) -> dict:
    fields = ("id", "label", "kind", "seconds", "unit", "used", "limit", "remaining", "percent_used",
              "percent_resolution", "resets_at", "reset_semantics", "scope", "model")
    return {field: row.get(field) for field in fields}


def _balance(row: dict) -> dict:
    fields = ("id", "label", "kind", "scope", "currency", "total", "used", "remaining", "period",
              "resets_at", "reset_semantics", "enabled", "warn_below", "low")
    return {field: row.get(field) for field in fields}


def _base_reading(spec: dict[str, Any], account: dict | None, error: str | None, *,
                  status: str = "not_known", error_status: int | None = None,
                  observed_at: float | None = None) -> dict:
    account = account or _account()
    provider_data = ({"error_status": error_status}
                     if isinstance(error_status, int) and not isinstance(error_status, bool) else {})
    return {
        "schemaVersion": 1,
        "id": _reading_id(spec, account),
        "provider": spec["id"],
        "account": account,
        "ok": False,
        "status": status,
        "source": spec["source"],
        "observed_at": observed_at,
        "age_seconds": None,
        "stale": False,
        "error": error,
        "windows": [],
        "balances": [],
        "banked_resets": None,
        "models": None,
        "capabilities": _capabilities(spec, None),
        "provider_data": provider_data,
        "notes": [],
    }


def _success(spec: dict[str, Any], account: dict, parsed: dict, observed_at: float | None) -> dict:
    account = {**account, "plan": parsed.get("plan")}
    return {
        "schemaVersion": 1,
        "id": _reading_id(spec, account),
        "provider": spec["id"],
        "account": account,
        "ok": True,
        "status": "ok",
        "source": spec["source"],
        "observed_at": observed_at,
        "age_seconds": 0 if isinstance(observed_at, (int, float)) else None,
        "stale": False,
        "error": None,
        "windows": [_window(row) for row in parsed.get("windows") or []],
        "balances": [_balance(row) for row in parsed.get("balances") or []],
        "banked_resets": None,
        "models": None,
        "capabilities": _capabilities(spec, parsed),
        "provider_data": parsed.get("provider_data") or {},
        "notes": list(parsed.get("notes") or []),
    }


def _safe_error(error: BaseException) -> str:
    if isinstance(error, ProviderError):
        return str(error)
    if type(error).__name__ == "UsageHTTPError":
        return str(error)  # oc_usage's exception contains status/code only, never a response body
    if type(error) is RuntimeError and re.fullmatch(r"request failed \([A-Za-z_][A-Za-z_0-9]*\)", str(error)):
        return str(error)
    return type(error).__name__


# @beacon[
#   id=oc-usage-api@read_provider,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Direct stateless provider read at the act: dispatches custom readers or reads active/named OpenCode API key in memory and fetches the provider endpoint once with zero cache, flock, backoff, wake, or hardcoded local read deadline; failures return explicit auth_needed or not_known naming the failure.,
# ]
def read_provider(name: str, *, credential_id: str | None = None,
                  fetch: Callable[[str, dict], Any] | None = None,
                  now: float | None = None,
                  credential_get: Callable[..., Any] | None = None,
                  account: str | None = None, **provider_kwargs: Any) -> dict:
    """Perform one direct uncached provider read at the act; failures return explicit not_known/auth_needed."""
    retired = sorted(_RETIRED_READ_KWARGS.intersection(provider_kwargs))
    if retired:
        raise TypeError(f"read_provider() got retired argument(s): {', '.join(retired)}")
    spec = PROVIDERS[name]
    if spec.get("read") is not None:
        return spec["read"](credential_id=credential_id, fetch=fetch, now=now,
                            credential_get=credential_get, account=account, **provider_kwargs)
    if provider_kwargs:
        raise TypeError(
            f"read_provider({name!r}) got unexpected keyword argument(s): {', '.join(sorted(provider_kwargs))}"
        )
    fixed_now = now is not None
    current = time.time() if now is None else now
    public_account: dict | None = None
    try:
        key, public_account = active_api_key(spec["integration_id"], credential_id, credential_get)
        if account is not None:
            public_account = {**public_account, "label": account}
        if fetch is None:
            fetch = http_json
        compose = spec.get("fetch")
        if compose is None:
            body = fetch(spec["url"], spec["headers"](key))
        else:
            body = compose(fetch, spec["url"], spec["headers"](key), {"now": current})
        parsed = spec["parse"](body)
        if not parsed.get("windows") and not parsed.get("balances") and not spec.get("allow_empty"):
            raise ProviderError("usage endpoint returned no quota windows or balances")
        observed_at = current if fixed_now else time.time()
        return _success(spec, public_account, parsed, observed_at)
    except Exception as error:  # noqa: BLE001 - normalize to a secret-free failed reading
        observed_at = current if fixed_now else time.time()
        account_meta = (public_account if isinstance(public_account, dict)
                        else _account(label=account, identity=credential_id, active=None))
        detail = _safe_error(error)
        error_status = (error.status if isinstance(error, UsageHTTPError)
                        and isinstance(error.status, int) and not isinstance(error.status, bool) else None)
        status = "auth_needed" if isinstance(error, AuthNeededError) or error_status in (401, 403) else "not_known"
        return _base_reading(spec, account_meta, detail, status=status,
                             error_status=error_status, observed_at=observed_at)


def active_providers() -> list[str]:
    """Providers with an active-credential reading; a registry-only one (the ledger) reads per account."""
    return [name for name, spec in PROVIDERS.items() if not spec.get("registry_only")]


def read_all() -> dict[str, dict]:
    """Read every active-credential provider concurrently at the act, in registration order."""
    names = active_providers()
    if not names:
        return {}
    readings: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = {name: pool.submit(read_provider, name) for name in names}
        for name, future in futures.items():
            try:
                readings[name] = future.result()
            except Exception as error:  # noqa: BLE001 - one adapter must never break the default CLI
                readings[name] = _base_reading(PROVIDERS[name], _account(), _safe_error(error),
                                               status="not_known", observed_at=time.time())
    return readings


def account_suffix(reading: dict, *, include_plan: bool = True) -> str:
    """Header plan, explicit label (or credential id / 'not recorded', never 'main') and active marker."""
    account = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    plan = account.get("plan") or reading.get("plan") or reading.get("plan_type")
    label = account_label(account)
    active = account.get("active")
    marker = " · active" if active is True else " · not active" if active is False else ""
    return (f" ({plan})" if include_plan and plan else "") + f" · {label}" + marker


def source_lines(reading: dict) -> list[str]:
    """Shared provenance and note lines for a provider's own renderer."""
    lines = [f"   source: {reading.get('source') or '?'} · {_as_of(reading)}"]
    lines.extend(f"   note: {note}" for note in reading.get("notes") or [])
    return lines


def fmt_count(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return "?"
    text = f"{value:,.2f}" if not float(value).is_integer() else f"{value:,.0f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def fmt_percent(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return "?"
    return f"{value:.2f}".rstrip("0").rstrip(".") + "%"


def fmt_money(value: Any, currency: str | None = None) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return "?"
    prefix = "$" if not currency or currency == "$" else currency + " "
    sign = "-" if value < 0 else ""
    return sign + prefix + f"{abs(value):,.2f}"
