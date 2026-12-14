"""Open Design's real Coding Plan windows and separate account wallet for ``oc.sh usage``.

Read the saved Vela prod control login in memory, discover the current workspace,
and use the app's Bearer-authenticated funding-check for DeepSeek V4.1 Flash.
The Cloud API key does not authenticate billing. Only returned windows become
meters; the monthly $600 estimate stays on the ledger when no monthly window is
reported. Billing summary splits the separate subscription and recharge wallet.
No login, credential renewal, model call or provider mutation happens here.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

import oc_usage_api as api

ORIGIN = "https://amr-api.open-design.ai"
CURRENT_URL = ORIGIN + "/api/v1/workspaces/current"
SUMMARY_URL = ORIGIN + "/api/v1/billing/summary"
MODEL = "deepseek-v4.1-flash"
CONFIG_PATH = Path.home() / ".amr/config.json"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"
LOGIN_COMMAND = ('AMR_HOME="$HOME/.amr" VELA_PROFILE=prod '
                 '"$HOME/.local/node-v22.23.2-linux-x64/bin/vela" login')
SIGN_IN = "sign in again: " + LOGIN_COMMAND


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_json(url: str, headers: dict) -> Any:
    """One bounded GET without redirects; neither response bodies nor request details become errors."""
    from oc_usage import UsageHTTPError, _retry_after
    try:
        request = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=api.API_TIMEOUT) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        status, retry = error.code, _retry_after((error.headers or {}).get("Retry-After"))
        error.close()
        if status in (401, 403):
            raise api.AuthNeededError(f"Open Design control login rejected (HTTP {status}); {SIGN_IN}") from None
        raise UsageHTTPError(status, retry_after=retry) from None
    except Exception as error:
        raise api.ProviderError(f"Open Design billing GET failed ({type(error).__name__})") from None


def _control_key(path: Path | None = None) -> str:
    """Read only profiles.prod.controlKey; never return profile or user metadata."""
    try:
        body = json.loads((path or CONFIG_PATH).read_text(encoding="utf-8"))
        profile = body["profiles"]["prod"]
        key = profile.get("controlKey")
    except FileNotFoundError:
        raise api.AuthNeededError(f"Open Design control login file is missing; {SIGN_IN}") from None
    except Exception:
        raise api.AuthNeededError(f"Open Design control login file is unreadable; {SIGN_IN}") from None
    if not isinstance(key, str) or not key.strip():
        state = "pending" if profile.get("pendingLogin") else "missing"
        raise api.AuthNeededError(f"Open Design control login is {state}; {SIGN_IN}")
    return key


def _date(value: Any) -> float | None:
    from datetime import datetime
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return date.timestamp() if date.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _credits(value: Any) -> int:
    if not isinstance(value, str) or re.fullmatch(r"[0-9]+", value) is None:
        raise api.ProviderError("Open Design returned invalid Coding Plan credits")
    return int(value)


def _money(value: Any) -> float | None:
    if not isinstance(value, str) or re.fullmatch(r"-?\d+(?:\.\d+)?", value) is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _fetch_billing(fetch: Callable, headers: dict) -> dict:
    """Discover a workspace, read its model-specific windows, then optionally split the account wallet."""
    from oc_usage import UsageHTTPError
    try:
        current = fetch(CURRENT_URL, headers)
        workspace = current.get("workspaceId") if isinstance(current, dict) else None
        if not isinstance(workspace, str) or not workspace:
            raise api.ProviderError("Open Design returned no current workspace")
        url = (ORIGIN + "/api/v1/workspaces/" + urllib.parse.quote(workspace, safe="")
               + "/billing/funding-check?modelId=" + MODEL)
        funding = fetch(url, headers)
        plan = funding.get("codingPlan") if isinstance(funding, dict) else None
        if (not isinstance(plan, dict) or funding.get("workspaceId") != workspace
                or plan.get("workspaceId") != workspace
                or not isinstance(funding.get("workspaceMemberId"), str)
                or not funding["workspaceMemberId"].strip()):
            raise api.ProviderError("Open Design returned an invalid workspace billing response")
    except UsageHTTPError as error:
        if error.status in (401, 403):
            raise api.AuthNeededError(
                f"Open Design control login rejected (HTTP {error.status}); {SIGN_IN}") from None
        raise
    result = {"funding": funding}
    try:
        result["summary"] = fetch(SUMMARY_URL, headers)
    except Exception as error:
        # A failed account-wallet detail read must not discard valid Coding Plan windows.
        result["summary_error"] = api._safe_error(error)
    return result


# @beacon[
#   id=oc-usage-opendesign@parse_opendesign,
#   slice_labels=opc-pool-choice,opc-provider-billing,
#   kind=ast,
#   comment=Normalize Open Design's Coding Plan windows for deepseek-v4.1-flash in credits after a strict shape check, with the separate subscription and recharge wallets in USD; never guessed dollars or a synthetic month.,
# ]
def parse_opendesign(body: Any) -> dict:
    """Normalize actual app-shaped windows in credits, never guessed dollars or a synthetic month."""
    funding = body.get("funding") if isinstance(body, dict) else None
    plan = funding.get("codingPlan") if isinstance(funding, dict) else None
    if (not isinstance(plan, dict) or type(funding.get("schemaVersion")) is not int
            or funding.get("schemaVersion") != 1 or funding.get("modelId") != MODEL
            or _date(funding.get("generatedAt")) is None or _date(plan.get("generatedAt")) is None
            or type(plan.get("eligible")) is not bool
            or plan.get("tier") not in (None, "go", "plus", "pro", "max")
            or funding.get("funding") not in ("coding_plan", "wallet", "gateway")
            or funding.get("fundingCheck") not in ("available", "insufficient", "unknown")
            or (funding.get("modelCovered") is not None and type(funding["modelCovered"]) is not bool)
            or not isinstance(plan.get("windows"), list)):
        raise api.ProviderError("Open Design returned an invalid Coding Plan response")
    windows, resets, seen = [], [], set()
    for row in plan["windows"]:
        if not isinstance(row, dict):
            raise api.ProviderError("Open Design returned an invalid Coding Plan window")
        seconds = row.get("durationSeconds")
        mode = row.get("resetMode")
        if (type(seconds) is not int or seconds <= 0
                or mode not in ("activity_triggered", "anchored_recurring")
                or not isinstance(row.get("policyId"), str) or not row["policyId"]):
            raise api.ProviderError("Open Design returned an invalid Coding Plan window")
        used, left, limit = (_credits(row.get(key)) for key in ("usedCredits", "remainingCredits", "limitCredits"))
        if limit <= 0 or left > limit:
            raise api.ProviderError("Open Design returned invalid Coding Plan limits")
        for key in ("windowStart", "resetsAt"):
            if row.get(key) is not None and _date(row[key]) is None:
                raise api.ProviderError("Open Design returned an invalid Coding Plan reset")
        identifier, kind, label = {
            18000: ("5h", "rolling_5h", "5-hour Coding Plan"),
            604800: ("weekly", "weekly", "weekly Coding Plan"),
        }.get(seconds, (f"window-{seconds}", "period", f"{seconds}-second Coding Plan"))
        if identifier in seen:
            identifier += f"-{len(windows) + 1}"
        seen.add(identifier)
        reset = _date(row.get("resetsAt"))
        windows.append({
            "id": identifier, "label": label, "kind": kind, "seconds": seconds, "unit": "credits",
            "used": used, "limit": limit, "remaining": left, "percent_used": used / limit * 100,
            "percent_resolution": None, "resets_at": reset,
            "reset_semantics": "timestamp" if reset is not None else
                               "rolling_after_consumption" if mode == "activity_triggered" else "unknown",
            "scope": "model", "model": MODEL,
        })
        resets.append({"window": identifier, "mode": mode, "window_start": _date(row.get("windowStart"))})
    if not windows:
        raise api.ProviderError("Open Design returned no Coding Plan windows")
    notes = []
    if not any(window["seconds"] >= 28 * 86400 for window in windows):
        notes.append("no monthly Coding Plan window returned; the monthly $600 ledger reading remains an estimate")
    summary = body.get("summary") if isinstance(body.get("summary"), dict) else {}
    subscription = _money(summary.get("subscriptionCreditsUsd"))
    recharge = _money(summary.get("rechargeCreditsUsd"))
    wallet = _money(funding.get("balanceUsd"))
    balances = []
    if subscription is not None and recharge is not None:
        for identifier, label, remaining, period in (
                ("subscription", "separate subscription wallet", subscription, "monthly"),
                ("recharge", "recharge wallet", recharge, "lifetime")):
            balances.append({"id": identifier, "label": label, "kind": "wallet", "scope": "account",
                             "currency": "USD", "remaining": remaining, "period": period,
                             "reset_semantics": "unknown", "enabled": remaining > 0})
    elif wallet is not None:
        balances.append({"id": "wallet", "label": "separate account wallet", "kind": "wallet",
                         "scope": "account", "currency": "USD", "remaining": wallet,
                         "reset_semantics": "unknown", "enabled": wallet > 0})
        notes.append("account wallet breakdown unavailable; not added to the Coding Plan allowance")
    if body.get("summary_error"):
        notes.append("wallet detail unavailable: " + body["summary_error"])
    return {
        "windows": windows, "balances": balances, "plan": plan["tier"], "wallet_enabled": bool(wallet and wallet > 0),
        "provider_data": {
            "funding": funding["funding"], "funding_check": funding["fundingCheck"],
            "model_covered": funding.get("modelCovered"), "eligible": plan["eligible"],
            "reset_modes": resets, "wallet_total_usd": wallet,
            "wallet_period_start": _date(summary.get("subscriptionCurrentPeriodStart")),
            "wallet_period_end": _date(summary.get("subscriptionCurrentPeriodEnd")),
        },
        "notes": notes,
    }


def _read_control(*, credential_id=None, fetch=None, now=None, cache_dir=api._CACHE_DEFAULT,
                  credential_get=None, account=None, force=False) -> dict:
    """Reuse the shared last-good cache and backoff, isolated by the saved control credential."""
    spec = api.PROVIDERS["opendesign"]
    public = api._account(identity="local Vela prod profile", binding="saved Vela prod control login")
    if account not in (None, "main"):
        return api._base_reading(spec, api._account(label=account),
                                 "that Open Design account is not configured; the saved control profile is prod")
    current = time.time() if now is None else now
    path = identity = None
    try:
        key = _control_key()
        identity = api._identity(spec, public)
        directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
        # Key rotation must never reuse another credential's quota. Only a one-way digest names the cache.
        credential_cache = {**spec, "cache": "opendesign-usage-" + hashlib.sha256(key.encode()).hexdigest()[:16]}
        path = api._cache_file(directory, credential_cache, identity)
        with api._locked(path):
            return api._read_locked(spec, public, key, identity, path,
                                    lambda url, headers: _fetch_billing(fetch or _get_json, headers),
                                    current, now is not None, force)
    except Exception as error:
        good = api._read_state(path, identity).get("last_good") if path is not None else None
        status = "auth_needed" if isinstance(error, api.AuthNeededError) else "stale" if good else "unavailable"
        return api._cached(good, spec, public, current, api._safe_error(error), status=status)


def wake_due(reading: dict, now: float) -> str | None:
    """Retry transient stale reads; a revoked key needs Dan's sign-in, not an unattended login."""
    if reading.get("status") in ("stale", "unavailable") and reading.get("error"):
        return "retry Open Design billing with the saved control login"
    return None


def wake_run(target: dict) -> dict:
    """Refresh this registry-only meter through its ordinary forced GETs, without renewing the credential."""
    reading = _read_control(force=True)
    return {"ok": bool(reading.get("ok")),
            "detail": ("Open Design billing meter refreshed from the saved control login"
                       if reading.get("ok") else reading.get("error") or "Open Design billing meter remains unavailable")}


def render_opendesign(reading: dict) -> list[str]:
    """Real credits and reset, separate wallet balances, and explicit stale or sign-in reasons."""
    from oc_usage import when
    title = "🎨 Open Design" + api.account_suffix(reading)
    if reading.get("stale"):
        title += "  ⚠️ STALE — historical reading, NOT current quota"
    if not reading.get("ok") and not reading.get("stale"):
        return [f"{title}: {reading.get('status') or 'unavailable'}: {reading.get('error')}",
                *(f"   note: {note}" for note in reading.get("notes") or [])]
    lines = [title, *api.source_lines(reading)]
    for window in reading.get("windows") or []:
        reset = window.get("resets_at")
        reset_text = ("recorded reset " if reading.get("stale") else "resets ") + when(reset) \
            if reset is not None else "reset not reported"
        lines.append(f"   {window.get('label')}: {api.fmt_count(window.get('used'))} / "
                     f"{api.fmt_count(window.get('limit'))} credits used "
                     f"({api.fmt_percent(window.get('percent_used'))}) · "
                     f"{api.fmt_count(window.get('remaining'))} credits left · {reset_text}")
        pace = api.pace_line(window)
        if pace:
            lines.append(f"      {pace}")
    for balance in reading.get("balances") or []:
        lines.append(f"   {balance.get('label')}: {api.fmt_money(balance.get('remaining'))} left")
    return lines


# @beacon[
#   id=oc-usage-opendesign@opendesign_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Read the saved Vela prod control login in memory; discover the current workspace and fetch DeepSeek Flash funding windows plus separate subscription and recharge wallet balances. Reuse the shared last-good cache and backoff; returned windows alone are meters and rejected logins name the full Vela sign-in command. Never writes credentials or calls a model.,
# ]
def opendesign_usage(**kwargs: Any) -> dict:
    """Read actual Coding Plan windows through the shared provider and meter-wake seam."""
    return api.read_provider("opendesign", **kwargs)


api.register_provider({
    "id": "opendesign", "url": CURRENT_URL, "read": _read_control,
    "registry_only": True,  # This local login has no implicit OpenCode active-credential reading.
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": USER_AGENT},
    "parse": parse_opendesign, "render": render_opendesign,
    "source": "Open Design funding-check + billing summary · saved Vela control login",
    "cache": "opendesign-usage",
    "wake": {"what": "reread the saved Vela control login and retry read-only billing",
             "due": wake_due, "run": wake_run, "ttl": 60, "cooldown": 300},
})
