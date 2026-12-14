"""Small explicit provider seam for API-key subscription quota readers.

A provider lives in its own ``oc_usage_<name>.py`` module and calls
``register_provider`` once at import. Adding OpenRouter or Grok later means
adding that module and one import line in ``oc_usage.py``; the default,
focused CLI, JSON and concurrent-read paths need no provider-specific edit.
A meter that can go stale also declares a ``wake`` in its spec (``oc_usage_wake``):
``read_provider`` hands every ordinary reading to it.

Readings follow the locked subscriptions contract [ap:LCTHYT] §3. Only public
account metadata and normalized readings leave this module. The OpenCode
credential response and provider response bodies never reach logs, cache
files or stdout.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

API_TIMEOUT = 8
CACHE_TTL = 60
BACKOFF_MIN = 15
BACKOFF_MAX = 300
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "opencode-companion/api-key-usage"
_CACHE_DEFAULT = object()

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


def _account(label: str = "main", identity: str | None = None, active: bool | None = None,
             binding: str = "OpenCode credential reference (unverified)", plan: str | None = None) -> dict:
    return {"label": label, "identity": identity, "active": active, "binding": binding,
            "plan": plan, "origin": "discovered"}


# @beacon[
#   id=oc-usage-api@active_api_key,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Read OpenCode's credential list into memory and return only the active or explicitly named integration key plus contract account metadata; missing, ambiguous or unreadable credentials become fixed auth/unknown readings, and the full secret response is never printed, logged or cached.,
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
    label = selected.get("label") if isinstance(selected.get("label"), str) and selected.get("label") else "saved credential"
    active = selected_id == active_id
    binding = f"OpenCode {'active' if active else 'saved'} credential · {label}"
    return key, _account(identity=selected_id, active=active, binding=binding)


def _base_reading(spec: dict[str, Any], account: dict | None, error: str | None,
                  status: str = "unavailable", retry_at: float | None = None,
                  error_status: int | None = None) -> dict:
    account = account or _account(label="main")
    provider_data = {"error_status": error_status} if isinstance(error_status, int) else {}
    return {
        "schemaVersion": 1,
        "id": f"{spec['id']}:{account.get('label') or 'main'}",
        "provider": spec["id"],
        "account": account,
        "ok": False,
        "status": status,
        "source": spec["source"],
        "observed_at": None,
        "age_seconds": None,
        "stale": False,
        "error": error,
        "retry_at": retry_at,
        "windows": [],
        "balances": [],
        "banked_resets": None,
        "models": None,
        "capabilities": _capabilities(spec, None),
        "provider_data": provider_data,
        "notes": [],
    }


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


def _success(spec: dict[str, Any], account: dict, parsed: dict, observed_at: float) -> dict:
    account = {**account, "plan": parsed.get("plan")}
    return {
        "schemaVersion": 1,
        "id": f"{spec['id']}:{account.get('label') or 'main'}",
        "provider": spec["id"],
        "account": account,
        "ok": True,
        "status": "ok",
        "source": spec["source"],
        "observed_at": observed_at,
        "age_seconds": 0,
        "stale": False,
        "error": None,
        "retry_at": None,
        "windows": [_window(row) for row in parsed.get("windows") or []],
        "balances": [_balance(row) for row in parsed.get("balances") or []],
        "banked_resets": None,
        "models": None,
        "capabilities": _capabilities(spec, parsed),
        "provider_data": parsed.get("provider_data") or {},
        "notes": list(parsed.get("notes") or []),
    }


def _mask_expired(reading: dict, now: float) -> None:
    """A cached window is unknown after its recorded reset, never a fresh-looking old percentage."""
    observed = reading.get("observed_at")
    if not isinstance(observed, (int, float)):
        return
    for window in reading.get("windows") or []:
        reset = window.get("resets_at")
        if isinstance(reset, (int, float)) and observed <= reset <= now:
            window.update(used=None, remaining=None, percent_used=None)


def _carry_plan(good: dict, account: dict) -> dict:
    """Public integration metadata has no plan; retain the provider-reported one on cache hits."""
    if account.get("plan") is not None:
        return account
    cached = good.get("account") if isinstance(good.get("account"), dict) else {}
    return {**account, "plan": cached.get("plan")}


def _cached(good: dict | None, spec: dict[str, Any], account: dict, now: float,
            error: str, retry_at: float | None = None, status: str = "stale",
            error_status: int | None = None) -> dict:
    if not isinstance(good, dict):
        return _base_reading(spec, account, error, status=status, retry_at=retry_at, error_status=error_status)
    account = _carry_plan(good, account)
    result = copy.deepcopy(good)
    observed = result.get("observed_at")
    provider_data = dict(result.get("provider_data") or {})
    if isinstance(error_status, int):
        provider_data["error_status"] = error_status
    else:
        provider_data.pop("error_status", None)
    result.update(id=f"{spec['id']}:{account.get('label') or 'main'}", account=account,
                  ok=False, status=status, stale=True, error=error, retry_at=retry_at,
                  provider_data=provider_data,
                  age_seconds=max(0.0, now - observed) if isinstance(observed, (int, float)) else None)
    _mask_expired(result, now)
    return result


def _fresh(good: dict, account: dict, now: float) -> dict:
    account = _carry_plan(good, account)
    result = copy.deepcopy(good)
    observed = result.get("observed_at")
    provider_data = dict(result.get("provider_data") or {})
    provider_data.pop("error_status", None)
    result.update(account=account, ok=True, status="ok", stale=False, error=None, retry_at=None,
                  provider_data=provider_data,
                  age_seconds=max(0.0, now - observed) if isinstance(observed, (int, float)) else None)
    _mask_expired(result, now)
    return result


def _identity(spec: dict[str, Any], account: dict) -> str:
    credential = account.get("identity")
    if not isinstance(credential, str) or not credential:
        raise AuthNeededError(f"the selected {spec['id']} credential has no stable public identity")
    return hashlib.sha256(f"{spec['id']}:{account.get('label')}:{credential}".encode()).hexdigest()


def _cache_file(directory: Path, spec: dict[str, Any], identity: str) -> Path:
    return directory / f"{spec['cache']}-{identity[:16]}.json"


def _read_state(path: Path, identity: str) -> dict:
    try:
        state = json.loads(path.read_text())
        if not isinstance(state, dict) or state.get("identity") != identity:
            return {}
        good = state.get("last_good")
        if good is not None:
            account = good.get("account") if isinstance(good, dict) else None
            expected = hashlib.sha256(f"{good['provider']}:{account.get('label')}:{account.get('identity')}".encode()).hexdigest() \
                if isinstance(account, dict) else None
            if expected != identity:
                return {}
        return state
    except (OSError, ValueError, TypeError, KeyError):
        return {}


@contextmanager
def _locked(path: Path):
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "a") as lock:
        deadline = time.monotonic() + API_TIMEOUT + 2
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ProviderError("another subscription usage reader is still in progress") from None
                time.sleep(0.05)
        yield


def _save(path: Path, state: dict) -> None:
    from oc_usage import _atomic_private
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _atomic_private(path, (json.dumps(state, separators=(",", ":")) + "\n").encode())


def _safe_error(error: BaseException) -> str:
    if isinstance(error, ProviderError):
        return str(error)
    if type(error).__name__ == "UsageHTTPError":
        return str(error)  # oc_usage's exception contains status/code only, never a response body
    if type(error) is RuntimeError and re.fullmatch(r"request failed \([A-Za-z_][A-Za-z_0-9]*\)", str(error)):
        return str(error)
    return type(error).__name__


def _read_locked(spec: dict[str, Any], account: dict, api_key: str, identity: str, path: Path,
                 fetch: Callable[[str, dict], Any], now: float, fixed_now: bool, force: bool) -> dict:
    """Read through the default single GET or a provider's composite hook (``fetch(fetch, url, headers,
    context)``: the same GET, and the last good read's provider_data with the clock), then normalize."""
    state = _read_state(path, identity)
    good = state.get("last_good") if isinstance(state.get("last_good"), dict) else None
    retry_at = state.get("retry_at") if isinstance(state.get("retry_at"), (int, float)) else 0
    if retry_at > now:
        return _cached(good, spec, account, now, "provider retry backoff is active", retry_at,
                       status="rate_limited")
    observed = good.get("observed_at") if good else None
    if good and not force and isinstance(observed, (int, float)) and 0 <= now - observed < CACHE_TTL:
        return _fresh(good, account, now)
    try:
        compose = spec.get("fetch")
        if compose is None:
            body = fetch(spec["url"], spec["headers"](api_key))
        else:
            # A composite hook wraps the same single GET (the injected or the default one) and sees what the
            # last good read learned, so an optional later read can wait while its answer still holds.
            context = {"previous": good.get("provider_data") if good else None, "now": now}
            body = compose(fetch, spec["url"], spec["headers"](api_key), context)
        parsed = spec["parse"](body)
        if not parsed.get("windows") and not parsed.get("balances") and not spec.get("allow_empty"):
            raise ProviderError("usage endpoint returned no quota windows or balances")
        if not fixed_now:
            now = time.time()
        reading = _success(spec, account, parsed, now)
        state.update(identity=identity, last_good=reading, latest=reading,
                     retry_at=0, rate_limit_count=0)
        try:
            _save(path, state)
        except Exception as error:  # noqa: BLE001 - the live reading remains useful and the cache miss is explicit
            reading["notes"].append(f"last-good cache write failed ({type(error).__name__})")
        return reading
    except Exception as error:  # noqa: BLE001 - normalize to a secret-free failed/stale reading
        from oc_usage import UsageHTTPError
        if not fixed_now:
            now = time.time()
        detail = _safe_error(error)
        retry = None
        status = "stale" if good else "unavailable"
        if isinstance(error, UsageHTTPError) and error.status == 429:
            count = min(10, int(state.get("rate_limit_count", 0)) + 1)
            delay = (max(BACKOFF_MIN, error.retry_after) if isinstance(error.retry_after, (int, float))
                     else min(BACKOFF_MAX, BACKOFF_MIN * 2 ** (count - 1)))
            retry = now + delay
            state.update(retry_at=retry, rate_limit_count=count)
            detail += f"; retry at {int(retry)}"
            status = "rate_limited"
        elif isinstance(error, AuthNeededError) or (isinstance(error, UsageHTTPError) and error.status in (401, 403)):
            status = "auth_needed"
            state.update(retry_at=0)
        else:
            state.update(retry_at=0)
        error_status = error.status if isinstance(error, UsageHTTPError) and isinstance(error.status, int) else None
        reading = _cached(good, spec, account, now, detail, retry, status=status, error_status=error_status)
        state.update(identity=identity, latest=reading)
        try:
            _save(path, state)
        except Exception:
            pass  # a cache diagnostic must never replace the provider outcome or leak its details
        return reading


# @beacon[
#   id=oc-usage-api@read_provider,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Dispatch explicit provider readers and credential_id-selected keys through the identity cache/backoff; preserve provider plan on cache hits, map rejected credentials to auth_needed and admission failures with last-good to stale, and retain true observation age and secret-free normalized readings. An ordinary (unforced) read hands its reading to the provider's declared meter wake (oc_usage_wake.after_read) only when wake=True; forced --refresh-only or wake=False reads never wake.,
# ]
def read_provider(name: str, *, credential_id: str | None = None,
                  fetch: Callable[[str, dict], Any] | None = None,
                  now: float | None = None, cache_dir: Any = _CACHE_DEFAULT,
                  credential_get: Callable[..., Any] | None = None, account: str | None = None,
                  force: bool = False, wake: bool = True) -> dict:
    """Use an explicit provider reader, else the existing API-key/cache path; failures are data."""
    reading = _read_provider(name, credential_id=credential_id, fetch=fetch, now=now, cache_dir=cache_dir,
                             credential_get=credential_get, account=account, force=force)
    if force or not wake:
        return reading
    import oc_usage_wake  # the stale-meter wake; imported here because it imports this module
    return oc_usage_wake.after_read(name, reading, credential_id=credential_id, now=now)


def _read_provider(name: str, *, credential_id: str | None, fetch: Callable[[str, dict], Any] | None,
                   now: float | None, cache_dir: Any, credential_get: Callable[..., Any] | None,
                   account: str | None, force: bool) -> dict:
    spec = PROVIDERS[name]
    if spec.get("read") is not None:
        return spec["read"](credential_id=credential_id, fetch=fetch, now=now, cache_dir=cache_dir,
                            credential_get=credential_get, account=account, force=force)
    if account not in (None, "main"):
        return _base_reading(spec, _account(label=account, active=False),
                             f"no {name} account labelled {account!r} is enrolled in this reader")
    try:
        key, public_account = active_api_key(spec["integration_id"], credential_id, credential_get)
        identity = _identity(spec, public_account)
        directory = STATE_DIR if cache_dir is _CACHE_DEFAULT else Path(cache_dir)
        path = _cache_file(directory, spec, identity)
        fixed_now = now is not None
        current = time.time() if now is None else now
        if fetch is None:
            from oc_usage import http_json
            fetch = lambda url, headers: http_json(url, headers, timeout=API_TIMEOUT)
        with _locked(path):
            return _read_locked(spec, public_account, key, identity, path, fetch, current, fixed_now, force)
    except Exception as error:  # noqa: BLE001 - includes credential/cache admission failures
        detail = _safe_error(error)
        account_meta = locals().get("public_account")
        if not isinstance(account_meta, dict):
            account_meta = _account(identity=credential_id, active=None)
        good = None
        if "path" not in locals() and credential_id:
            identity = _identity(spec, account_meta)
            directory = STATE_DIR if cache_dir is _CACHE_DEFAULT else Path(cache_dir)
            path = _cache_file(directory, spec, identity)
        if "path" in locals() and "identity" in locals():
            candidate = _read_state(path, identity)
            good = candidate.get("last_good") if isinstance(candidate.get("last_good"), dict) else None
        status = "auth_needed" if isinstance(error, AuthNeededError) else "stale" if good else "unavailable"
        current = time.time() if now is None else now
        return _cached(good, spec, account_meta, current, detail, status=status)


def active_providers() -> list[str]:
    """Providers with an active-credential reading; a registry-only one (the ledger) reads per account."""
    return [name for name, spec in PROVIDERS.items() if not spec.get("registry_only")]


def read_all() -> dict[str, dict]:
    """Read every active-credential provider concurrently, in registration order."""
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
                readings[name] = _base_reading(PROVIDERS[name], _account(), _safe_error(error))
    return readings


def account_suffix(reading: dict, *, include_plan: bool = True) -> str:
    """The registry header's plan, label and tri-state active marker."""
    account = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    plan = account.get("plan") or reading.get("plan") or reading.get("plan_type")
    label = account.get("label") or "main"
    active = account.get("active")
    marker = " · active" if active is True else " · not active" if active is False else ""
    return (f" ({plan})" if include_plan and plan else "") + f" · {label}" + marker


def source_lines(reading: dict) -> list[str]:
    """Shared provenance/stale/backoff lines for a provider's own renderer."""
    from oc_usage import _as_of, when
    lines = [f"   source: {reading.get('source') or '?'} · {_as_of(reading)}"]
    if reading.get("stale"):
        lines.append(f"   current reading unavailable: {reading.get('error')}")
    if reading.get("retry_at"):
        lines.append(f"   provider retry after {when(reading['retry_at'])}")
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


def _best_of(rates: Any, keys: tuple[str, ...]) -> tuple[str, Any] | None:
    if not isinstance(rates, dict):
        return None
    for key in keys:
        value = rates.get(key)
        if isinstance(value, dict) and isinstance(value.get("rate"), (int, float)):
            return key, value
    return None


def pace_line(window: dict) -> str | None:
    """A window's pace as one human fragment: 'line 0.78/h · burn 0.79/h (24 h) · lands near 86%';
    None when the window carries no pace. The projection prefers the 24-hour trend, the burn names
    the span it was measured over."""
    pace = window.get("pace") if isinstance(window, dict) else None
    if not isinstance(pace, dict):
        return None
    unit = str(window.get("unit") or "percent")
    unit_text = {"percent": "", "credits": " credits", "usd": "$", "tokens": " tok",
                 "requests": " req"}.get(unit, " " + unit)
    parts = []
    line = pace.get("line_per_hour")
    if isinstance(line, (int, float)) and math.isfinite(line):
        parts.append(f"line {fmt_count(line)}{unit_text}/h")
    burn = _best_of(pace.get("burn_per_hour"), ("h24", "h6", "h1"))
    if burn is not None:
        parts.append(f"burn {fmt_count(burn[1]['rate'])}{unit_text}/h ({fmt_count(burn[1]['measured_over_hours'])} h)")
    projections = pace.get("projected_percent_at_reset")
    projection = next((projections[key] for key in ("h24", "h6", "h1")
                       if isinstance(projections, dict) and isinstance(projections.get(key), (int, float))), None)
    if projection is not None:
        parts.append(f"lands near {projection:.0f}%")
    if not parts:
        return None
    text = " · ".join(parts)
    if pace.get("estimated"):
        text += " · estimated"
    return text


def balance_pace_line(balance: dict) -> str | None:
    """A balance's pace as one human fragment: 'burn $1.55/day (1 d) · $10.84/day (7 d)'; None when absent."""
    pace = balance.get("pace") if isinstance(balance, dict) else None
    if not isinstance(pace, dict):
        return None
    parts = []
    for key, label in (("d1", "1 d"), ("d7", "7 d")):
        burn = (pace.get("burn_per_day") or {}).get(key) if isinstance(pace.get("burn_per_day"), dict) else None
        if isinstance(burn, dict) and isinstance(burn.get("rate"), (int, float)):
            parts.append(f"{fmt_money(burn['rate'])}/day ({label})")
    if not parts:
        return None
    text = "burn " + " · ".join(parts)
    if pace.get("estimated"):
        text += " · estimated"
    return text


def peak_note(reading: dict) -> str:
    """A title-line note for the reading's peak clock: in peak until its end, or when the next opens."""
    peak = reading.get("peak")
    if not isinstance(peak, dict) or not isinstance(peak.get("multiplier"), (int, float)):
        return ""
    from oc_usage import when
    if peak.get("now") is True:
        return f"  · ⏰ ×{peak['multiplier']:g} peak until {when(peak.get('next_end'))}"
    if isinstance(peak.get("next_start"), (int, float)):
        return f"  · ⏰ ×{peak['multiplier']:g} peak from {when(peak['next_start'])}"
    return ""
