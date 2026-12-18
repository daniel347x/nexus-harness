"""Open Design's Coding Plan windows and separate account wallet, read directly at the act.

Reads the saved Vela prod control login in memory, discovers the current workspace,
and queries the funding-check for DeepSeek V4.1 Flash plus the account wallet summary.
Control-key readings explicitly carry ``bound_to_opencode_key=False`` because OpenCode
infers with its own saved Cloud API key, not the Vela control login.
"""
from __future__ import annotations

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
    """One direct GET without redirects; neither response bodies nor request details become errors."""
    try:
        request = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.build_opener(_NoRedirect()).open(request) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        status, retry = error.code, api._retry_after((error.headers or {}).get("Retry-After"))
        error.close()
        if status in (401, 403):
            raise api.AuthNeededError(f"Open Design control login rejected (HTTP {status}); {SIGN_IN}") from None
        raise api.UsageHTTPError(status, retry_after=retry) from None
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
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise api.AuthNeededError(
            f"Open Design control login file is unreadable ({type(error).__name__}); {SIGN_IN}"
        ) from None
    if not isinstance(key, str) or not key.strip():
        state = "pending" if isinstance(profile, dict) and profile.get("pendingLogin") else "missing"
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
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value) is not None:
        return int(value)
    raise api.ProviderError("Open Design returned invalid Coding Plan credits")


def _money(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", value) is not None:
        number = float(value)
        return number if math.isfinite(number) else None
    return None


def _fetch_billing(fetch: Callable, headers: dict) -> dict:
    """Discover the current workspace, read model-specific windows, and fetch wallet summary."""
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
    except api.UsageHTTPError as error:
        if error.status in (401, 403):
            raise api.AuthNeededError(
                f"Open Design control login rejected (HTTP {error.status}); {SIGN_IN}") from None
        raise
    result: dict[str, Any] = {"funding": funding}
    try:
        result["summary"] = fetch(SUMMARY_URL, headers)
    except Exception as error:  # noqa: BLE001 - report explicit wallet failure alongside windows
        result["summary_error"] = f"wallet: not known ({api._safe_error(error)})"
    return result


# @beacon[
#   id=oc-usage-opendesign@parse_opendesign,
#   slice_labels=opc-pool-choice,opc-provider-billing,
#   kind=ast,
#   comment=Fail-closed parser for Open Design funding-check and billing summary: requires schemaVersion == 1, fundingCheck in ('available', 'insufficient'), bool codingPlan.eligible, funding in ('coding_plan', 'wallet', 'gateway'), and >= 1 valid window with limitCredits > 0 and 0 <= remainingCredits <= limitCredits; distinguishes a valid-schema ineligible/no-plan response (eligible=false, empty windows, modelCovered null/false) with an explicit secret-free diagnostic while still failing closed, and records bound_to_opencode_key explicitly (False for control-key reads).,
# ]
def parse_opendesign(body: Any, *, bound_to_opencode_key: bool = False) -> dict:
    """Normalize Coding Plan windows fail-closed; never guess dollars or a synthetic month."""
    funding = body.get("funding") if isinstance(body, dict) else None
    plan = funding.get("codingPlan") if isinstance(funding, dict) else None
    if (not isinstance(plan, dict) or type(funding.get("schemaVersion")) is not int
            or funding.get("schemaVersion") != 1 or funding.get("modelId") != MODEL
            or _date(funding.get("generatedAt")) is None or _date(plan.get("generatedAt")) is None
            or type(plan.get("eligible")) is not bool
            or plan.get("tier") not in (None, "go", "plus", "pro", "max")
            or funding.get("funding") not in ("coding_plan", "wallet", "gateway")
            or funding.get("fundingCheck") not in ("available", "insufficient")
            or not isinstance(plan.get("windows"), list)):
        raise api.ProviderError("Open Design returned an invalid Coding Plan response")
    if (plan["eligible"] is False and not plan["windows"]
            and (funding.get("modelCovered") is None or funding.get("modelCovered") is False)):
        bits = [
            "eligible=false",
            f"funding={funding['funding']}",
            f"fundingCheck={funding['fundingCheck']}",
        ]
        raw_reason = funding.get("billingReason")
        if isinstance(raw_reason, str) and re.fullmatch(r"[a-z0-9_.-]{1,64}", raw_reason):
            bits.append(f"billingReason={raw_reason}")
        raise api.ProviderError(f"Open Design reports no active Coding Plan ({', '.join(bits)})")
    if type(funding.get("modelCovered")) is not bool:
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

    notes: list[str] = []
    if not any(window["seconds"] >= 28 * 86400 for window in windows):
        notes.append("no monthly Coding Plan window returned by provider")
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
        notes.append(str(body["summary_error"]))

    provider_data: dict[str, Any] = {
        "funding": funding["funding"],
        "funding_check": funding["fundingCheck"],
        "model_covered": funding["modelCovered"],
        "eligible": plan["eligible"],
        "bound_to_opencode_key": bool(bound_to_opencode_key),
        "reset_modes": resets,
        "wallet_total_usd": wallet,
        "wallet_period_start": _date(summary.get("subscriptionCurrentPeriodStart")),
        "wallet_period_end": _date(summary.get("subscriptionCurrentPeriodEnd")),
    }
    if body.get("summary_error"):
        provider_data["wallet_error"] = str(body["summary_error"])
    return {
        "windows": windows,
        "balances": balances,
        "plan": plan["tier"],
        "wallet_enabled": bool(wallet and wallet > 0),
        "provider_data": provider_data,
        "notes": notes,
    }


def _read_control(*, credential_id=None, fetch=None, now=None, credential_get=None,
                  account=None, config_path: Path | None = None) -> dict:
    """Perform one direct uncached read with the saved Vela prod control login."""
    del credential_id, credential_get
    spec = api.PROVIDERS["opendesign"]
    public = api._account(label=account, identity="local Vela prod profile",
                          binding="saved Vela prod control login")
    fixed_now = now is not None
    current = time.time() if now is None else now
    try:
        key = _control_key(config_path)
        headers = spec["headers"](key)
        body = _fetch_billing(fetch or _get_json, headers)
        parsed = parse_opendesign(body, bound_to_opencode_key=False)
        observed_at = current if fixed_now else time.time()
        return api._success(spec, public, parsed, observed_at)
    except Exception as error:  # noqa: BLE001 - secret-free failure reading
        observed_at = current if fixed_now else time.time()
        error_status = (error.status if isinstance(error, api.UsageHTTPError)
                        and isinstance(error.status, int) and not isinstance(error.status, bool) else None)
        status = "auth_needed" if isinstance(error, api.AuthNeededError) or error_status in (401, 403) else "not_known"
        return api._base_reading(spec, public, api._safe_error(error),
                                 status=status, error_status=error_status, observed_at=observed_at)


def render_opendesign(reading: dict) -> list[str]:
    """Render live credits, resets, separate wallet balances, and explicit failure reasons."""
    title = "🎨 Open Design" + api.account_suffix(reading)
    if not reading.get("ok"):
        return [f"{title}: {reading.get('status') or 'not_known'}: {reading.get('error')}",
                *(f"   note: {note}" for note in reading.get("notes") or [])]
    lines = [title, *api.source_lines(reading)]
    for window in reading.get("windows") or []:
        reset = window.get("resets_at")
        reset_text = ("resets " + api.when(reset)) if reset is not None else "reset not reported"
        lines.append(f"   {window.get('label')}: {api.fmt_count(window.get('used'))} / "
                     f"{api.fmt_count(window.get('limit'))} credits used "
                     f"({api.fmt_percent(window.get('percent_used'))}) · "
                     f"{api.fmt_count(window.get('remaining'))} credits left · {reset_text}")
    for balance in reading.get("balances") or []:
        lines.append(f"   {balance.get('label')}: {api.fmt_money(balance.get('remaining'))} left")
    return lines


# @beacon[
#   id=oc-usage-opendesign@opendesign_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Direct stateless read of Open Design Coding Plan windows and separate wallet using the saved Vela prod control login in memory (marked bound_to_opencode_key=False); zero cache, flock, last_good fallback, or wake.,
# ]
def opendesign_usage(**kwargs: Any) -> dict:
    """Read actual Coding Plan windows directly at the act."""
    return api.read_provider("opendesign", **kwargs)


api.register_provider({
    "id": "opendesign",
    "url": CURRENT_URL,
    "read": _read_control,
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": USER_AGENT},
    "parse": parse_opendesign,
    "render": render_opendesign,
    "source": "Open Design funding-check + billing summary · saved Vela control login",
})
