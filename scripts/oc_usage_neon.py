"""Stateless Neon quota meter over Unit 3's host ``antigravity(operation='quota_read')``.

Every read queries the host's live ``quota_read`` verb at the act (parsed strictly by
``parse_native_quota``) or returns explicit ``not_known`` / ``validation_required``
naming the error. Holds zero local state files, zero hourly-slot caches, zero
projected signed-out states, and zero manual calibration or pooled history.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import time
from typing import Any, Callable

import oc_usage_api as api

SOURCE = "native agy usage · live host quota_read"
WINDOWS = (("5h", "rolling_5h", 18000), ("weekly", "weekly", 604800))
ERROR_INFO_TYPES = frozenset({"type.googleapis.com/google.rpc.ErrorInfo", "google.rpc.ErrorInfo"})


class QuotaGateClosedError(api.ProviderError):
    """The Neon start gate is closed; the host refused quota_read without starting agy."""


class ValidationRequiredError(api.ProviderError):
    """Google refused the read with typed google.rpc.ErrorInfo(reason='VALIDATION_REQUIRED')."""

    def __init__(self, message: str = "Google requires account verification (VALIDATION_REQUIRED)",
                 *, validation_url: str | None = None, error_info: dict | None = None):
        super().__init__(message)
        self.validation_url = validation_url
        self.error_info = error_info


class HostUnavailableError(api.ProviderError):
    """The local host did not answer or does not advertise quota_read; no agy process was started."""


def identity_hash(value: str | None) -> str | None:
    """Stable 16-hex account identity: SHA-256[:16] of a lowercased email, or an already-hashed 16-hex id."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if "@" in cleaned:
        return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
    if len(cleaned) == 16 and all(ch in "0123456789abcdef" for ch in cleaned):
        return cleaned
    return None


def _login_account() -> dict:
    """Read the active Neon login identity from the host's single reader (antigravity.login_account)."""
    from claude_headless import antigravity
    reader = getattr(antigravity, "login_account", None)
    if not callable(reader):
        return {"identity": None, "status": "not known", "reason": "login_account_unavailable"}
    info = reader()
    return info if isinstance(info, dict) else {"identity": None, "status": "not known", "reason": "invalid_login_account_payload"}


def _login_account_parts(info: dict | None) -> tuple[str | None, str | None, str]:
    """Normalize an antigravity.login_account() dict into (16-hex identity, optional bare label, display id).

    Accepts real antigravity.login_account() payloads ``{"identity": "<16hex>", "status": "known", "reason": None}``
    where ``"label"`` is absent, as well as optional labelled dicts with a non-reserved ``"label"``.
    """
    if not isinstance(info, dict):
        return None, None, "neon:unknown"
    if "status" in info and info.get("status") != "known":
        return None, None, "neon:unknown"
    raw_id = info.get("identity")
    ident = identity_hash(raw_id) if isinstance(raw_id, str) else None
    if not ident:
        return None, None, "neon:unknown"
    raw_label = info.get("label")
    bare = raw_label.strip().removeprefix("neon:") if isinstance(raw_label, str) else ""
    if not bare or bare in ("unknown", "host", "unattributed"):
        return ident, None, f"neon:{ident}"
    return ident, bare, f"neon:{bare}"


def _moment(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return date.timestamp() if date.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _decode_error_info_value(value: Any) -> dict | None:
    """Extract typed google.rpc.ErrorInfo(reason='VALIDATION_REQUIRED') by JSON keys only, never prose."""
    if isinstance(value, list):
        for item in value:
            found = _decode_error_info_value(item)
            if found is not None:
                return found
        return None
    if not isinstance(value, dict):
        return None
    kind = value.get("@type") or value.get("type")
    if kind in ERROR_INFO_TYPES and value.get("reason") == "VALIDATION_REQUIRED":
        meta = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
        url = meta.get("validation_url")
        if not isinstance(url, str) or not url.strip():
            raw_url = value.get("validation_url")
            url = raw_url.strip() if isinstance(raw_url, str) and raw_url.strip() else None
        else:
            url = url.strip()
        domain = value.get("domain")
        return {
            "type": "google.rpc.ErrorInfo",
            "reason": "VALIDATION_REQUIRED",
            "domain": domain.strip() if isinstance(domain, str) and domain.strip() else None,
            "validation_url": url,
        }
    for key in ("error_info", "error", "details"):
        if key in value:
            found = _decode_error_info_value(value[key])
            if found is not None:
                return found
    return None


def decode_error_info(source: Any, *, invocation_owned: bool = True,
                      expected_pid: int | None = None,
                      expected_invocation_id: str | None = None) -> dict | None:
    """Decode typed google.rpc.ErrorInfo(VALIDATION_REQUIRED) from this invocation's payload."""
    if not invocation_owned or source is None:
        return None
    if isinstance(source, dict):
        if source.get("invocation_owned") is False or source.get("shared_log") is True:
            return None
        if expected_invocation_id is not None and source.get("invocation_id") not in (None, expected_invocation_id):
            return None
        if expected_pid is not None and source.get("pid") not in (None, expected_pid):
            return None
        return _decode_error_info_value(source)
    if not isinstance(source, str):
        return None
    decoder = json.JSONDecoder()
    idx, length = 0, len(source)
    while idx < length:
        brace = source.find("{", idx)
        if brace < 0:
            break
        try:
            obj, end = decoder.raw_decode(source, brace)
        except ValueError:
            idx = brace + 1
            continue
        idx = end
        if not isinstance(obj, dict):
            continue
        if obj.get("invocation_owned") is False or obj.get("shared_log") is True:
            continue
        if expected_invocation_id is not None and obj.get("invocation_id") not in (None, expected_invocation_id):
            continue
        if expected_pid is not None and obj.get("pid") not in (None, expected_pid):
            continue
        found = _decode_error_info_value(obj)
        if found is not None:
            return found
    return None


def _quota_projection(value: Any) -> Any:
    """Keep quota containers and public scalar fields, never credentials, email addresses, or arbitrary bodies."""
    scalar_fields = {"status", "name", "label", "title", "id", "type", "window", "plan_tier",
                     "remaining_fraction", "remaining_amount", "reset_time", "reset_in_seconds", "disabled"}
    if isinstance(value, list):
        return [_quota_projection(row) for row in value if isinstance(row, (dict, list))]
    if not isinstance(value, dict):
        return None
    return {key: _quota_projection(item) if isinstance(item, (dict, list)) else item
            for key, item in value.items()
            if key.lower() not in {"token", "access_token", "refresh_token", "credentials", "authorization",
                                   "password", "secret", "path", "content", "email", "id_token_email"}
            and (isinstance(item, (dict, list)) or key in scalar_fields)}


def _coerce_read_error(error: BaseException) -> BaseException:
    """Translate a host-coded error from _native_command or an injected run callable into typed meter errors."""
    if isinstance(error, (QuotaGateClosedError, ValidationRequiredError, HostUnavailableError)):
        return error
    from claude_headless.errors import error_code, error_extra
    code = error_code(error)
    extra = error_extra(error)
    if code == "neon_gate_closed":
        return QuotaGateClosedError("Neon start gate is closed; quota read skipped")
    if code == "validation_required":
        info_source = extra.get("error_info") if isinstance(extra, dict) else None
        owned = extra.get("invocation_owned", True) if isinstance(extra, dict) else True
        decoded = decode_error_info(info_source, invocation_owned=owned)
        if decoded is not None:
            if not decoded.get("validation_url") and isinstance(extra, dict):
                raw_url = extra.get("validation_url")
                if isinstance(raw_url, str) and raw_url.strip():
                    decoded["validation_url"] = raw_url.strip()
            return ValidationRequiredError(validation_url=decoded.get("validation_url"), error_info=decoded)
        return api.ProviderError("Host reported validation_required without a typed ErrorInfo")
    return error


def _native_command(*, token=None, host=None):
    """Read active-login quota through the host verb antigravity quota_read; never run agy itself."""
    import oc_agy
    from claude_headless.errors import error_code
    try:
        conn = host if host is not None else oc_agy.connect(wait=False)
    except Exception:  # noqa: BLE001 - an unreachable host starts nothing
        raise HostUnavailableError("The local host did not answer; no agy process was started") from None
    if host is None and not oc_agy.supports_operation(conn, "quota_read"):
        raise HostUnavailableError("The running host does not advertise antigravity quota_read; no agy process was started")
    params = {"token": token} if token is not None else {}
    try:
        raw = oc_agy.call(conn, "quota_read", **params)
    except Exception as error:  # noqa: BLE001 - classify by typed host code only
        coerced = _coerce_read_error(error)
        if coerced is not error:
            raise coerced from None
        code = error_code(error)
        if getattr(error, "exit_code", None) == oc_agy.EXIT_NO_HOST or code == "unknown_method":
            raise HostUnavailableError("The local host did not answer quota_read; no agy process was started") from None
        raise api.ProviderError(f"Host quota_read failed ({code or type(error).__name__})") from None
    if not isinstance(raw, dict):
        raise api.ProviderError("Host quota_read returned a non-object payload")
    return _quota_projection(raw)


# @beacon[
#   id=oc-usage-neon@parse_native_quota,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Decode the Gemini Models 5h and weekly remaining_fraction and reset_time from host quota_read, plus typed google.rpc.ErrorInfo(VALIDATION_REQUIRED), by structured fields only without retaining credentials or email.,
# ]
def parse_native_quota(payload: Any, observed_at: float, *, require_reset_time: bool = False) -> dict:
    """Decode only the native Gemini Models bucket or typed ErrorInfo; never match error prose."""
    if isinstance(payload, dict):
        error_info = decode_error_info(payload)
        if error_info is not None:
            raise ValidationRequiredError(
                validation_url=error_info.get("validation_url"),
                error_info=error_info,
            )
    command = payload.get("command") if isinstance(payload, dict) else None
    data = command.get("data") if isinstance(command, dict) else None
    if not isinstance(data, dict):
        raise api.ProviderError("The native quota response has an unknown envelope")
    groups = data.get("groups")
    if not isinstance(groups, list):
        raise api.ProviderError("The native quota response has no quota groups")
    group = next((row for row in groups if isinstance(row, dict) and
                  (row.get("name") or row.get("label") or row.get("title")) == "Gemini Models"), None)
    if group is None:
        raise api.ProviderError("The native quota response has no Gemini Models bucket")
    windows = []
    for identifier, kind, seconds in WINDOWS:
        row = next((row for row in group.get("buckets", []) if isinstance(row, dict)
                    and row.get("window") == identifier), None)
        if row is None:
            raise api.ProviderError(f"The native quota response has no {identifier} Gemini window")
        fraction = row.get("remaining_fraction")
        if type(fraction) not in (int, float) or not math.isfinite(fraction) or not 0 <= fraction <= 1:
            raise api.ProviderError("The native quota fraction is unknown")
        reset = _moment(row.get("reset_time"))
        reset = reset if reset is not None and reset > 0 else None
        if require_reset_time and reset is None:
            raise api.ProviderError(f"The native quota response has no {identifier} Gemini reset_time")
        windows.append({"id": identifier, "label": identifier, "kind": kind, "seconds": seconds,
                        "unit": "percent", "used": (1 - fraction) * 100, "limit": 100,
                        "remaining": fraction * 100, "percent_used": (1 - fraction) * 100,
                        "resets_at": reset, "reset_semantics": "timestamp" if reset else "unknown",
                        "scope": "account", "model": None})
    return {"identity": None, "observed_at": observed_at, "windows": windows,
            "plan": data.get("plan_tier") if isinstance(data.get("plan_tier"), str) else None}


# @beacon[
#   id=oc-usage-neon@read_neon,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Direct stateless Neon quota read via Unit 3 host quota_read (_native_command -> parse_native_quota): binds identity strictly against real antigravity.login_account() (refusing unknown or mismatched login when a specific identity is requested and discarding any mid-read login change), returning live 5h/weekly windows, typed validation_required, or explicit not_known naming the failure; zero state files, projections, manual calibration, or pooled host history.,
# ]
def _read_neon(*, credential_id: str | None = None, fetch: Any = None, now: float | None = None,
               credential_get: Any = None, account: str | None = None,
               host: Any = None, run: Callable[..., Any] | None = None,
               login_account: Callable[..., Any] | None = None) -> dict:
    """Read live Neon quota through the host verb; never caches, projects, or calibrates."""
    del fetch, credential_get
    spec = api.PROVIDERS["neon"]
    fixed_now = now is not None
    current = time.time() if now is None else now
    has_requested = isinstance(credential_id, str) and bool(credential_id.strip())
    requested_id = identity_hash(credential_id)

    if account == "host":
        stamp = api._account(label="host", identity=None, active=None,
                             binding="Pooled host history retired (U6-P11); read live host quota_read")
        reading = api._base_reading(
            spec, stamp,
            "Neon pooled host transcript history is retired (U6-P11); read live host quota_read",
            status="not_known", observed_at=current,
        )
        reading["provider_data"].update(measurement="unknown", signed_in=None, validation_required=False)
        return reading

    if has_requested and requested_id is None:
        stamp = api._account(label=account, identity=None, active=None,
                             binding="Invalid requested Neon account identity; no live host reading")
        reading = api._base_reading(
            spec, stamp,
            "requested Neon account identity is invalid; refusing to attribute live quota",
            status="not_known", observed_at=current,
        )
        reading["provider_data"].update(measurement="unknown", signed_in=None, validation_required=False)
        return reading

    read_login = login_account or _login_account
    before_info = read_login()
    before_id, before_label, _ = _login_account_parts(before_info)

    if requested_id is not None and before_id is None:
        reason = (before_info.get("reason") if isinstance(before_info, dict) and before_info.get("reason")
                  else "active Neon login unknown")
        stamp = api._account(label=account, identity=requested_id, active=None,
                             binding="Active Neon login identity is not known; cannot attribute live host quota_read")
        reading = api._base_reading(
            spec, stamp,
            f"active Neon login is not known ({reason}); refusing to attribute live quota",
            status="not_known", observed_at=current,
        )
        reading["provider_data"].update(measurement="unknown", signed_in=None, validation_required=False)
        return reading

    if requested_id is not None and requested_id != before_id:
        stamp = api._account(label=account, identity=requested_id, active=False,
                             binding="Signed-out Neon account; no live host reading")
        reading = api._base_reading(
            spec, stamp,
            f"account is signed out (active Neon login is {before_label or before_id}); no live quota reading",
            status="not_known", observed_at=current,
        )
        reading["provider_data"].update(measurement="unknown", signed_in=False, validation_required=False)
        return reading

    signed_in: bool | None = (True if before_id is not None and (requested_id is None or requested_id == before_id)
                              else None)
    stamp = api._account(
        label=account or before_label,
        identity=requested_id or before_id,
        active=signed_in,
        binding="Native verified login identity (live host quota_read)" if before_id else "Live host quota_read",
    )

    try:
        raw_payload = run() if run is not None else _native_command(host=host)
        observed_at = current if fixed_now else time.time()
        if isinstance(raw_payload, dict):
            err_info = decode_error_info(raw_payload)
            if err_info is not None:
                raise ValidationRequiredError(validation_url=err_info.get("validation_url"), error_info=err_info)
        projected = _quota_projection(raw_payload)
        parsed = parse_native_quota(projected, observed_at)
        after_id, after_label, _ = _login_account_parts(read_login())
        if before_id != after_id:
            signed_in = None
            stamp["active"] = None
            raise api.ProviderError("active Neon login changed during quota_read; reading discarded")
        resolved_id = after_id or before_id or requested_id
        resolved_label = account or after_label or before_label
        stamp = api._account(
            label=resolved_label,
            identity=resolved_id,
            active=True if (after_id or before_id) else None,
            binding=("Native verified login identity (before and after quota_read)"
                     if (before_id and after_id and before_id == after_id)
                     else "Live host quota_read"),
        )
        parsed["provider_data"] = {
            "measurement": "native",
            "signed_in": True if (after_id or before_id) else None,
            "validation_required": False,
            "attribution": {"kind": "native_verified", "identity": resolved_id, "label": resolved_label}
            if (before_id and after_id and before_id == after_id) else {"kind": "live"},
        }
        parsed["notes"] = ["Live host quota_read for the active signed-in Neon login."]
        return api._success(spec, stamp, parsed, observed_at)
    except Exception as raw_error:  # noqa: BLE001 - secret-free typed failure reading
        error = _coerce_read_error(raw_error)
        observed_at = current if fixed_now else time.time()
        if isinstance(error, ValidationRequiredError):
            reading = api._base_reading(
                spec, stamp,
                str(error),
                status="validation_required",
                observed_at=observed_at,
            )
            reading["source"] = "native agy usage · blocked (validation_required)"
            reading["provider_data"].update(
                measurement="native",
                signed_in=signed_in,
                validation_required=True,
                validation_since=observed_at,
                validation_url=error.validation_url,
                error_info=error.error_info,
            )
            reading["notes"] = ["Google refused this account with VALIDATION_REQUIRED."]
            return reading
        reading = api._base_reading(
            spec, stamp,
            api._safe_error(error),
            status="not_known",
            observed_at=observed_at,
        )
        reading["provider_data"].update(
            measurement="unknown",
            signed_in=signed_in,
            validation_required=False,
        )
        return reading


def _utc_stamp(ts: Any) -> str:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return "unknown"
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# @beacon[
#   id=oc-usage-neon@render_neon,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Render live Neon host quota_read windows, typed validation_required (with validation_url), or explicit not_known failure; zero projected or pooled-estimate text.,
# ]
def render_neon(reading: dict) -> list[str]:
    data = reading.get("provider_data") or {}
    account = reading.get("account") or {}
    label = api.account_label(account)
    active = account.get("active")
    if reading.get("status") == "validation_required" or data.get("validation_required") is True:
        since = _utc_stamp(data.get("validation_since") or reading.get("observed_at"))
        state_tail = " · active" if active is True else " · signed out" if data.get("signed_in") is False else ""
        lines = [f"Neon · {label} · BLOCKED · validation_required · Google asks to verify the account (since {since}){state_tail}"]
        url = data.get("validation_url")
        if url:
            lines.append(f"   verify: open {url} and complete Google's second verification, then retry")
        else:
            lines.append("   verify: complete Google's second verification (no validation_url in ErrorInfo), then retry")
        lines.extend(api.source_lines(reading))
        return lines
    if not reading.get("ok"):
        state = "signed out · not known" if data.get("signed_in") is False else (reading.get("status") or "not_known")
        return [f"Neon · {label} · {state}: {reading.get('error') or 'not known'}", *api.source_lines(reading)]
    active_tail = " · active" if active is True else ""
    lines = [f"Neon · {label} · native{active_tail}", *api.source_lines(reading)]
    for window in reading.get("windows") or []:
        used = window.get("percent_used")
        room = "room unknown" if used is None else f"{api.fmt_percent(100 - used)} left · {api.fmt_percent(used)} used"
        reset = window.get("resets_at")
        reset_text = f"resets {api.when(reset)}" if reset is not None else "reset not reported"
        lines.append(f"   {window['label']}: {room} · {reset_text}")
    return lines


# @beacon[
#   id=oc-usage-neon@neon_usage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Direct stateless Neon quota read via oc_usage_api.read_provider('neon'), forwarding account, identity/credential_id, host, run, and login_account to live host quota_read.,
# ]
def neon_usage(*, account: str | None = None, credential_id: str | None = None,
               identity: str | None = None, now: float | None = None,
               host: Any = None, run: Callable[..., Any] | None = None,
               login_account: Callable[..., Any] | None = None) -> dict:
    """Read live Neon quota through the host verb; never caches, projects, or calibrates."""
    effective_id = identity if identity is not None else credential_id
    return api.read_provider(
        "neon",
        account=account,
        credential_id=effective_id,
        now=now,
        host=host,
        run=run,
        login_account=login_account,
    )


api.register_provider({
    "id": "neon",
    "read": _read_neon,
    "render": render_neon,
    "source": SOURCE,
})


if __name__ == "__main__":
    import sys
    sys.modules["oc_usage_neon"] = sys.modules[__name__]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--account", default=None, help="optional Neon account label")
    args = parser.parse_args()
    result = neon_usage(account=args.account)
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else "\n".join(render_neon(result)))
