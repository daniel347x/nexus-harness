#!/usr/bin/env python3
"""oc_usage.py — provider-owned usage meter CLI.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh usage
    bash …/oc.sh usage --verbose
    bash …/oc.sh usage --json
    bash …/oc.sh usage --provider claude
    bash …/oc.sh usage --account work
    bash …/oc.sh usage --provider chatgpt [--account LABEL] [--json]
    bash …/oc.sh usage --provider chatgpt --list-accounts [--json]
    bash …/oc.sh usage --provider grok --renew [--json]

Usage reads follow each owning provider or store path without read-time credential
renewal or detached renewal processes. Claude's bound network reader shares a locked
60 s disk memo per exact token, including failures; injected fetches bypass the memo.
Native authentication checks remain separate from that memo:
  • Claude Max (F1): verifies engine identity via ``claude_headless.accounts.auth_status``
    and ``validate_engine_auth``, calls ``read_bound_usage_and_profile`` for the bound
    ``/api/oauth/profile`` and ``/api/oauth/usage`` answer on the same stored token, verifies
    enrolled email identity and billing scope, and reads the selected login strictly
    from ``Room(store).login_selection()`` in ``engine.sqlite3``.
  • ChatGPT / Codex: reads the enrolled account's ``<codex_home>/auth.json`` access
    token in memory only and performs one direct GET to ``wham/usage``. Expired or
    rejected (401/403) tokens return ``auth_needed`` instructing ``codex login``.
  • API-key, Grok, Neon, and ledger providers: delegate directly to ``oc_usage_api``
    and each registered ``oc_usage_<provider>.py`` module.
  • ``--provider grok --renew``: the one explicit R19 refresh act, delegating strictly
    to ``oc_usage_grok.refresh``. Every other provider refuses ``--renew`` with exit 2
    naming its own explicit owner act.
"""
from __future__ import annotations

import argparse
import base64
from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_api  # noqa: E402
from oc_usage_api import (  # noqa: E402, F401 - re-exported for callers
    UsageHTTPError,
    _as_of,
    _epoch,
    _request_json,
    _retry_after,
    http_json,
    when,
)
# Provider module imports register each adapter in oc_usage_api.PROVIDERS.
import oc_usage_kimi  # noqa: E402, F401
import oc_usage_zai  # noqa: E402, F401
import oc_usage_go  # noqa: E402, F401
import oc_usage_grok  # noqa: E402, F401
import oc_usage_openrouter  # noqa: E402, F401
import oc_usage_ollama  # noqa: E402, F401
import oc_usage_opendesign  # noqa: E402, F401
import oc_usage_cmdcode  # noqa: E402, F401
import oc_usage_neon  # noqa: E402, F401
import oc_usage_ledger  # noqa: E402, F401

CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
CLAUDE_SOURCE = "api/oauth/usage · bound F1 Claude profile+usage"
CHATGPT_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CHATGPT_SOURCE = "wham/usage · direct Codex login"

Fetch = Callable[[str, dict], Any]


def _chatgpt_accounts():
    """Lazy import of chatgpt_accounts (decoupled from non-ChatGPT callers)."""
    import chatgpt_accounts
    return chatgpt_accounts


def _subscriptions():
    """Lazy import of oc_subscriptions (decoupled from non-registry callers)."""
    import oc_subscriptions
    return oc_subscriptions


def _finite_number(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


def jwt_exp(token: str) -> float | None:
    """Decode the JWT exp claim in memory without validating signature or logging the token."""
    try:
        payload = token.split(".")[1]
        raw = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        exp = raw.get("exp") if isinstance(raw, dict) else None
        return _finite_number(exp)
    except Exception:  # noqa: BLE001
        return None


def _live_window_elapsed(percent_used: Any, resets_at: Any, seconds: Any, now: float | None = None) -> str | None:
    """Pure read-only display helper from live reported percent, reset timestamp, and window duration."""
    pct = _finite_number(percent_used)
    dur = _finite_number(seconds)
    reset = _epoch(resets_at)
    if pct is None or dur is None or dur <= 0 or reset is None:
        return None
    current = time.time() if now is None else float(now)
    remaining_s = reset - current
    if remaining_s <= 0 or remaining_s >= dur:
        return None
    elapsed_pct = ((dur - remaining_s) / dur) * 100.0
    return f"{elapsed_pct:.0f}% of window elapsed"


# ------------------------------------------------------------------------------------ Claude Max (F1)

def _read_login_selection(*, store: Any = None, room: Any = None) -> tuple[dict[str, Any] | None, str | None]:
    """Read Claude login_selection strictly through Room(store).login_selection() (never a JSON file)."""
    if room is not None:
        ans = room.login_selection()
    elif store is not None:
        from engine.room import Room
        ans = Room(store).login_selection()
    else:
        from engine.room import Room
        from engine.store import Store, StoreError
        try:
            reader = Store.reader()
        except (StoreError, OSError) as exc:
            return None, f"{type(exc).__name__}: {exc}"
        try:
            ans = Room(reader).login_selection()
        finally:
            reader.close()
    if not isinstance(ans, dict) or ans.get("ok") is not True:
        detail = ans.get("error") or ans.get("code") or "unreadable" if isinstance(ans, dict) else "invalid Room answer"
        return None, str(detail)
    data = ans.get("data")
    return (dict(data) if isinstance(data, Mapping) else None), None


def _claude_failure(
    error: str,
    *,
    status: str = "not_known",
    account: dict[str, Any] | None = None,
    observed_at: float | None = None,
    needs_login: bool = False,
    not_enrolled: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "status": status,
        "source": CLAUDE_SOURCE,
        "account": account or {"label": None, "identity": None, "scope": None, "active": None},
        "plan": None,
        "windows": [],
        "opus_separate": None,
        "extra_usage_enabled": None,
        "extra_usage": None,
        "metrics": None,
        "observed_at": observed_at,
        "age_seconds": None,
        "stale": False,
        "error": error,
        "notes": [],
    }
    if needs_login:
        out["needs_login"] = True
    if not_enrolled:
        out["not_enrolled"] = True
    return out


# @beacon[
#   id=oc-usage@claude_extra_usage,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Pure normalization of live Claude extra_usage and spend fields into minor-unit cap headroom; rejects booleans and keeps unreported prepaid balance explicitly None.,
# ]
def _claude_extra_usage(data: Mapping[str, Any]) -> dict[str, Any]:
    """Subscription usage credits in provider minor currency units, never confused with a prepaid balance."""
    raw = data.get("extra_usage")
    raw = raw if isinstance(raw, Mapping) else {}
    extra: dict[str, Any] = {
        k: raw.get(k)
        for k in (
            "is_enabled", "monthly_limit", "used_credits", "utilization", "currency",
            "decimal_places", "disabled_reason", "user_disabled", "spend_limit_reached",
            "credits_ever_enabled", "daily", "weekly",
        )
    }
    spend = data.get("spend")
    spend = spend if isinstance(spend, Mapping) else {}
    limit = spend.get("limit") if isinstance(spend.get("limit"), Mapping) else {}
    used = spend.get("used") if isinstance(spend.get("used"), Mapping) else {}
    for key, value in (
        ("is_enabled", spend.get("enabled")),
        ("monthly_limit", limit.get("amount_minor")),
        ("used_credits", used.get("amount_minor")),
        ("currency", limit.get("currency") or used.get("currency")),
        ("decimal_places", limit.get("exponent") if limit else used.get("exponent")),
        ("disabled_reason", spend.get("disabled_reason")),
    ):
        if extra[key] is None:
            extra[key] = value
    cap = _finite_number(extra["monthly_limit"])
    consumed = _finite_number(extra["used_credits"])
    extra["monthly_limit"] = cap if cap is not None and cap >= 0 else None
    extra["used_credits"] = consumed if consumed is not None and consumed >= 0 else None
    extra["monthly_remaining"] = (
        max(0.0, extra["monthly_limit"] - extra["used_credits"])
        if extra["monthly_limit"] is not None and extra["used_credits"] is not None
        else None
    )
    balance = spend.get("balance")
    bal_minor = _finite_number(balance.get("amount_minor")) if isinstance(balance, Mapping) else None
    extra["prepaid_balance"] = (
        {k: balance.get(k) for k in ("amount_minor", "currency", "exponent")}
        if isinstance(balance, Mapping) and bal_minor is not None and bal_minor >= 0
        else None
    )
    return extra


def _fmt_minor(amount_minor: Any, currency: str | None, decimal_places: Any) -> str:
    val = _finite_number(amount_minor)
    if val is None:
        return "?"
    exp = decimal_places if type(decimal_places) is int and 0 <= decimal_places <= 6 else 2
    major = val / (10 ** exp)
    cur = currency if isinstance(currency, str) and currency.strip() else "USD"
    return f"{cur} {major:,.{exp}f}"


def _extra_usage_line(extra: Mapping[str, Any] | None) -> str:
    """Pure formatter for normalized Claude extra_usage fields (no balance invention)."""
    if not isinstance(extra, Mapping) or extra.get("is_enabled") is None:
        return "extra usage: unknown"
    if extra.get("is_enabled") is False:
        reason = extra.get("disabled_reason")
        return f"extra usage: off ({reason})" if reason else "extra usage: off"
    cur = extra.get("currency") if isinstance(extra.get("currency"), str) else "USD"
    exp = extra.get("decimal_places") if type(extra.get("decimal_places")) is int else 2
    parts = ["extra usage: on"]
    cap = extra.get("monthly_limit")
    used = extra.get("used_credits")
    rem = extra.get("monthly_remaining")
    if cap is not None and used is not None:
        parts.append(f"used {_fmt_minor(used, cur, exp)} of {_fmt_minor(cap, cur, exp)}")
        parts.append(f"headroom {_fmt_minor(rem, cur, exp)}" if rem is not None else "headroom unknown")
    elif cap is None and used is not None:
        parts.append(f"used {_fmt_minor(used, cur, exp)} (no monthly cap)")
    else:
        parts.append("headroom unknown")
    bal = extra.get("prepaid_balance")
    if isinstance(bal, Mapping) and _finite_number(bal.get("amount_minor")) is not None:
        parts.append(
            "prepaid balance "
            + _fmt_minor(bal.get("amount_minor"), bal.get("currency") or cur, bal.get("exponent"))
        )
    else:
        parts.append("prepaid balance unknown")
    if extra.get("spend_limit_reached") is True:
        parts.append("spend limit reached")
    if extra.get("user_disabled") is True:
        parts.append("user disabled")
    if extra.get("disabled_reason"):
        parts.append(f"disabled: {extra['disabled_reason']}")
    return " · ".join(parts)


def _claude_five_hour(percent: Any, resets_at: Any) -> dict[str, Any] | None:
    """Project only provider-reported five-hour quota and reset; reject booleans and empty shapes."""
    pct = _finite_number(percent)
    if pct is None or not 0 <= pct <= 100:
        pct = None
    reset = _epoch(resets_at) if type(resets_at) in (str, int, float) else None
    if reset is None:
        resets_at = None
    if pct is None and resets_at is None:
        return None
    return {"label": "five-hour", "kind": "five_hour", "seconds": 18000, "percent": pct, "resets_at": resets_at}


def _extract_claude_windows(data: Mapping[str, Any]) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Extract live Claude quota windows from `/api/oauth/usage` with strict type validation."""
    if not isinstance(data, Mapping):
        return None, "usage endpoint returned no quota object"
    windows: list[dict[str, Any]] = []
    short: dict[str, Any] | None = None
    shares = {s.get("limit_index"): s for s in data.get("weekly_scoped_shares") or [] if isinstance(s, Mapping)}
    for i, lim in enumerate(data.get("limits") or []):
        if not isinstance(lim, Mapping):
            continue
        kind = lim.get("kind")
        if kind == "five_hour":
            candidate = _claude_five_hour(lim.get("percent"), lim.get("resets_at"))
            if candidate and (short is None or short["percent"] is None):
                short = candidate
            continue
        raw_pct = lim.get("percent")
        pct = _finite_number(raw_pct) if raw_pct is not None else None
        if raw_pct is not None and (pct is None or pct < 0):
            return None, "usage endpoint returned invalid limit percentage"
        if kind == "weekly_all":
            row: dict[str, Any] = {
                "label": "weekly", "kind": kind, "seconds": 604800,
                "percent": pct, "resets_at": lim.get("resets_at"),
            }
        elif kind == "weekly_scoped":
            raw_scope = lim.get("scope")
            if raw_scope is not None and not isinstance(raw_scope, Mapping):
                return None, "usage endpoint returned malformed quota scope object"
            scope = raw_scope or {}
            raw_model = scope.get("model")
            if raw_model is not None and not isinstance(raw_model, Mapping):
                return None, "usage endpoint returned malformed quota model object"
            model_obj = raw_model or {}
            model = model_obj.get("display_name") or (scope.get("surface") or "scoped")
            model_id = model_obj.get("id") or model_obj.get("name")
            row = {
                "label": f"{model} weekly", "kind": kind, "scope": "model", "model": model,
                "seconds": 604800, "percent": pct, "resets_at": lim.get("resets_at"),
                **({"model_id": model_id} if model_id else {}),
            }
        else:
            row = {"label": str(kind or "?"), "kind": kind, "percent": pct, "resets_at": lim.get("resets_at")}
        share = shares.get(i)
        if kind == "weekly_scoped" and share:
            row["allowance_percent_of_weekly"] = share.get("allowance_percent_of_weekly")
            row["used_percent_of_weekly"] = share.get("used_percent_of_weekly")
        windows.append(row)
    if not any(w["kind"] in ("weekly_all", "seven_day") for w in windows):
        week = data.get("seven_day")
        if isinstance(week, Mapping):
            raw_util = week.get("utilization")
            pct = _finite_number(raw_util) if raw_util is not None else None
            if raw_util is not None and (pct is None or pct < 0):
                return None, "usage endpoint returned invalid seven_day utilization"
            windows.append({
                "label": "weekly", "kind": "seven_day", "seconds": 604800,
                "percent": pct, "resets_at": week.get("resets_at"),
            })
    named_short = data.get("five_hour")
    if isinstance(named_short, Mapping) and (short is None or short["percent"] is None):
        candidate = _claude_five_hour(named_short.get("utilization"), named_short.get("resets_at"))
        if candidate and (short is None or candidate["percent"] is not None):
            short = candidate
    if short is not None:
        windows.append(short)
    if not windows:
        return None, "usage endpoint returned no quota windows"
    return windows, None


# @beacon[
#   id=oc-usage@claude_usage,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=F1 Claude usage reader for one enrolled account: verifies native auth and passes its loginExpiresAt verbatim to the bound reader, carrying typed access on the answer. Lapsed maps to not_known with needs_login False, grant_expired to auth_needed; neither sends an expired token. Current and not_known retain live identity/scope checks, metrics, extra_usage and the shared 60 s memo without renewal or fallback paths.,
# ]
def claude_usage(
    entry: Mapping[str, Any],
    *,
    fetch: Any = None,
    now: float | None = None,
    auth_runner: Any = None,
    selected: bool | None = None,
    expected_scope: str | None = None,
) -> dict[str, Any]:
    """Map the bound reader's typed access into usage vocabulary without interpreting lapse from error text."""
    from allocator_providers import is_opus_scoped_window
    from claude_headless import accounts

    current = time.time() if now is None else float(now)
    if not isinstance(entry, Mapping) or not entry.get("label") or not entry.get("identity"):
        return _claude_failure("Claude reading requires an explicit enrolled account entry", observed_at=current)
    label = str(entry["label"])
    expected_identity = str(entry["identity"])
    config_dir = entry.get("config_dir")
    enrolled_scope = expected_scope if expected_scope is not None else entry.get("scope")
    account_meta = {
        "label": label,
        "identity": expected_identity,
        "scope": enrolled_scope,
        "active": selected,
    }

    folder_arg = None if accounts.is_default_config_dir(config_dir) else str(config_dir)
    try:
        auth = accounts.auth_status(folder_arg, runner=auth_runner)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        return _claude_failure(
            f"Claude account {label}: engine auth status failed ({detail})",
            status="not_known",
            account=account_meta,
            observed_at=current,
        )

    ok_auth, observed_ident, fail_reason = accounts.validate_engine_auth(auth, expected_identity=expected_identity)
    if not ok_auth or observed_ident is None:
        logged_out = fail_reason == "logged_out"
        return _claude_failure(
            f"Claude account {label}: engine auth check failed ({fail_reason})",
            status="auth_needed" if logged_out else "not_known",
            account=account_meta,
            observed_at=current,
            needs_login=logged_out,
        )

    bound = accounts.read_bound_usage_and_profile(
        config_dir, login_expires_at=auth.get("loginExpiresAt"), fetch=fetch,
    )
    access = bound.get("access")

    def failed(message, **kwargs):
        answer = {**_claude_failure(message, **kwargs), "access": access}
        if access == "lapsed":
            answer["needs_login"] = False
        return answer

    if access == "lapsed":
        return failed(
            f"access token lapsed at {bound.get('access_expires_at')}; quota reads resume after "
            "Claude Code's next use of this login; no sign-in needed",
            status="not_known", account=account_meta, observed_at=current, needs_login=False,
        )
    if access == "grant_expired":
        return failed(
            f"Claude account {label} needs login: login grant expired and the stored access token lapsed",
            status="auth_needed", account=account_meta, observed_at=current, needs_login=True,
        )
    if bound.get("auth_refused"):
        detail = bound.get("profile_error") or bound.get("usage_error") or "HTTP 401/403"
        return failed(
            f"Claude account {label} needs login: provider refused stored OAuth ({detail})",
            status="auth_needed",
            account=account_meta,
            observed_at=current,
            needs_login=True,
        )
    if not bound.get("profile_ok"):
        prof_err = str(bound.get("profile_error") or "unknown")
        if prof_err.startswith("credential_unreadable:"):
            return failed(
                f"Claude account {label} needs login: missing or unreadable stored OAuth credential",
                status="auth_needed",
                account=account_meta,
                observed_at=current,
                needs_login=True,
            )
        return failed(
            f"Claude account {label}: provider profile read failed ({prof_err})",
            status="not_known",
            account=account_meta,
            observed_at=current,
        )

    if bound.get("profile_identity") != expected_identity:
        return failed(
            f"Claude account {label}: provider profile email identity does not match enrolled account",
            status="not_known",
            account=account_meta,
            observed_at=current,
        )
    observed_scope = bound.get("scope")
    if not isinstance(enrolled_scope, str) or not enrolled_scope:
        return failed(
            f"Claude account {label}: no enrolled billing scope recorded",
            status="not_known",
            account=account_meta,
            observed_at=current,
        )
    if observed_scope != enrolled_scope:
        return failed(
            f"Claude account {label}: billing scope mismatch (observed {observed_scope!r} != enrolled {enrolled_scope!r})",
            status="not_known",
            account=account_meta,
            observed_at=current,
        )

    if not bound.get("usage_ok"):
        return failed(
            f"Claude account {label}: usage endpoint failed ({bound.get('usage_error')})",
            status="not_known",
            account=account_meta,
            observed_at=current,
        )

    usage_payload = bound.get("usage")
    metrics = accounts.parse_usage_metrics(usage_payload)
    if metrics is None:
        return failed(
            f"Claude account {label}: usage endpoint returned incomplete or invalid quota metrics",
            status="not_known",
            account=account_meta,
            observed_at=current,
        )
    windows, win_err = _extract_claude_windows(usage_payload)
    if win_err or not windows:
        return failed(
            f"Claude account {label}: {win_err or 'no quota windows returned'}",
            status="not_known",
            account=account_meta,
            observed_at=current,
        )

    extra = _claude_extra_usage(usage_payload)
    opus_scoped = any(is_opus_scoped_window(w) for w in windows)
    return {
        "ok": True,
        "status": "ok",
        "source": CLAUDE_SOURCE,
        "access": access,
        "account": {
            "label": label,
            "identity": expected_identity,
            "scope": observed_scope,
            "active": selected,
        },
        "plan": auth.get("subscriptionType"),
        "windows": windows,
        "opus_separate": bool(usage_payload.get("seven_day_opus")) or opus_scoped,
        "extra_usage_enabled": extra.get("is_enabled") is True,
        "extra_usage": extra,
        "metrics": metrics,
        "observed_at": current,
        "age_seconds": 0,
        "stale": False,
        "error": None,
        "notes": [],
    }


# @beacon[
#   id=oc-usage@account_usage,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=Pinned F1 Claude account reader: resolves enrollment through accounts.read_registry/enrolled_entries and selected login through Room.login_selection(), then calls claude_usage with the bound reader's shared 60 s memo; no host-frame or selector-file fallback.,
# ]
def account_usage(
    label: str | None = None,
    *,
    fetch: Any = None,
    now: float | None = None,
    registry_path: Path | None = None,
    store: Any = None,
    room: Any = None,
    auth_runner: Any = None,
) -> dict[str, Any]:
    """Read one enrolled or Room-selected Claude account via claude_usage and its bound reader's shared 60 s memo."""
    from claude_headless import accounts

    current = time.time() if now is None else float(now)
    registry = accounts.read_registry(registry_path)
    entries = accounts.enrolled_entries(registry)
    by_label = {entry["label"]: entry for entry in entries}
    selection, sel_err = _read_login_selection(store=store, room=room)

    if label is None:
        if sel_err is not None:
            return _claude_failure(
                f"selected Claude login is not known ({sel_err})",
                status="not_known",
                observed_at=current,
            )
        if selection is None:
            return _claude_failure(
                "selected Claude login is not recorded",
                status="not_known",
                observed_at=current,
            )
        sel_label = selection.get("label")
        entry = by_label.get(sel_label) if isinstance(sel_label, str) else None
        if entry is None:
            return _claude_failure(
                f"selected Claude login {sel_label!r} is not in the enrollment registry",
                status="not_known",
                account={"label": sel_label, "identity": selection.get("identity"), "scope": selection.get("scope"), "active": True},
                observed_at=current,
            )
        if selection.get("identity") != entry["identity"]:
            return _claude_failure(
                f"selected Claude login {sel_label!r} identity disagrees with enrollment registry",
                status="not_known",
                account={"label": sel_label, "identity": entry["identity"], "scope": entry.get("scope"), "active": True},
                observed_at=current,
            )
        if selection.get("config_dir") and selection.get("config_dir") != entry["config_dir"]:
            return _claude_failure(
                f"selected Claude login {sel_label!r} folder disagrees with enrollment registry",
                status="not_known",
                account={"label": sel_label, "identity": entry["identity"], "scope": entry.get("scope"), "active": True},
                observed_at=current,
            )
        sel_scope = selection.get("scope")
        if entry.get("scope") and sel_scope and sel_scope != entry["scope"]:
            return _claude_failure(
                f"selected Claude login {sel_label!r} scope disagrees with enrollment registry",
                status="not_known",
                account={"label": sel_label, "identity": entry["identity"], "scope": entry.get("scope"), "active": True},
                observed_at=current,
            )
        return claude_usage(
            entry,
            fetch=fetch,
            now=current,
            auth_runner=auth_runner,
            selected=True,
            expected_scope=sel_scope or entry.get("scope"),
        )

    if not accounts.valid_label(label) or label not in by_label:
        return _claude_failure(
            f"Claude account {label} is not enrolled; run oc.sh claude_accounts enroll {label} --email EMAIL",
            status="auth_needed",
            account={"label": label, "identity": None, "scope": None, "active": False if sel_err is None else None},
            observed_at=current,
            needs_login=True,
            not_enrolled=True,
        )
    is_selected = None if sel_err is not None else (selection is not None and selection.get("label") == label)
    return claude_usage(
        by_label[label],
        fetch=fetch,
        now=current,
        auth_runner=auth_runner,
        selected=is_selected,
    )


# @beacon[
#   id=oc-usage@claude_accounts_usage,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Read enrolled Claude accounts in enrollment order through claude_usage and the bound reader's shared 60 s memo, marking the Room.login_selection() account as selected; no detached renewal or legacy selector file.,
# ]
def claude_accounts_usage(
    *,
    fetch: Any = None,
    now: float | None = None,
    registry_path: Path | None = None,
    store: Any = None,
    room: Any = None,
    auth_runner: Any = None,
) -> list[dict[str, Any]]:
    """Read enrolled Claude accounts in enrollment order via the bound reader's shared 60 s memo."""
    from claude_headless import accounts

    current = time.time() if now is None else float(now)
    registry = accounts.read_registry(registry_path)
    entries = accounts.enrolled_entries(registry)
    selection, sel_err = _read_login_selection(store=store, room=room)
    rows: list[dict[str, Any]] = []
    for entry in entries:
        label = entry["label"]
        is_selected = None if sel_err is not None else (selection is not None and selection.get("label") == label)
        reading = claude_usage(
            entry,
            fetch=fetch,
            now=current,
            auth_runner=auth_runner,
            selected=is_selected,
        )
        rows.append({
            "label": label,
            "selected": is_selected,
            "status": reading["status"],
            "reading": reading,
        })
    return rows


# ------------------------------------------------------------------------------------ ChatGPT / Codex

def _chatgpt_window(w: Any, now: float) -> dict[str, Any] | None:
    if not isinstance(w, Mapping):
        return None
    secs = _finite_number(w.get("limit_window_seconds"))
    if secs is not None and secs <= 0:
        secs = None
    kind = "weekly" if secs == 604800 else "rolling_5h" if secs == 18000 else "period"
    label = (
        "weekly" if secs == 604800
        else "five-hour" if secs == 18000
        else f"{round(secs / 3600)}-hour" if secs is not None
        else "window"
    )
    reset = _finite_number(w.get("reset_at"))
    if reset is None:
        after = _finite_number(w.get("reset_after_seconds"))
        if after is not None and after >= 0:
            reset = now + after
    pct = _finite_number(w.get("used_percent"))
    out: dict[str, Any] = {
        "label": label,
        "kind": kind,
        "scope": "account",
        "percent": pct,
        "resets_at": reset,
    }
    if secs is not None:
        out["seconds"] = int(secs)
    return out


def _chatgpt_payload(data: Any, now: float) -> dict[str, Any]:
    """Normalize only provider-reported quota fields; reject booleans and empty/invalid shapes."""
    if not isinstance(data, Mapping) or not isinstance(data.get("rate_limit"), Mapping):
        raise oc_usage_api.ProviderError("usage endpoint returned no rate-limit object")
    rl = data["rate_limit"]
    windows = [w for w in (_chatgpt_window(rl.get("primary_window"), now), _chatgpt_window(rl.get("secondary_window"), now)) if w]
    if not windows or not all(
        w["percent"] is not None and 0 <= w["percent"] <= 100 and w["resets_at"] is not None
        for w in windows
    ):
        raise oc_usage_api.ProviderError("usage endpoint returned no valid quota windows")
    extra = data.get("additional_rate_limits")
    for item in extra if isinstance(extra, list) else []:
        if isinstance(item, Mapping):
            name = item.get("limit_name") or item.get("metered_feature") or item.get("name") or "extra"
            nested = item.get("rate_limit") if isinstance(item.get("rate_limit"), Mapping) else {}
            for w in (_chatgpt_window(nested.get("primary_window"), now), _chatgpt_window(nested.get("secondary_window"), now)):
                if w:
                    windows.append({**w, "label": f"{name} {w['label']}", "scope": "model", "model": name})
    models = {
        name: {"available": m.get("available"), "available_at": m.get("available_at")}
        for name, m in (data.get("model_usage") or {}).items()
        if isinstance(m, Mapping)
    }
    return {
        "ok": True,
        "status": "ok",
        "plan": data.get("plan_type"),
        "windows": windows,
        "models": models,
        "limit_reached": bool(rl.get("limit_reached")),
        "source": CHATGPT_SOURCE,
        "observed_at": now,
        "age_seconds": 0,
        "stale": False,
        "error": None,
        "notes": [],
    }


def _chatgpt_failure(
    error: str,
    *,
    status: str = "not_known",
    observed_at: float | None = None,
    needs_login: bool = False,
    http_status: int | None = None,
    error_code: str = "",
    token_expires_at: float | None = None,
    account: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "status": status,
        "source": CHATGPT_SOURCE,
        "plan": None,
        "windows": [],
        "models": {},
        "limit_reached": False,
        "observed_at": observed_at,
        "age_seconds": None,
        "stale": False,
        "error": error,
        "notes": [],
    }
    if needs_login:
        out["needs_login"] = True
    if http_status is not None:
        out["http_status"] = http_status
    if error_code:
        out["error_code"] = error_code
    if token_expires_at is not None:
        out["token_expires_at"] = token_expires_at
    if account is not None:
        out["account"] = account
    return out


# @beacon[
#   id=oc-usage@chatgpt_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Direct in-memory ChatGPT/Codex usage read: reads one explicit auth.json token in memory without mutating disk, makes one direct GET to CHATGPT_USAGE_URL, and returns auth_needed on missing/expired/401/403 credentials with zero disk cache or token rotation.,
# ]
def chatgpt_usage(
    fetch: Fetch | None = None,
    auth_path: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Read one Codex auth.json token in memory and make ONE direct GET to CHATGPT_USAGE_URL."""
    current = time.time() if now is None else float(now)
    if auth_path is None:
        return _chatgpt_failure(
            "ChatGPT usage requires an explicit enrolled codex_home auth.json; run `codex login`",
            status="auth_needed",
            observed_at=current,
            needs_login=True,
        )
    try:
        auth = json.loads(Path(auth_path).read_text(encoding="utf-8"))
        tokens = auth.get("tokens") if isinstance(auth, dict) else None
        if (
            not isinstance(auth, dict)
            or auth.get("auth_mode", "chatgpt") != "chatgpt"
            or not isinstance(tokens, dict)
            or not isinstance(tokens.get("access_token"), str)
            or not tokens["access_token"].strip()
        ):
            raise ValueError("invalid auth.json")
    except Exception:  # noqa: BLE001 - never echo auth file contents
        return _chatgpt_failure(
            "no usable Codex ChatGPT login; run `codex login`",
            status="auth_needed",
            observed_at=current,
            needs_login=True,
        )

    access_token = tokens["access_token"]
    account_id = tokens.get("account_id")
    if not isinstance(account_id, str) or not account_id.strip():
        return _chatgpt_failure(
            "Codex login has no account ID; run `codex login`",
            status="auth_needed",
            observed_at=current,
            needs_login=True,
        )
    exp = jwt_exp(access_token)
    if exp is not None and exp <= current:
        return _chatgpt_failure(
            f"Codex access token expired at {when(exp, now=current)}; run `codex login`",
            status="auth_needed",
            observed_at=current,
            needs_login=True,
            token_expires_at=exp,
        )

    headers = {
        "Authorization": f"Bearer {access_token}",
        "User-Agent": "codex_cli_rs/0.161.0",
        "originator": "codex_cli_rs",
        "Accept": "application/json",
        "ChatGPT-Account-Id": account_id,
    }
    getter = http_json if fetch is None else fetch
    try:
        data = getter(CHATGPT_USAGE_URL, headers)
        reading = _chatgpt_payload(data, current)
        reading["token_expires_at"] = exp
        reading["account_key"] = hashlib.sha256(account_id.encode("utf-8")).hexdigest()
        return reading
    except UsageHTTPError as err:
        if err.status in (401, 403):
            return _chatgpt_failure(
                f"Codex token rejected ({err}); run `codex login`",
                status="auth_needed",
                observed_at=current,
                needs_login=True,
                http_status=err.status,
                error_code=err.code,
                token_expires_at=exp,
            )
        return _chatgpt_failure(
            f"ChatGPT usage endpoint failed ({err})",
            status="not_known",
            observed_at=current,
            http_status=err.status,
            error_code=err.code,
            token_expires_at=exp,
        )
    except Exception as err:  # noqa: BLE001 - secret-free failure normalization
        return _chatgpt_failure(
            f"ChatGPT usage unavailable ({oc_usage_api._safe_error(err)})",
            status="not_known",
            observed_at=current,
            token_expires_at=exp,
        )


# @beacon[
#   id=oc-usage@chatgpt_account_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Pinned ChatGPT account reader: resolves an explicit label strictly via chatgpt_accounts.account_for_label (propagating RegistryError loudly, zero default ~/.codex fallback) or OpenCode active binding when unlabelled, then performs one direct in-memory chatgpt_usage read with zero disk caches or credential writes.,
# ]
def chatgpt_account_usage(
    label: str | None = None,
    *,
    fetch: Any = None,
    now: float | None = None,
    registry_path: Path | None = None,
    get: Any = None,
) -> dict[str, Any]:
    """One enrolled ChatGPT account's direct usage reading stamped with OpenCode's live active state."""
    ca = _chatgpt_accounts()
    current = time.time() if now is None else float(now)
    if label is not None:
        account = ca.account_for_label(label, path=registry_path)
        registry = ca.load_registry(registry_path)
        active = ca.opencode_active(get)
        reading = chatgpt_usage(fetch=fetch, auth_path=account.auth_path, now=current)
        reading["account"] = ca.account_stamp(account, active, registry)
        return reading

    registry = ca.load_registry(registry_path)
    if registry is None:
        raise ca.RegistryError(
            "no ChatGPT account registry; enroll accounts in chatgpt-accounts.json"
        )
    active = ca.opencode_active(get)
    bound = ca.active_binding(registry, active)
    if bound["label"] is None:
        if bound["known"] and bound["credential_id"]:
            reason = f"OpenCode's active OpenAI credential {bound['credential_id']} is not bound to a configured label"
        else:
            reason = str(bound.get("detail") or "OpenCode's active OpenAI account is unknown")
        error = (
            f"cannot tell which configured ChatGPT account OpenCode is using: {reason}; "
            "not reading any configured account (run `oc.sh usage --provider chatgpt --list-accounts`)"
        )
        return _chatgpt_failure(
            error,
            status="not_known",
            observed_at=current,
            account=ca.account_stamp(active=active, registry=registry, detail=reason),
        )
    account = registry[bound["label"]]
    reading = chatgpt_usage(fetch=fetch, auth_path=account.auth_path, now=current)
    reading["account"] = ca.account_stamp(account, active, registry)
    reading["account"]["selected_by"] = "opencode-active"
    return reading


# @beacon[
#   id=oc-usage@chatgpt_accounts_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Direct stateless read of every enrolled ChatGPT account in chatgpt-accounts.json order: loads the registry and live GET /api/integration active selection once, reads each account's auth.json via chatgpt_usage, and returns rows in the same {label, selected, status, reading} shape as claude_accounts_usage; propagates RegistryError loudly with zero caches or credential writes.,
# ]
def chatgpt_accounts_usage(
    *,
    fetch: Any = None,
    now: float | None = None,
    registry_path: Path | None = None,
    get: Any = None,
) -> list[dict[str, Any]]:
    """Direct stateless read of every enrolled ChatGPT account in registry order."""
    ca = _chatgpt_accounts()
    current = time.time() if now is None else float(now)
    registry = ca.load_registry(registry_path)
    if registry is None:
        raise ca.RegistryError(
            "no ChatGPT account registry; enroll accounts in chatgpt-accounts.json"
        )
    active = ca.opencode_active(get)
    rows: list[dict[str, Any]] = []
    for account in registry.values():
        reading = chatgpt_usage(fetch=fetch, auth_path=account.auth_path, now=current)
        stamp = ca.account_stamp(account, active, registry)
        if stamp.get("active") is True:
            stamp["selected_by"] = "opencode-active"
        reading["account"] = stamp
        rows.append({
            "label": account.label,
            "selected": stamp.get("active"),
            "status": reading["status"],
            "reading": reading,
        })
    return rows


def _primary_chatgpt_reading(rows: list[dict[str, Any]], *, now: float) -> dict[str, Any]:
    """Select the active-binding reading from supplied account rows, or report that selection as not_known."""
    active_row = next((r["reading"] for r in rows if r.get("selected") is True and isinstance(r.get("reading"), dict)), None)
    if active_row is not None:
        return active_row
    if not rows:
        return _chatgpt_failure("no enrolled ChatGPT accounts", status="not_known", observed_at=now)
    first_reading = rows[0].get("reading") if isinstance(rows[0].get("reading"), dict) else {}
    stamp = first_reading.get("account") if isinstance(first_reading.get("account"), Mapping) else {}
    active_cid = stamp.get("active_credential_id")
    if active_cid:
        reason = f"OpenCode's active OpenAI credential {active_cid} is not bound to a configured label"
    else:
        reason = str(stamp.get("detail") or "OpenCode's active OpenAI account is unknown")
    error = (
        f"cannot tell which configured ChatGPT account OpenCode is using: {reason}; "
        "no enrolled account reading is identified as active "
        "(run `oc.sh usage --provider chatgpt --list-accounts`)"
    )
    return _chatgpt_failure(
        error,
        status="not_known",
        observed_at=now,
        account={
            "label": None,
            "codex_home": None,
            "opencode_credential_id": None,
            "active": None,
            "active_credential_id": active_cid,
            "active_credential_label": stamp.get("active_credential_label"),
            "active_label": stamp.get("active_label"),
            "detail": reason,
        },
    )


# ------------------------------------------------------------------------------------ Neon accounts

def _neon_labeled_login(
    read_login: Callable[[], Any],
    id_to_label: Mapping[str, str],
) -> Callable[[], Any]:
    """Attach the enrolled label onto live antigravity.login_account() dicts when its identity is known."""
    def _reader() -> Any:
        info = read_login()
        if not isinstance(info, dict):
            return info
        if info.get("label") or ("status" in info and info.get("status") != "known"):
            return info
        ident = oc_usage_neon.identity_hash(info.get("identity"))
        label = id_to_label.get(ident) if ident else None
        return {**info, "label": f"neon:{label}"} if label else info
    return _reader


# @beacon[
#   id=oc-usage@neon_accounts_usage,
#   slice_labels=opc-basic,opc-neon-usage,opc-provider-billing,
#   kind=ast,
#   comment=Direct stateless read of enrolled Neon accounts from oc_subscriptions.load(): invokes live host quota_read at most once for the active signed-in login and emits honest signed-out not_known rows for every other enrolled login without calling host or reading any cache; appends an unenrolled live active login when unmatched and falls back to one live read when subscriptions.json is absent.,
# ]
def neon_accounts_usage(
    *,
    now: float | None = None,
    registry_path: Path | None = None,
    host: Any = None,
    run: Callable[..., Any] | None = None,
    login_account: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """Read enrolled Neon accounts from subscriptions.json: live quota for active login, signed-out status for others."""
    current = time.time() if now is None else float(now)
    registry = _subscriptions().load(registry_path)
    enrolled = [
        a for a in registry.accounts
        if a.provider == "neon" and a.enabled and a.label not in ("host", "unattributed")
    ]
    if not enrolled:
        reading = oc_usage_neon.neon_usage(now=current, host=host, run=run, login_account=login_account)
        acct = reading.get("account") if isinstance(reading.get("account"), Mapping) else {}
        return [{
            "label": acct.get("label"),
            "selected": acct.get("active"),
            "status": reading["status"],
            "reading": reading,
        }]

    read_login = login_account or oc_usage_neon._login_account
    id_to_label: dict[str, str] = {}
    for acct in enrolled:
        cred_id = (acct.credentials[0] or {}).get("id") if acct.credentials else None
        hashed = oc_usage_neon.identity_hash(cred_id)
        if hashed:
            id_to_label[hashed] = acct.label
    labeled_login = _neon_labeled_login(read_login, id_to_label)

    rows: list[dict[str, Any]] = []
    matched_active = False
    for acct in enrolled:
        cred_id = (acct.credentials[0] or {}).get("id") if acct.credentials else None
        if not cred_id:
            stamp = oc_usage_api._account(
                label=acct.label,
                identity=None,
                active=None,
                binding="Enrolled Neon account has no public identity in subscriptions.json",
            )
            reading = oc_usage_api._base_reading(
                oc_usage_api.PROVIDERS["neon"],
                stamp,
                "enrolled Neon account has no public identity in subscriptions.json; cannot match active login",
                status="not_known",
                observed_at=current,
            )
            reading["provider_data"].update(measurement="unknown", signed_in=None, validation_required=False)
        else:
            reading = oc_usage_neon.neon_usage(
                account=acct.label,
                identity=cred_id,
                now=current,
                host=host,
                run=run,
                login_account=labeled_login,
            )
        is_selected = (reading.get("account") or {}).get("active")
        if is_selected is True:
            matched_active = True
        rows.append({
            "label": acct.label,
            "selected": is_selected,
            "status": reading["status"],
            "reading": reading,
        })

    if not matched_active:
        active_id, _, _ = oc_usage_neon._login_account_parts(read_login())
        if active_id is not None and active_id not in id_to_label:
            extra = oc_usage_neon.neon_usage(now=current, host=host, run=run, login_account=labeled_login)
            acct = extra.get("account") if isinstance(extra.get("account"), Mapping) else {}
            rows.append({
                "label": acct.get("label"),
                "selected": acct.get("active"),
                "status": extra["status"],
                "reading": extra,
            })
    return rows


def _neon_single_account_usage(
    label: str,
    *,
    now: float | None = None,
    registry_path: Path | None = None,
    host: Any = None,
    run: Callable[..., Any] | None = None,
    login_account: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Read one explicitly named Neon account from subscriptions.json; unenrolled names return not_known with zero host calls."""
    current = time.time() if now is None else float(now)
    if label == "host":
        return oc_usage_neon.neon_usage(account="host", now=current, host=host, run=run, login_account=login_account)
    registry = _subscriptions().load(registry_path)
    enrolled = [
        a for a in registry.accounts
        if a.provider == "neon" and a.label not in ("host", "unattributed")
    ]
    target = next((a for a in enrolled if a.label == label), None)
    if target is None:
        stamp = oc_usage_api._account(
            label=label,
            identity=None,
            active=False,
            binding="Neon account not enrolled in subscriptions.json",
        )
        reading = oc_usage_api._base_reading(
            oc_usage_api.PROVIDERS["neon"],
            stamp,
            f"Neon account {label} is not enrolled; run oc.sh subscriptions enroll neon:{label} --identity EMAIL",
            status="not_known",
            observed_at=current,
        )
        reading["provider_data"].update(measurement="unknown", signed_in=None, validation_required=False)
        return reading
    cred_id = (target.credentials[0] or {}).get("id") if target.credentials else None
    if not cred_id:
        stamp = oc_usage_api._account(
            label=label,
            identity=None,
            active=None,
            binding="Enrolled Neon account has no public identity in subscriptions.json",
        )
        reading = oc_usage_api._base_reading(
            oc_usage_api.PROVIDERS["neon"],
            stamp,
            "enrolled Neon account has no public identity in subscriptions.json; cannot match active login",
            status="not_known",
            observed_at=current,
        )
        reading["provider_data"].update(measurement="unknown", signed_in=None, validation_required=False)
        return reading
    id_to_label = {
        hashed: a.label
        for a in enrolled
        if a.credentials and (hashed := oc_usage_neon.identity_hash((a.credentials[0] or {}).get("id")))
    }
    read_login = login_account or oc_usage_neon._login_account
    return oc_usage_neon.neon_usage(
        account=label,
        identity=cred_id,
        now=current,
        host=host,
        run=run,
        login_account=_neon_labeled_login(read_login, id_to_label),
    )


def _primary_neon_reading(rows: list[dict[str, Any]], *, now: float) -> dict[str, Any]:
    """Select the active Neon reading (selected is True) or sole unlabelled live row, else unlabelled not_known."""
    active_row = next(
        (r["reading"] for r in rows if r.get("selected") is True and isinstance(r.get("reading"), dict)),
        None,
    )
    if active_row is not None:
        return active_row
    if len(rows) == 1 and rows[0].get("label") is None and isinstance(rows[0].get("reading"), dict):
        return rows[0]["reading"]
    row_errors = list(dict.fromkeys(
        err.strip()
        for r in rows
        if isinstance(r.get("reading"), Mapping)
        and isinstance((err := r["reading"].get("error")), str)
        and err.strip()
    ))
    error = (
        f"no active Neon reading established: {'; '.join(row_errors)}"
        if row_errors
        else "no active Neon reading established"
    )
    reading = oc_usage_api._base_reading(
        oc_usage_api.PROVIDERS["neon"],
        oc_usage_api._account(
            label=None,
            identity=None,
            active=None,
            binding="No active Neon account reading established",
        ),
        error,
        status="not_known",
        observed_at=now,
    )
    reading["provider_data"].update(measurement="unknown", signed_in=None, validation_required=False)
    return reading


# ------------------------------------------------------------------------------------ Rendering

def _pct(v: Any) -> str:
    val = _finite_number(v)
    return f"{val:g}%" if val is not None else "?"


def _short_pct(v: Any) -> str:
    val = _finite_number(v)
    if val is None:
        return "?"
    return f"{val:.1f}".rstrip("0").rstrip(".") + "%"


def _claude_account_tail(reading: Mapping[str, Any]) -> str:
    account = reading.get("account") if isinstance(reading.get("account"), Mapping) else {}
    label = oc_usage_api.account_label(dict(account))
    ident = account.get("identity")
    short_id = ident[:8] if isinstance(ident, str) and ident else None
    tail = f" · account {label}"
    if short_id and short_id != label:
        tail += f" (login {short_id})"
    if account.get("active") is True:
        tail += " · selected for new work"
    return tail


def _chatgpt_account_lines(reading: Mapping[str, Any]) -> list[str]:
    account = reading.get("account")
    if not isinstance(account, Mapping):
        return ["   account: not recorded"]
    label = oc_usage_api.account_label(dict(account))
    credential = account.get("opencode_credential_id")
    lines = [
        f"   account: {label} — configured binding to "
        + (f"OpenCode credential {credential}" if credential else "no OpenCode credential id")
    ]
    if account.get("active") is True:
        state = f"ACTIVE (OpenCode credential {account.get('active_credential_id')})"
    elif account.get("active") is False:
        active_label, active_id = account.get("active_label"), account.get("active_credential_id")
        if active_label:
            state = f"NOT active — OpenCode is on {active_label} ({active_id})"
        elif active_id:
            state = f"NOT active — OpenCode's active credential {active_id} is not a configured label"
        else:
            state = "NOT active"
    else:
        state = str(account.get("detail") or "active account UNKNOWN — unreadable")
    lines.append(f"   OpenCode: {state}")
    return lines


def render_chatgpt(chatgpt: Mapping[str, Any]) -> list[str]:
    """Render one live ChatGPT reading with its explicit account provenance."""
    lines: list[str] = []
    if chatgpt.get("ok"):
        exp = chatgpt.get("token_expires_at")
        lines.append(
            f"🔋 ChatGPT plan ({chatgpt.get('plan') or '?'})"
            + ("  ⏸️ LIMIT REACHED" if chatgpt.get("limit_reached") else "")
            + (
                f"  · access token valid until {datetime.fromtimestamp(exp).astimezone().strftime('%Y-%m-%d %H:%M %Z')}"
                if _finite_number(exp) is not None
                else ""
            )
        )
        lines.append(f"   source: {chatgpt.get('source') or '?'} · {_as_of(dict(chatgpt))}")
        lines.extend(_chatgpt_account_lines(chatgpt))
        for w in chatgpt.get("windows") or []:
            rate = _live_window_elapsed(w.get("percent"), w.get("resets_at"), w.get("seconds"), chatgpt.get("observed_at"))
            rate_tail = f" · {rate}" if rate else ""
            lines.append(
                f"   {w['label']:<14}{_pct(w.get('percent')):>5}  resets {when(w.get('resets_at'))}{rate_tail}"
            )
        if not (chatgpt.get("windows") or []):
            lines.append("   no rate-limit window reported")
        for name, m in (chatgpt.get("models") or {}).items():
            if not isinstance(m, Mapping):
                continue
            state = (
                "availability unknown" if m.get("available") is None
                else "available now" if m.get("available")
                else f"NOT available until {when(m['available_at'])}" if m.get("available_at")
                else "NOT available"
            )
            lines.append(f"   {name}: {state} (no separate % reported)")
    else:
        status = chatgpt.get("status") or "not_known"
        lines.append(f"🔋 ChatGPT plan: {status}: {chatgpt.get('error')}")
        if isinstance(chatgpt.get("account"), Mapping) and chatgpt["account"].get("label"):
            lines.extend(_chatgpt_account_lines(chatgpt))
    for note in chatgpt.get("notes") or []:
        lines.append(f"   note: {note}")
    return lines


def render_chatgpt_accounts(data: Mapping[str, Any]) -> list[str]:
    """`--provider chatgpt --list-accounts` text output; reads no quota."""
    lines: list[str] = []
    where = data.get("registry") or "?"
    if not data.get("configured"):
        lines.append(f"💬 ChatGPT accounts: no registry at {where}; create one entry per native Codex login")
    else:
        lines.append(f"💬 ChatGPT accounts — {where}")
        rows = data.get("accounts") or []
        if not rows:
            lines.append("   (no accounts configured)")
        for row in rows:
            state = (
                "ACTIVE in OpenCode" if row.get("active") is True
                else "not active" if row.get("active") is False
                else "active state UNKNOWN"
            )
            lines.append(
                f"   {row.get('label')}  codex_home {row.get('codex_home') or '?'}  "
                f"{row.get('opencode_credential_id') or 'no opencode_credential_id'}  "
                f"{'auth.json present' if row.get('auth_present') else 'NO auth.json'}  {state}"
            )
    active = data.get("active") if isinstance(data.get("active"), Mapping) else {}
    if active.get("known") and active.get("credential_id"):
        if active.get("label"):
            text = (
                f"OpenCode active OpenAI account: {active['label']} (credential {active['credential_id']}"
                + (f", OpenCode label {active['credential_label']!r}" if active.get("credential_label") else "")
                + ")"
            )
        else:
            text = (
                f"OpenCode active OpenAI credential {active['credential_id']}"
                + (f" ({active['credential_label']!r})" if active.get("credential_label") else "")
                + " is not bound to a configured label"
            )
        lines.append(text)
    else:
        lines.append(f"OpenCode active OpenAI account: UNKNOWN — {active.get('detail') or 'unreadable'}")
    return lines


def render(
    claude: Mapping[str, Any] | None,
    chatgpt: Mapping[str, Any] | None,
    api_readings: Mapping[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Render supplied Claude, ChatGPT and registered provider readings without taking another observation."""
    lines: list[str] = []
    if claude is not None:
        if claude.get("ok"):
            title = claude.get("plan") or "?"
            lines.append(f"🔋 Claude Max ({title})" + _claude_account_tail(claude))
            lines.append(f"   source: {claude.get('source') or CLAUDE_SOURCE} · {_as_of(dict(claude))}")
            for w in claude.get("windows") or []:
                tail = ""
                if w.get("allowance_percent_of_weekly") is not None:
                    tail = (
                        f"  (may use up to {_pct(w['allowance_percent_of_weekly'])} of the weekly total; "
                        f"so far {_pct(w.get('used_percent_of_weekly'))} of it)"
                    )
                rate = _live_window_elapsed(w.get("percent"), w.get("resets_at"), w.get("seconds"), claude.get("observed_at"))
                if rate:
                    tail += f" · {rate}"
                lines.append(f"   {w['label']:<14}{_pct(w.get('percent')):>5}  resets {when(w.get('resets_at'))}{tail}")
            if not any(w.get("kind") == "five_hour" for w in claude.get("windows") or []):
                lines.append("   five-hour     unknown (no reading for this window)")
            if not any(w.get("label") == "weekly" for w in claude.get("windows") or []):
                lines.append("   weekly        unknown (no reading for this window)")
            if not claude.get("opus_separate"):
                lines.append("   Opus: no separate limit (it draws on the weekly total)")
            lines.append("   " + _extra_usage_line(claude.get("extra_usage")))
        else:
            status = claude.get("status") or "not_known"
            lines.append(f"🔋 Claude Max: {status}: {claude.get('error')}" + _claude_account_tail(claude))
        for note in claude.get("notes") or []:
            lines.append(f"   note: {note}")
    if chatgpt is not None:
        lines.extend(render_chatgpt(chatgpt))
    for name, reading in (api_readings or {}).items():
        lines.extend(oc_usage_api.PROVIDERS[name]["render"](reading))
    return lines


def render_claude_accounts(rows: list[dict[str, Any]]) -> list[str]:
    """Render one supplied Claude reading per enrolled account; rendering does not bypass the bound memo."""
    lines: list[str] = []
    for row in rows:
        lines.extend(render(row.get("reading") or {}, None))
    return lines


def render_chatgpt_readings(rows: list[dict[str, Any]]) -> list[str]:
    """Render one live ChatGPT block per enrolled account."""
    lines: list[str] = []
    for row in rows:
        lines.extend(render_chatgpt(row.get("reading") or {}))
    return lines


def render_neon_readings(rows: list[dict[str, Any]]) -> list[str]:
    """Render one Neon block per enrolled account."""
    lines: list[str] = []
    for row in rows:
        lines.extend(oc_usage_neon.render_neon(row.get("reading") or {}))
    return lines


def _short_window_label(window: Mapping[str, Any]) -> str:
    wid = str(window.get("id") or "")
    lbl = str(window.get("label") or wid).strip()
    low = lbl.lower()
    if wid == "weekly:fable" or "fable" in low:
        return "Fable"
    if wid == "monthly:code" or "code" in low:
        return "code"
    if wid == "weekly" or low in ("weekly", "weekly pool", "weekly coding plan"):
        return "wk"
    if wid == "5h" or low in ("5h", "5-hour", "five-hour"):
        return "5h"
    if wid == "monthly" or low in ("month", "monthly"):
        return "mo"
    return lbl or "?"


def _compact_window(window: Mapping[str, Any], *, now: float | None = None) -> str:
    lbl = _short_window_label(window)
    pct = window.get("percent_used") if "percent_used" in window else window.get("percent")
    part = f"{lbl} ?" if _finite_number(pct) is None else f"{lbl} {_short_pct(pct)}"
    resets = window.get("resets_at")
    if resets is not None:
        part += f" →{when(resets, now=now)}"
    return part


def _compact_balance(balance: Mapping[str, Any]) -> str | None:
    kind = balance.get("kind")
    bid = balance.get("id")
    enabled = balance.get("enabled")
    rem = balance.get("remaining")
    cur = "$" if balance.get("currency") == "USD" else balance.get("currency")
    if kind == "prepaid" and enabled is not False:
        text = f"bal {oc_usage_api.fmt_money(rem, cur)}"
        if balance.get("low"):
            text += " ⚠️ LOW"
        return text
    if bid == "extra_usage" and enabled is True:
        return f"extra on ({oc_usage_api.fmt_money(rem, cur)} left)" if rem is not None else "extra on"
    if kind == "wallet" and enabled is True and _finite_number(rem) is not None and float(rem) > 0:
        return f"wallet {oc_usage_api.fmt_money(rem, cur)}"
    return None


def _compact_row(provider: str, reading: Mapping[str, Any]) -> str:
    account = reading.get("account") if isinstance(reading.get("account"), Mapping) else {}
    label = oc_usage_api.account_label(dict(account))
    ident = str(reading.get("id") or f"{provider}:{label}")
    if account.get("active") is True:
        ident += " *"
    status = str(reading.get("status") or ("ok" if reading.get("ok") else "not_known"))
    parts: list[str] = []
    observed = reading.get("observed_at")
    for w in reading.get("windows") or []:
        if isinstance(w, Mapping):
            parts.append(_compact_window(w, now=observed))
    for b in reading.get("balances") or []:
        if isinstance(b, Mapping):
            text = _compact_balance(b)
            if text:
                parts.append(text)
    if reading.get("limit_reached"):
        parts.append("⏸️ LIMIT")
    err = reading.get("error")
    if not reading.get("ok") and err:
        parts.append(str(err))
    if not parts:
        parts.append("no windows")
    return f"{ident:<24} {status:<12} " + " · ".join(parts)


# @beacon[
#   id=oc-usage@render_compact_table,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Compact one-line-per-account table over supplied Claude, ChatGPT, Neon and registered-provider readings, with labels, status, reported windows/balances and errors; rendering takes no new observation and Claude's underlying bound answer can use the shared 60 s memo.,
# ]
def _render_compact_table(
    claude_rows: list[dict[str, Any]] | None = None,
    chatgpt: Mapping[str, Any] | None = None,
    api_readings: Mapping[str, dict[str, Any]] | None = None,
    *,
    chatgpt_rows: list[dict[str, Any]] | None = None,
    neon_rows: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Summarize supplied readings; Claude's bound answer can use the shared 60 s memo."""
    rows: list[str] = []
    for item in claude_rows or []:
        reading = item.get("reading")
        if isinstance(reading, Mapping):
            rows.append(_compact_row("claude", reading))
    if chatgpt_rows is not None:
        for item in chatgpt_rows:
            reading = item.get("reading")
            if isinstance(reading, Mapping):
                rows.append(_compact_row("chatgpt", reading))
    elif isinstance(chatgpt, Mapping):
        rows.append(_compact_row("chatgpt", chatgpt))
    for provider, reading in (api_readings or {}).items():
        if provider == "neon" and neon_rows is not None:
            continue
        if isinstance(reading, Mapping):
            rows.append(_compact_row(provider, reading))
    if neon_rows is not None:
        for item in neon_rows:
            reading = item.get("reading")
            if isinstance(reading, Mapping):
                rows.append(_compact_row("neon", reading))
    if not rows:
        return []
    header = "Account                  Status       Usage (reported used · resets)  (* = active)"
    return [header, *rows]


# ------------------------------------------------------------------------------------ CLI

def _renew_refusal_message(provider: str | None) -> str:
    if provider is None:
        return "--renew requires --provider grok (explicit R19 Grok token refresh act)"
    if provider == "claude":
        return "--renew is only supported with --provider grok; Claude login renewal is `oc.sh claude_accounts login <label>`"
    if provider == "chatgpt":
        return "--renew is only supported with --provider grok; ChatGPT/Codex login renewal is `CODEX_HOME=<home> codex login`"
    if provider == "neon":
        return "--renew is only supported with --provider grok; Neon sign-in is native Antigravity login (`oc.sh neon_switch`)"
    if provider == "ledger":
        return "--renew is only supported with --provider grok; the usage ledger is rebuilt by `oc.sh usage_db build`"
    return (
        f"--renew is only supported with --provider grok; {provider} uses a saved credential "
        "with no token renewal act (update credentials via its provider CLI/OpenCode)"
    )


def _list_accounts(json_output: bool) -> int:
    """`--provider chatgpt --list-accounts`: configured entries and OpenCode's live active account; no quota read."""
    ca = _chatgpt_accounts()
    try:
        data = ca.list_accounts()
    except ca.RegistryError as exc:
        if json_output:
            print(json.dumps({"provider": "chatgpt", "chatgpt_accounts": {"ok": False, "error": str(exc)}}, indent=1))
        else:
            print(f"❌ {exc}")
        return 1
    if json_output:
        print(json.dumps({"provider": "chatgpt", "chatgpt_accounts": {"ok": True, **data}}, indent=1))
    else:
        print("\n".join(render_chatgpt_accounts(data)))
    return 0


# @beacon[
#   id=oc-usage@main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Usage CLI with --provider, --account, --list-accounts, --json and --verbose: Claude bound answers share a 60 s memo, while account rows and raw provider readings retain their distinct JSON shapes; --provider grok --renew is the separate explicit refresh act, and bare --account LABEL uses an explicit --provider or otherwise Claude.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Provider usage CLI with Claude's shared 60 s memo and the explicit R19 `--provider grok --renew` act."""
    provider_choices = ("claude", "chatgpt", *oc_usage_api.PROVIDERS)
    ap = argparse.ArgumentParser(
        prog="oc.sh usage",
        description=__doc__.split("\n\n")[0],
        epilog=(
            "Reads use each provider's owner path; Claude bound answers share a locked 60 s memo "
            "per exact token, including failures. Use --account P:LABEL, or --provider P --account LABEL "
            "(without --provider, a bare label means Claude). "
            "Use --provider grok --renew for R19's explicit Grok token refresh."
        ),
    )
    ap.add_argument(
        "--provider",
        choices=provider_choices,
        metavar="{" + ",".join(provider_choices) + "}",
        help="read only this provider (default: Claude, ChatGPT, and all active registered providers)",
    )
    ap.add_argument(
        "--account",
        metavar="P:LABEL",
        help="read one account: P:LABEL or --provider P --account LABEL; without --provider, bare LABEL means Claude",
    )
    ap.add_argument(
        "--list-accounts",
        action="store_true",
        help="with --provider chatgpt: list enrolled ChatGPT accounts and OpenCode's live active one",
    )
    ap.add_argument("--json", action="store_true", help="print one JSON object instead of lines")
    ap.add_argument("-v", "--verbose", action="store_true", help="full per-account blocks with notes and provenance")
    ap.add_argument(
        "--renew",
        action="store_true",
        help="R19 explicit act (valid ONLY with --provider grok): dispatch one rowed Grok turn then read live Grok usage",
    )
    args = ap.parse_args(argv)

    account_provider = account_label = None
    if args.account is not None:
        if ":" in args.account:
            account_provider, account_label = args.account.split(":", 1)
            if account_provider not in provider_choices or not account_label:
                ap.error("--account must be LABEL or P:LABEL with a built-in provider")
            if args.provider is not None and account_provider != args.provider:
                ap.error("--account provider does not match --provider")
        else:
            account_provider, account_label = args.provider or "claude", args.account

    if args.list_accounts:
        if args.provider != "chatgpt":
            ap.error("--list-accounts needs --provider chatgpt")
        if args.account is not None:
            ap.error("--list-accounts lists every configured account; it takes no --account")
        if args.renew:
            ap.error("--list-accounts reads no quota and cannot be combined with --renew")
        return _list_accounts(json_output=args.json)

    if args.renew:
        target_provider = args.provider or account_provider
        if target_provider != "grok" or args.provider != "grok":
            ap.error(_renew_refusal_message(target_provider))
        if account_label is not None:
            ap.error("--provider grok --renew takes no --account")
        try:
            res = oc_usage_grok.refresh()
        except oc_usage_api.ProviderError as exc:
            if args.json:
                print(json.dumps({"provider": "grok", "ok": False, "status": "not_known", "error": str(exc)}, indent=1))
            else:
                print(f"🛸 Grok refresh failed: {exc}")
            return 1
        if args.json:
            print(json.dumps({"provider": "grok", "renew": res, "grok": res.get("reading")}, indent=1))
        else:
            print(
                f"🛸 Grok refresh dispatched session {res.get('dispatched_session')} "
                f"(model {res.get('model')}, m1 {res.get('m1_id')})"
            )
            print("\n".join(oc_usage_grok.render_grok(res.get("reading") or {})))
        return 0 if res.get("ok") else 1

    if args.provider == "neon" or account_provider == "neon":
        now = time.time()
        if account_label is not None:
            try:
                reading = _neon_single_account_usage(account_label, now=now)
            except Exception as exc:  # noqa: BLE001 - report registry errors loudly and exit 1
                reading = oc_usage_api._base_reading(
                    oc_usage_api.PROVIDERS["neon"],
                    oc_usage_api._account(label=account_label, identity=None, active=None, binding="subscriptions.json error"),
                    str(exc),
                    status="not_known",
                    observed_at=now,
                )
            if args.json:
                print(json.dumps({"provider": "neon", "account_requested": args.account, "neon": reading}, indent=1))
            else:
                print("\n".join(oc_usage_neon.render_neon(reading)))
            return 0 if reading.get("ok") else 1
        try:
            rows = neon_accounts_usage(now=now)
        except Exception as exc:  # noqa: BLE001 - report malformed subscriptions.json loudly and exit 1
            failed = oc_usage_api._base_reading(
                oc_usage_api.PROVIDERS["neon"],
                oc_usage_api._account(label=None, identity=None, active=None, binding="subscriptions.json error"),
                str(exc),
                status="not_known",
                observed_at=now,
            )
            if args.json:
                print(json.dumps({"provider": "neon", "neon": failed, "neon_accounts": []}, indent=1))
            else:
                print("\n".join(oc_usage_neon.render_neon(failed)))
            return 1
        primary = _primary_neon_reading(rows, now=now)
        if args.json:
            print(json.dumps({"provider": "neon", "neon": primary, "neon_accounts": rows}, indent=1))
        else:
            lines = render_neon_readings(rows) if args.verbose else _render_compact_table(neon_rows=rows)
            print("\n".join(lines))
        return 0 if any((r.get("reading") or {}).get("ok") for r in rows) else 1

    if args.provider in oc_usage_api.PROVIDERS or account_provider in oc_usage_api.PROVIDERS:
        provider = args.provider or account_provider
        reading = oc_usage_api.read_provider(provider, account=account_label)
        if args.json:
            payload: dict[str, Any] = {"provider": provider, provider: reading}
            if args.account is not None:
                payload["account_requested"] = args.account
            print(json.dumps(payload, indent=1))
        else:
            print("\n".join(oc_usage_api.PROVIDERS[provider]["render"](reading)))
        return 0 if reading.get("ok") else 1

    if args.provider == "chatgpt" or account_provider == "chatgpt":
        now = time.time()
        if account_label is not None:
            try:
                reading = chatgpt_account_usage(account_label, now=now)
            except Exception as exc:  # noqa: BLE001 - report registry/import errors loudly and exit 1
                reading = _chatgpt_failure(str(exc), status="not_known", observed_at=now)
            if args.json:
                print(json.dumps({
                    "provider": "chatgpt",
                    "account_requested": args.account,
                    "chatgpt": reading,
                }, indent=1))
            else:
                print("\n".join(render_chatgpt(reading)))
            return 0 if reading.get("ok") else 1
        try:
            rows = chatgpt_accounts_usage(now=now)
        except Exception as exc:  # noqa: BLE001 - report registry/import errors loudly and exit 1
            failed = _chatgpt_failure(str(exc), status="not_known", observed_at=now)
            if args.json:
                print(json.dumps({"provider": "chatgpt", "chatgpt": failed, "chatgpt_accounts": []}, indent=1))
            else:
                print("\n".join(render_chatgpt(failed)))
            return 1
        primary = _primary_chatgpt_reading(rows, now=now)
        if args.json:
            print(json.dumps({"provider": "chatgpt", "chatgpt": primary, "chatgpt_accounts": rows}, indent=1))
        else:
            lines = render_chatgpt_readings(rows) if args.verbose else _render_compact_table(chatgpt_rows=rows)
            print("\n".join(lines))
        return 0 if any((r.get("reading") or {}).get("ok") for r in rows) else 1

    if args.provider == "claude" or account_provider == "claude":
        if account_label is not None:
            try:
                reading = account_usage(account_label)
            except (FileNotFoundError, ValueError, OSError) as exc:
                reading = _claude_failure(str(exc), status="not_known", observed_at=time.time())
            if args.json:
                print(json.dumps({
                    "provider": "claude",
                    "account_requested": args.account,
                    "claude": reading,
                    "chatgpt": None,
                }, indent=1))
            else:
                print("\n".join(render(reading, None)))
            return 0 if reading.get("ok") else 1
        try:
            rows = claude_accounts_usage()
        except (FileNotFoundError, ValueError, OSError) as exc:
            failed = _claude_failure(str(exc), status="not_known", observed_at=time.time())
            if args.json:
                print(json.dumps({"provider": "claude", "claude": failed, "chatgpt": None, "claude_accounts": []}, indent=1))
            else:
                print("\n".join(render(failed, None)))
            return 1
        primary = next((r["reading"] for r in rows if r.get("selected") is True), None)
        if primary is None:
            primary = rows[0]["reading"] if rows else _claude_failure("no enrolled Claude accounts", status="not_known", observed_at=time.time())
        if args.json:
            print(json.dumps({
                "provider": "claude",
                "claude": primary,
                "chatgpt": None,
                "claude_accounts": rows,
            }, indent=1))
        else:
            lines = render_claude_accounts(rows) if args.verbose else _render_compact_table(claude_rows=rows)
            print("\n".join(lines))
        return 0 if any((r.get("reading") or {}).get("ok") for r in rows) else 1

    # Default view: collect account rows and registered provider readings through their owners.
    now = time.time()
    try:
        claude_rows = claude_accounts_usage(now=now)
    except (FileNotFoundError, ValueError, OSError) as exc:
        claude_rows = [{
            "label": None,
            "selected": None,
            "status": "not_known",
            "reading": _claude_failure(str(exc), status="not_known", observed_at=now),
        }]
    try:
        chatgpt_rows = chatgpt_accounts_usage(now=now)
        chatgpt = _primary_chatgpt_reading(chatgpt_rows, now=now)
    except Exception as exc:  # noqa: BLE001 - isolate ChatGPT registry failure from other meters
        chatgpt = _chatgpt_failure(str(exc), status="not_known", observed_at=now)
        chatgpt_rows = [{
            "label": None,
            "selected": None,
            "status": "not_known",
            "reading": chatgpt,
        }]
    non_neon = [name for name in oc_usage_api.active_providers() if name != "neon"]
    api_readings = oc_usage_api.read_all(providers=non_neon)
    try:
        neon_rows = neon_accounts_usage(now=now)
        neon_primary = _primary_neon_reading(neon_rows, now=now)
    except Exception as exc:  # noqa: BLE001 - isolate subscriptions.json error from other meters
        neon_primary = oc_usage_api._base_reading(
            oc_usage_api.PROVIDERS["neon"],
            oc_usage_api._account(label=None, identity=None, active=None, binding="subscriptions.json error"),
            str(exc),
            status="not_known",
            observed_at=now,
        )
        neon_rows = [{
            "label": None,
            "selected": None,
            "status": "not_known",
            "reading": neon_primary,
        }]
    api_readings["neon"] = neon_primary

    if args.json:
        payload = {
            "observed_at": now,
            "claude_accounts": claude_rows,
            "chatgpt": chatgpt,
            "chatgpt_accounts": chatgpt_rows,
            "neon_accounts": neon_rows,
            "providers": api_readings,
        }
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    elif args.verbose:
        lines = render_claude_accounts(claude_rows)
        lines.extend(render_chatgpt_readings(chatgpt_rows))
        for name, reading in api_readings.items():
            if name == "neon":
                continue
            lines.extend(oc_usage_api.PROVIDERS[name]["render"](reading))
        lines.extend(render_neon_readings(neon_rows))
        print("\n".join(lines))
    else:
        lines = _render_compact_table(
            claude_rows=claude_rows,
            chatgpt_rows=chatgpt_rows,
            api_readings=api_readings,
            neon_rows=neon_rows,
        )
        print("\n".join(lines))

    any_ok = (
        any((row.get("reading") or {}).get("ok") for row in claude_rows)
        or any((row.get("reading") or {}).get("ok") for row in chatgpt_rows)
        or bool(chatgpt.get("ok"))
        or any((row.get("reading") or {}).get("ok") for row in neon_rows)
        or any(bool(r.get("ok")) for r in api_readings.values())
    )
    return 0 if any_ok else 1


if __name__ == "__main__":
    sys.exit(main())
