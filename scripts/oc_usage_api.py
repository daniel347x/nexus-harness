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
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

API_TIMEOUT = 8
_RETIRED_READ_KWARGS = frozenset({"cache_dir", "force", "wake", "renew", "force_refresh"})

PROVIDERS: dict[str, dict[str, Any]] = {}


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


def _credential_get(route: str, timeout: int) -> Any:
    import oc_client
    return oc_client.oc_get(route, timeout=timeout)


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
#   comment=Read OpenCode's credential list into memory and return only the active or explicitly named integration key plus unlabelled contract account metadata (credential id as identity, never 'main'); missing, ambiguous or unreadable credentials raise secret-free AuthNeededError or ProviderError.,
# ]
def active_api_key(integration_id: str, credential_id: str | None = None,
                   get: Callable[..., Any] | None = None) -> tuple[str, dict]:
    """Resolve public active/id metadata, then read only that saved key in memory."""
    try:
        integrations = (get or _credential_get)("/api/integration", timeout=API_TIMEOUT)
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
        credentials = (get or _credential_get)("/api/credential", timeout=API_TIMEOUT)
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
#   comment=Direct stateless provider read at the act: dispatches custom readers or reads active/named OpenCode API key in memory and fetches the provider endpoint once with zero cache, flock, backoff, or wake; failures return explicit auth_needed or not_known naming the failure.,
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
            from oc_usage import http_json
            fetch = lambda url, headers: http_json(url, headers, timeout=API_TIMEOUT)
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
        from oc_usage import UsageHTTPError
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
    from oc_usage import _as_of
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
