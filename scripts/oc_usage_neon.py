"""Neon account observations and pooled history on the existing subscription-reader seam.

One durable hourly owner invokes the official current-login quota command. Its
observations retain public attribution and original clocks, never credentials.
The separate pooled diagnostic reads exact host-recorded transcript references
and the shared pure transcript adapter's committed native prefixes. Unrecognized history is unknown, never zero.
Direct script execution shares this provider's module identity with later imports.
"""
from __future__ import annotations

import argparse
import copy
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import quote

from adapters import agy_transcript
import oc_usage_api as api

HOST_DB = Path.home() / ".local/state/opencode-companion/claude-headless/host.sqlite3"
SOURCE = "estimated · native transcripts referenced by the host, corroborated by host invocation rows"
# Provisional Ultra $200 calibration, not a provider allowance: [ap:XFNFQR], [ap:5SXHJJ].
WINDOWS = (("5h", "rolling_5h", 18000, 330.0), ("weekly", "weekly", 604800, 1139.0))
PRICES = (3.0, 0.15, 15.0)  # USD per million fresh input, cache read, output (thinking included).
CALIBRATION_FILE = "neon-manual-calibration.json"
MANUAL_STALE_AFTER = 15 * 60
MAX_FUTURE_SKEW = 300  # seconds; covers posture's preamble before neon_usage(now=now)
NATIVE_INTERVAL = 3600
MIN_WAKE_INTERVAL = 240  # 4 minutes: anti-storm floor for explicit --wake (center of 3-5 min approval)
NATIVE_STATE = api.STATE_DIR / "neon-native-quota.json"
NOTES = [
    "Estimate, not Google's quota meter: Ultra $200 provisional API-value allowances are $330 per 5 hours "
    "and $1,139 weekly; fresh / cache read / output prices are $3 / $0.15 / $15 per million tokens.",
    "First-use anchors are reconstructed from our own retained completed calls; reset times are assumed.",
    "Account identity is unknown. Use outside our host is not counted, so this can read low. Manual account "
    "switches pool both accounts in these records, so this can read high. Dan switches accounts by hand.",
    "Completed and errored native model invocations on known Neon models at or before this reading's clock "
    "count; an in-flight call, an unfinished trailing line, or a call stamped slightly after the clock is pending.",
    "Native compaction records are not planner invocations and are excluded; their quota debit is not calibrated.",
]
# The native transcript names each planner invocation by its applied model and thinking level, so Neon is one
# model under several strings. The levels are those the Manager App offers a Neon Manager
# (transcription-pane AGY_EFFORTS) and the native thought_level menu advertises; every level prices the same.
MODELS = {"gemini-4-neon", "gemini-4-neon-low", "gemini-4-neon-medium", "gemini-4-neon-high",
          "gemini-4-neon-xhigh"}

# Scalar usage inputs only. These memos never hold transcript text or lifecycle decisions.
_NATIVE_SCALARS = {}
_NATIVE_LOCK = threading.Lock()
_TRANSCRIPT_PREFIXES = {}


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
        return {"identity": None, "label": "neon:unknown"}
    info = reader()
    return info if isinstance(info, dict) else {"identity": None, "label": "neon:unknown"}


def _login_account_parts(info: dict | None) -> tuple[str | None, str | None, str]:
    """Normalize a login_account() dict into (16-hex identity, bare label, 'neon:<label>' or 'neon:unknown')."""
    if not isinstance(info, dict):
        return None, None, "neon:unknown"
    raw_id = info.get("identity")
    ident = identity_hash(raw_id) if isinstance(raw_id, str) else None
    raw_label = info.get("label")
    bare = raw_label.strip().removeprefix("neon:") if isinstance(raw_label, str) else ""
    if not ident or not bare or bare in ("unknown", "host", "unattributed"):
        return None, None, "neon:unknown"
    return ident, bare, f"neon:{bare}"


def _enrolled_identity_for_label(label: str) -> str | None:
    """Resolve an enrolled Neon label's current 16-hex identity from the private subscription registry."""
    bare = label.strip().removeprefix("neon:")
    if not bare or bare in ("unknown", "host", "unattributed"):
        return None
    try:
        import oc_subscriptions as subs
        rows, _ = subs._validate_file(subs.registry_path())
    except Exception:  # noqa: BLE001 — unreadable registry never matches an identity
        return None
    for row in rows:
        if row.provider == "neon" and row.enabled and row.label == bare and row.credentials:
            return identity_hash((row.credentials[0] or {}).get("id"))
    return None


def _decode_error_info_value(value) -> dict | None:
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


def decode_error_info(source, *, invocation_owned: bool = True,
                      expected_pid: int | None = None,
                      expected_invocation_id: str | None = None) -> dict | None:
    """Decode typed google.rpc.ErrorInfo(VALIDATION_REQUIRED) from this invocation's payload or private log.

    Counts only when ``invocation_owned`` is True and any present invocation/pid stamp matches; a shared or
    another invocation's log, or plain message text without a typed ErrorInfo object, always returns None.
    """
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


def native_state(cache_dir=api._CACHE_DEFAULT):
    """Read saved quota observations only; account discovery never invokes the host or CLI."""
    target = NATIVE_STATE if cache_dir is api._CACHE_DEFAULT else Path(cache_dir) / NATIVE_STATE.name
    try:
        value = json.loads(target.read_text())
        if not isinstance(value, dict) or value.get("schemaVersion") != 1:
            raise ValueError()
        return value
    except FileNotFoundError:
        return {"schemaVersion": 1, "accounts": {}}
    except (OSError, ValueError):
        return {"schemaVersion": 1, "accounts": {}, "error": "The saved native quota state is unreadable"}


def _native_command(*, token=None, host=None):
    """Read active-login quota through the host verb antigravity quota_read; never run agy itself."""
    import oc_agy
    from claude_headless.errors import error_code, error_extra
    try:
        conn = host if host is not None else oc_agy.connect(wait=False)
    except Exception:  # noqa: BLE001 — an unreachable host starts nothing
        raise HostUnavailableError("The local host did not answer; no agy process was started") from None
    if host is None and not oc_agy.supports_operation(conn, "quota_read"):
        raise HostUnavailableError("The running host does not advertise antigravity quota_read; no agy process was started")
    params = {"token": token} if token is not None else {}
    try:
        raw = oc_agy.call(conn, "quota_read", **params)
    except Exception as error:  # noqa: BLE001 — classify by typed host code only, never prose
        code = error_code(error)
        extra = error_extra(error)
        if code == "neon_gate_closed":
            raise QuotaGateClosedError("Neon start gate is closed; quota read skipped") from None
        if code == "validation_required":
            info_source = extra.get("error_info") if isinstance(extra, dict) else None
            owned = extra.get("invocation_owned", True) if isinstance(extra, dict) else True
            decoded = decode_error_info(info_source, invocation_owned=owned)
            if decoded is not None:
                if not decoded.get("validation_url") and isinstance(extra, dict):
                    raw_url = extra.get("validation_url")
                    if isinstance(raw_url, str) and raw_url.strip():
                        decoded["validation_url"] = raw_url.strip()
                raise ValidationRequiredError(
                    validation_url=decoded.get("validation_url"),
                    error_info=decoded,
                ) from None
            raise api.ProviderError("Host reported validation_required without a typed ErrorInfo") from None
        if getattr(error, "exit_code", None) == oc_agy.EXIT_NO_HOST or code == "unknown_method":
            raise HostUnavailableError("The local host did not answer quota_read; no agy process was started") from None
        raise api.ProviderError(f"Host quota_read failed ({code or type(error).__name__})") from None
    if not isinstance(raw, dict):
        raise api.ProviderError("Host quota_read returned a non-object payload")
    return _quota_projection(raw)


def _quota_projection(value):
    """Keep quota containers and public scalar fields, never credentials, email addresses or arbitrary bodies."""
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


# @beacon[
#   id=oc-usage-neon@parse_native_quota,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Decode the Gemini Models quota windows (5h and weekly remaining_fraction and reset_time, strict when required for switch-open) and typed google.rpc.ErrorInfo(VALIDATION_REQUIRED) by structured fields only, never by matching message text or retaining credentials/email.,
# ]
def parse_native_quota(payload, observed_at, *, require_reset_time: bool = False):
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
    for identifier, kind, seconds, _ in WINDOWS:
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


def _record_verified_reading(state: dict, identity: str, label: str, observed: dict, observed_at: float) -> dict:
    """Write one native_verified per-account reading, clearing any prior validation_required on that account."""
    entry = copy.deepcopy(observed)
    entry["identity"] = identity
    entry["label"] = label
    entry["attribution"] = {"kind": "native_verified", "identity": identity, "label": label}
    entry.pop("validation_required", None)
    state.setdefault("accounts", {})[identity] = entry
    state.update(last_success_at=observed_at, last_observed_account=identity,
                 last_read_status="ok", error=None)
    return entry


def _record_validation_required(state: dict, identity: str, label: str, observed_at: float,
                                error: ValidationRequiredError) -> dict:
    """Record typed per-account validation_required (with local-only validation_url), keeping prior windows/resets."""
    accounts = state.setdefault("accounts", {})
    existing = accounts.get(identity)
    entry = copy.deepcopy(existing) if isinstance(existing, dict) else {
        "identity": identity, "label": label, "observed_at": None, "windows": [], "plan": None,
        "attribution": {"kind": "native_verified", "identity": identity, "label": label},
    }
    entry["identity"] = identity
    entry["label"] = label
    prev_vr = entry.get("validation_required") if isinstance(entry.get("validation_required"), dict) else None
    since = prev_vr["since"] if prev_vr and isinstance(prev_vr.get("since"), (int, float)) else observed_at
    entry["validation_required"] = {
        "state": "validation_required",
        "reason": "VALIDATION_REQUIRED",
        "domain": (error.error_info or {}).get("domain"),
        "since": since,
        "last_seen_at": observed_at,
        "validation_url": error.validation_url,
    }
    accounts[identity] = entry
    state.update(
        last_read_status="validation_required",
        error=f"Google requires account verification for neon:{label} (VALIDATION_REQUIRED)",
    )
    return entry


def _coerce_read_error(error: Exception) -> Exception:
    """Translate a host-coded SeatError/HostError from an injected run callable into typed meter errors."""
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


# @beacon[
#   id=oc-usage-neon@refresh_native_quota,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Reserve the hourly quota slot durably (or enforce MIN_WAKE_INTERVAL when force=True for explicit --wake), release the state lock before calling host verb antigravity quota_read (never running agy itself), attribute readings as native_verified only when login_account() matches before and after (discarding unknown or changed logins), restore prior next_read_at/last_attempt_at on neon_gate_closed skips when still matching this reservation (real spawns/failures/validations still consume the hour), push next_read_at a full hour past observed_at on forced ok wakes, and decode typed google.rpc.ErrorInfo(VALIDATION_REQUIRED) into per-account validation_required with local-only validation_url.,
# ]
def refresh_native_quota(*, now=None, cache_dir=api._CACHE_DEFAULT, run=None,
                         login_account=None, host=None, force: bool = False,
                         min_wake_interval: float = MIN_WAKE_INTERVAL):
    """Reserve every hourly attempt durably (or explicit wake within anti-storm floor); never run agy itself."""
    target = NATIVE_STATE if cache_dir is api._CACHE_DEFAULT else Path(cache_dir) / NATIVE_STATE.name
    clock = time.time() if now is None else now
    read_login = login_account or _login_account
    with api._locked(target):
        state = native_state(cache_dir)
        if state.get("error") == "The saved native quota state is unreadable":
            return state
        if force:
            last_attempt = state.get("last_attempt_at")
            if (isinstance(last_attempt, (int, float))
                    and min_wake_interval > 0
                    and last_attempt + min_wake_interval > clock):
                throttled = copy.deepcopy(state)
                throttled["wake_throttled"] = True
                throttled["wake_retry_at"] = last_attempt + min_wake_interval
                return throttled
        elif state.get("next_read_at", 0) > clock:
            # A corrected decoder can recover the already-read verified projection without another invocation.
            resp_acct = state.get("response_account") if isinstance(state.get("response_account"), dict) else None
            if (state.get("response_observed_at", 0) > state.get("last_success_at", 0)
                    and resp_acct and resp_acct.get("identity") and resp_acct.get("label")):
                try:
                    observed = parse_native_quota(state["response"], state["response_observed_at"])
                    _record_verified_reading(state, resp_acct["identity"], resp_acct["label"],
                                             observed, state["response_observed_at"])
                    api._save(target, state)
                except (KeyError, TypeError, ValueError, api.ProviderError):
                    pass
            return state
        prev_next_read_at = state.get("next_read_at", 0)
        has_prev_last_attempt = "last_attempt_at" in state
        prev_last_attempt_at = state.get("last_attempt_at")
        reserved_next_read_at = clock + NATIVE_INTERVAL
        state.update(last_attempt_at=clock, next_read_at=reserved_next_read_at, error=None)
        api._save(target, state)  # A crash or pause after this reservation still consumes the hour.

    # Release the state lock before invoking the host verb so drain/open never deadlock on a paused read.
    before_id, before_label, _ = _login_account_parts(read_login())
    outcome = None
    raw_projected = None
    observed_at = None
    after_id = after_label = None
    after_read = False
    try:
        if run is not None:
            raw_payload = run()
        elif host is not None:
            raw_payload = _native_command(host=host)
        else:
            raw_payload = _native_command()
        observed_at = time.time() if now is None else now
        if isinstance(raw_payload, dict):
            err_info = decode_error_info(raw_payload)
            if err_info is not None:
                raise ValidationRequiredError(validation_url=err_info.get("validation_url"), error_info=err_info)
        raw_projected = _quota_projection(raw_payload)
        after_id, after_label, _ = _login_account_parts(read_login())
        after_read = True
        if before_id is None or after_id is None:
            outcome = ("discarded", "Native quota reading discarded: login account was unknown before or after the read")
        elif before_id != after_id:
            outcome = ("discarded", "Native quota reading discarded: login account changed across the read")
        else:
            observed = parse_native_quota(raw_projected, observed_at)
            outcome = ("ok", (after_id, after_label, observed))
    except Exception as raw_error:
        observed_at = time.time() if now is None else now
        if not after_read:
            after_id, after_label, _ = _login_account_parts(read_login())
        error = _coerce_read_error(raw_error)
        if isinstance(error, QuotaGateClosedError):
            outcome = ("skipped", "neon_gate_closed")
        elif isinstance(error, ValidationRequiredError):
            if before_id is not None and before_id == after_id:
                outcome = ("validation_required", (after_id, after_label, error))
            else:
                outcome = ("failed", "Native quota read failed (validation_required with unverified login); previous observations are retained")
        elif isinstance(error, HostUnavailableError):
            outcome = ("failed", f"Native quota read failed ({type(error).__name__}): {error}; previous observations are retained")
        else:
            outcome = ("failed", f"Native quota read failed ({type(error).__name__}); previous observations are retained")

    with api._locked(target):
        state = native_state(cache_dir)
        if state.get("error") == "The saved native quota state is unreadable":
            return state
        kind, payload = outcome
        if kind == "ok":
            ident, label, observed = payload
            state.update(response=raw_projected, response_observed_at=observed_at,
                         response_account={"identity": ident, "label": label})
            if force:
                state["next_read_at"] = max(state.get("next_read_at", 0), observed_at + NATIVE_INTERVAL)
            _record_verified_reading(state, ident, label, observed, observed_at)
        elif kind == "skipped":
            if payload == "neon_gate_closed":
                if state.get("next_read_at") == reserved_next_read_at:
                    state["next_read_at"] = prev_next_read_at
                if state.get("last_attempt_at") == clock:
                    if has_prev_last_attempt:
                        state["last_attempt_at"] = prev_last_attempt_at
                    else:
                        state.pop("last_attempt_at", None)
            state.update(last_read_status="skipped", last_skipped_at=observed_at, last_skip_reason=payload)
            if state.get("last_success_at", 0) <= clock:
                state["error"] = None
        elif kind == "validation_required":
            ident, label, err = payload
            _record_validation_required(state, ident, label, observed_at, err)
        elif kind == "discarded":
            state.pop("response", None)
            state.pop("response_observed_at", None)
            state.pop("response_account", None)
            state.update(last_read_status="discarded", error=payload)
        else:
            if before_id is not None and before_id == after_id and raw_projected is not None:
                state.update(response=raw_projected, response_observed_at=observed_at,
                             response_account={"identity": after_id, "label": after_label})
            state.update(last_read_status="failed", error=payload)
        api._save(target, state)
        return state


# @beacon[
#   id=oc-usage-neon@save_for_drain,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=H2.4-acct drain touch point: snapshot and stamp the outgoing Neon account's last saved reading and reset times in local meter state as the switch quiesce begins, without invoking agy or quota_read.,
# ]
def save_for_drain(*, now=None, cache_dir=api._CACHE_DEFAULT, login_account=None) -> dict:
    """Save the outgoing account's last quota reading metadata when drain begins; never starts agy."""
    target = NATIVE_STATE if cache_dir is api._CACHE_DEFAULT else Path(cache_dir) / NATIVE_STATE.name
    clock = time.time() if now is None else now
    identity, label, ref = _login_account_parts((login_account or _login_account)())
    with api._locked(target):
        state = native_state(cache_dir)
        if state.get("error") == "The saved native quota state is unreadable":
            return {"ok": False, "saved": False, "identity": identity, "label": ref,
                    "observed_at": None, "resets_at": {}, "at": clock, "error": state["error"]}
        entry = (state.get("accounts") or {}).get(identity) if identity else None
        has_reading = isinstance(entry, dict) and bool(entry.get("windows"))
        if isinstance(entry, dict) and identity and label:
            entry["identity"] = identity
            entry["label"] = label
            entry["saved_at_drain"] = clock
        state["last_drain_save"] = {
            "at": clock,
            "identity": identity,
            "label": label,
            "had_reading": has_reading,
            "observed_at": entry.get("observed_at") if isinstance(entry, dict) else None,
        }
        api._save(target, state)
    resets = {w["id"]: w.get("resets_at") for w in (entry or {}).get("windows") or []
              if isinstance(w, dict) and w.get("id")}
    return {"ok": True, "saved": has_reading, "identity": identity, "label": ref,
            "observed_at": entry.get("observed_at") if isinstance(entry, dict) else None,
            "resets_at": resets, "at": clock}


# @beacon[
#   id=oc-usage-neon@first_read_for_open,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=H2.4-acct neon_gate open touch point: run one fresh quota_read outside the hourly cadence using the open's one-use token, require exit 0 with Gemini Models 5h and weekly remaining_fraction and reset_time attributed to the expected account identity (never a cached reading), and return typed validation_required (carrying local validation_url) or quota_unread on refusal.,
# ]
def first_read_for_open(*, expected_account, token=None, now=None, cache_dir=api._CACHE_DEFAULT,
                        run=None, login_account=None, host=None) -> dict:
    """Run one fresh, uncached verification read on the new login for neon_gate open."""
    target = NATIVE_STATE if cache_dir is api._CACHE_DEFAULT else Path(cache_dir) / NATIVE_STATE.name
    clock = time.time() if now is None else now
    read_login = login_account or _login_account
    if isinstance(expected_account, dict):
        expected_id, expected_label, expected_ref = _login_account_parts(expected_account)
    elif isinstance(expected_account, str) and expected_account.strip():
        expected_label = expected_account.strip().removeprefix("neon:")
        expected_ref = f"neon:{expected_label}"
        expected_id = _enrolled_identity_for_label(expected_label)
    else:
        expected_id, expected_label, expected_ref = None, None, "neon:unknown"
    if expected_id is None:
        return {"ok": False, "code": "account_not_expected", "identity": None, "label": expected_ref,
                "reason": f"expected Neon account {expected_ref} has no enrolled identity"}

    before_id, before_label, before_ref = _login_account_parts(read_login())
    if before_id != expected_id:
        return {"ok": False, "code": "account_not_expected", "identity": before_id, "label": before_ref,
                "reason": f"signed-in Neon account {before_ref} does not match expected {expected_ref}"}

    after_id, after_label, after_ref = None, None, "neon:unknown"
    after_read = False
    try:
        if run is not None:
            raw_payload = run()
        elif token is not None or host is not None:
            raw_payload = _native_command(token=token, host=host)
        else:
            raw_payload = _native_command()
        observed_at = time.time() if now is None else now
        if isinstance(raw_payload, dict):
            err_info = decode_error_info(raw_payload)
            if err_info is not None:
                raise ValidationRequiredError(validation_url=err_info.get("validation_url"), error_info=err_info)
        raw_projected = _quota_projection(raw_payload)
        after_id, after_label, after_ref = _login_account_parts(read_login())
        after_read = True
        if after_id != expected_id or before_id != after_id:
            return {"ok": False, "code": "quota_unread", "identity": after_id, "label": after_ref,
                    "reason": "login account changed or became unknown during the switch verification read"}
        observed = parse_native_quota(raw_projected, observed_at, require_reset_time=True)
    except Exception as raw_error:
        observed_at = time.time() if now is None else now
        if not after_read:
            after_id, after_label, after_ref = _login_account_parts(read_login())
        error = _coerce_read_error(raw_error)
        if isinstance(error, QuotaGateClosedError):
            return {"ok": False, "code": "neon_gate_closed", "identity": after_id, "label": after_ref,
                    "reason": "quota_read refused: Neon start gate is closed or open token is invalid/consumed"}
        if isinstance(error, ValidationRequiredError):
            if before_id == expected_id and after_id == expected_id:
                with api._locked(target):
                    state = native_state(cache_dir)
                    if state.get("error") != "The saved native quota state is unreadable":
                        _record_validation_required(state, expected_id, after_label or expected_label, observed_at, error)
                        api._save(target, state)
                step = (f"open {error.validation_url} and complete Google's verification, then retry neon_gate open"
                        if error.validation_url else
                        "complete Google's account verification, then retry neon_gate open")
                return {
                    "ok": False,
                    "code": "validation_required",
                    "identity": expected_id,
                    "label": after_ref,
                    "validation_url": error.validation_url,
                    "error_info": error.error_info,
                    "reason": f"Google requires account verification (VALIDATION_REQUIRED): {step}",
                }
            return {"ok": False, "code": "quota_unread", "identity": after_id, "label": after_ref,
                    "reason": "login account changed during validation_required refusal"}
        with api._locked(target):
            state = native_state(cache_dir)
            if state.get("error") != "The saved native quota state is unreadable":
                state.update(last_read_status="failed",
                             error=f"Native quota read failed ({type(error).__name__}); previous observations are retained")
                api._save(target, state)
        return {"ok": False, "code": "quota_unread", "identity": after_id, "label": after_ref,
                "reason": f"fresh quota read did not succeed ({api._safe_error(error)})"}

    with api._locked(target):
        state = native_state(cache_dir)
        if state.get("error") == "The saved native quota state is unreadable":
            return {"ok": False, "code": "quota_unread", "identity": expected_id, "label": after_ref,
                    "reason": state["error"]}
        state.update(last_attempt_at=clock, next_read_at=clock + NATIVE_INTERVAL,
                     response=raw_projected, response_observed_at=observed_at,
                     response_account={"identity": expected_id, "label": after_label})
        entry = _record_verified_reading(state, expected_id, after_label, observed, observed_at)
        api._save(target, state)
    return {
        "ok": True,
        "code": None,
        "identity": expected_id,
        "label": after_ref,
        "observed_at": observed_at,
        "windows": entry["windows"],
        "attribution": entry["attribution"],
    }


def signed_in_validation_required(*, cache_dir=api._CACHE_DEFAULT, login_account=None) -> dict | None:
    """Return the signed-in Neon account's validation_required record, or None when clear or switched away."""
    state = native_state(cache_dir)
    accounts = state.get("accounts") or {}
    blocked = {key: row for key, row in accounts.items()
               if isinstance(row, dict) and isinstance(row.get("validation_required"), dict)
               and row["validation_required"].get("state") == "validation_required"}
    if not blocked:
        return None
    identity, _, ref = _login_account_parts((login_account or _login_account)())
    if identity is None:
        return None
    entry = blocked.get(identity)
    if entry is None:
        return None
    vr = entry["validation_required"]
    return {
        "identity": identity,
        "label": ref,
        "state": "validation_required",
        "reason": vr.get("reason") or "VALIDATION_REQUIRED",
        "since": vr.get("since"),
        "validation_url": vr.get("validation_url"),
    }


# @beacon[
#   id=oc-usage-neon@project_neon_reading,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Project cached native manual or pooled evidence at the viewing clock without advancing observation time; a signed-out account never shows a live reading and projects full after reset only once its recorded reset has passed, while validation_required keeps the account blocked.,
# ]
def project_neon_reading(reading, now, *, signed_in=None):
    """One freshness and signed-out projection for CLI, normalized accounts and cached App readback."""
    result = copy.deepcopy(reading)
    data = result.setdefault("provider_data", {})
    if signed_in is not None:
        data["signed_in"] = signed_in
    elif "signed_in" in data:
        signed_in = data["signed_in"]
    measurement = data.get("measurement")
    if measurement not in ("native", "manual", "pooled_estimate"):
        return result
    if data.get("validation_required") is True:
        observed = result.get("observed_at")
        age = max(0, now - observed) if isinstance(observed, (int, float)) else None
        result.update(age_seconds=age, stale=True, status="auth_needed", ok=False)
        data.update(account_state="validation_required", observation_state="blocked",
                    expired_windows=[], projected=False, projected_windows=[])
        if not data.get("observed_windows") and result.get("windows"):
            data["observed_windows"] = copy.deepcopy(result.get("windows") or [])
        for window in result.get("windows") or []:
            reset = window.get("resets_at")
            if reset is not None and reset <= now:
                data["expired_windows"].append(window["id"])
            window.update(used=None, remaining=None, percent_used=None)
        return result
    observed = result.get("observed_at")
    if not isinstance(observed, (int, float)):
        return result
    age = max(0, now - observed)
    if not data.get("observed_windows"):
        data["observed_windows"] = copy.deepcopy(result.get("windows") or [])
    if signed_in is False and measurement != "pooled_estimate":
        expired, projected = [], []
        for window in result.get("windows") or []:
            reset = window.get("resets_at")
            if reset is not None and reset <= now:
                expired.append(window["id"])
                projected.append(window["id"])
            # A signed-out account never shows a live reading: only its recorded reset and post-reset projection.
            window.update(used=None, remaining=None, percent_used=None)
        result.update(age_seconds=age, stale=True, status="stale", ok=False)
        data.update(
            observation_state="projected" if projected else "signed_out",
            account_state="projected" if projected else "signed_out",
            expired_windows=expired,
            projected=bool(projected),
            projected_windows=projected,
        )
        return result
    if measurement == "pooled_estimate":
        stale = bool(result.get("stale"))
    else:
        stale = age > (NATIVE_INTERVAL if measurement == "native" else MANUAL_STALE_AFTER)
    result.update(age_seconds=age, stale=stale or bool(result.get("error")),
                  status="stale" if stale or result.get("error") else "ok",
                  ok=not stale and not result.get("error"))
    data.update(observation_state=("pooled" if measurement == "pooled_estimate" else
                                   "historical" if result["stale"] else "current"),
                account_state="stale" if result["stale"] else "ok",
                expired_windows=[], projected=False, projected_windows=[])
    for window in result.get("windows") or []:
        reset = window.get("resets_at")
        if reset is not None and reset <= now:
            data["expired_windows"].append(window["id"])
            window.update(used=None, remaining=None, percent_used=None)
    return result


def _moment(value):
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return date.timestamp() if date.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _call(row, native, *, include_checkpoints=False):
    """Extract only invocation identity, time and disjoint counts; never retain content."""
    checkpoint = row.get("type") == "CHECKPOINT" and row.get("source") == "SYSTEM"
    if checkpoint and not include_checkpoints:
        return None
    if not checkpoint and (row.get("type") != "PLANNER_RESPONSE" or row.get("source") != "MODEL"):
        return None
    status = row.get("status")
    if status == "RUNNING":
        return None
    if any(row.get(key) is True for key in ("partial", "truncated", "content_truncated", "is_truncated")):
        raise api.ProviderError("Neon invocation explicitly reports incomplete data")
    errored = not checkpoint and status == "ERROR"
    if (status != "DONE" and not errored) or (not checkpoint and row.get("model") not in MODELS):
        raise api.ProviderError("Neon invocation has an unknown completion or model")
    step, stamp = row.get("step_index"), _moment(row.get("created_at"))
    counts = [row.get(key) for key in ("input_tokens", "cache_read_tokens", "output_tokens")]
    if (not isinstance(native, str) or not native or type(step) is not int or step < 0 or stamp is None
            or any(type(n) is not int or n < 0 for n in counts)):
        raise api.ProviderError("Neon invocation has missing or invalid identity, timestamp or token counts")
    return {"native": native, "step": step, "at": stamp, "tokens": counts,
            "model": None if checkpoint else row["model"],
            **({"kind": "checkpoint"} if checkpoint else {}),
            **({"status": "ERROR"} if errored else {})}


def _merge(calls, row):
    key = row["native"], row["step"]
    if key in calls and calls[key] != row:
        raise api.ProviderError("Neon invocation observations disagree; estimate is unknown")
    calls[key] = row


# @beacon[
#   id=oc-usage-neon@_transcript,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Decode exact scalar usage through the shared pure transcript adapter: an unchanged complete prefix reuses its parse, growth decodes only the appended suffix after the previous prefix SHA-256 verifies, and replacements, rewrites and truncations replay from zero. Unfinished trailing rows stay pending; only scalar counts and in-memory prefix witnesses survive.,
# ]
def _transcript(path, native, cached, *, include_checkpoints=False):
    """Read exact scalar usage through the one shared adapter; decode only a verified suffix."""
    path = Path(path)
    stat = path.stat()
    signature = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
    old = cached.get(str(path)) or {}
    if (old.get("signature") == signature and old.get("native") == native
            and (not include_checkpoints or "checkpoints" in old)):
        return old, True
    prefix_key = (str(path), native, include_checkpoints)
    previous = _TRANSCRIPT_PREFIXES.get(prefix_key)
    offset, previous_inode = 0, None
    if (previous is not None and previous[0] == old.get("signature")
            and old.get("native") == native and signature[:2] == previous[0][:2]
            and stat.st_size > previous[0][2]
            and (not include_checkpoints or "checkpoints" in old)
            and _verified_prefix(path, previous[1], previous[2])):
        offset, previous_inode = previous[1], previous[3]
    try:
        snapshot = agy_transcript.read_transcript(path, byte_offset=offset, prev_inode=previous_inode)
    except ValueError as error:
        raise api.ProviderError(f"Neon transcript is unknown: {error}") from None
    calls, checkpoints = {}, {}
    if offset:
        calls = {(call["native"], call["step"]): call for call in old["calls"]}
        checkpoints = {(call["native"], call["step"]): call for call in old.get("checkpoints", [])}
    for _, _, row in snapshot["entries"]:
        if (not isinstance(row, dict) or row.get("type") not in
                {"USER_INPUT", "SYSTEM_MESSAGE", "GENERIC", "CHECKPOINT", "PLANNER_RESPONSE", "ERROR_MESSAGE"}
                or not isinstance(row.get("source"), str)
                or (row["type"] == "PLANNER_RESPONSE" and row["source"] != "MODEL")
                or (row["type"] == "ERROR_MESSAGE" and row["source"] != "SYSTEM")):
            raise api.ProviderError("Neon transcript format is unknown")
        if row["type"] == "ERROR_MESSAGE" and any(
                row.get(key) is not None for key in ("input_tokens", "cache_read_tokens", "output_tokens")):
            raise api.ProviderError("Neon transcript contains a token-bearing error message")
        if row["type"] not in {"PLANNER_RESPONSE", "CHECKPOINT"} and any(
                row.get(key) not in (None, 0) for key in ("input_tokens", "cache_read_tokens", "output_tokens")):
            raise api.ProviderError("Neon transcript contains an unrecognized usage-bearing record")
        call = _call(row, native, include_checkpoints=include_checkpoints)
        if call is not None:
            _merge(checkpoints if call.get("kind") == "checkpoint" else calls, call)
    signature = [snapshot["source_identity"][0], snapshot["file_identity"][0],
                 snapshot["file_identity"][1], snapshot["file_identity"][2]]
    _TRANSCRIPT_PREFIXES[prefix_key] = (signature, snapshot["offset"], snapshot["prefix_sha256"], snapshot["inode"])
    return {"signature": signature, "native": native, "calls": list(calls.values()),
             **({"checkpoints": list(checkpoints.values())} if include_checkpoints else {})}, False


def _verified_prefix(path, length, digest):
    """Return whether the first ``length`` bytes still hash to the recorded complete prefix."""
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(length)
    except OSError:
        return False
    return len(raw) == length and hashlib.sha256(raw).hexdigest() == digest


def _candidate_source(source):
    """One source row with a committed absolute frontier and no already-typed continuity failure."""
    path, offset = source.get("path"), source.get("offset")
    if not isinstance(path, str) or not Path(path).is_absolute():
        return False
    if type(offset) is not int or offset < 0:
        return False
    if source.get("continuity_lost") is True or source.get("prefix_ok") is False:
        return False
    return source.get("ok") is not False or source.get("pending") is True


def _verify_source_snapshot(source, snapshot):
    """Return an unknown-usage reason when the supplied source witnesses disagree with the read prefix."""
    expected_identity = source.get("file_identity")
    if expected_identity is not None and expected_identity != snapshot["source_identity"]:
        return "Neon source file identity changed or was replaced; usage is unknown"
    expected_prefix = source.get("prefix_sha256")
    if isinstance(expected_prefix, str) and expected_prefix != snapshot["prefix_sha256"]:
        return "Neon source prefix checksum changed; usage is unknown"
    expected_tail = source.get("tail_sha256")
    if isinstance(expected_tail, str) and expected_tail != snapshot["tail_sha256"]:
        return "Neon source tail checksum changed; usage is unknown"
    if not isinstance(expected_prefix, str) and not isinstance(expected_tail, str) and snapshot["offset"] > 0:
        return "Neon source prefix has no verification witness; usage is unknown"
    return None


def _source_scalars(source_path, native, source, include_checkpoints):
    """Project one committed source prefix through the shared adapter and verify every supplied witness."""
    try:
        target = Path(source_path)
        stat = target.stat()
        frontier = source["offset"]
        expected = (tuple(source["file_identity"]) if isinstance(source.get("file_identity"), (list, tuple))
                    else source.get("file_identity"),
                    source.get("prefix_sha256"), source.get("tail_sha256"), native, include_checkpoints)
        key = (str(target.resolve()), stat.st_dev, stat.st_ino, stat.st_size,
               stat.st_mtime_ns, frontier, *expected)
        with _NATIVE_LOCK:
            cached = _NATIVE_SCALARS.get(key)
        if cached is not None:
            return cached
        try:
            snapshot = agy_transcript.read_transcript(target, through=frontier)
        except (OSError, ValueError) as error:
            failure = f"Neon source prefix is unavailable: {type(error).__name__}: {error}"
            result = ([], failure)
        else:
            failure = _verify_source_snapshot(source, snapshot)
            if failure is not None:
                result = ([], failure)
            else:
                calls = {}
                try:
                    for _, _, row in snapshot["entries"]:
                        call = _call(row, native, include_checkpoints=include_checkpoints)
                        if call is not None:
                            _merge(calls, call)
                except api.ProviderError as error:
                    result = ([], str(error))
                else:
                    result = (list(calls.values()), None)
        with _NATIVE_LOCK:
            if len(_NATIVE_SCALARS) > 1024:
                _NATIVE_SCALARS.clear()
            _NATIVE_SCALARS[key] = result
        return result
    except OSError as error:
        return [], f"Neon source is unavailable: {type(error).__name__}: {error}"


# @beacon[
#   id=oc-usage-neon@_native_rows,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Project each host-observed Neon source row's committed complete-line prefix through the shared pure transcript adapter, verifying supplied file identity, prefix SHA-256 and tail SHA-256 witnesses and memoizing by actual file identity, size, mtime_ns and byte frontier. Unknown usage and continuity failures surface as read_calls' existing issue path; no stored native body rows, record-set versions or SQLite triggers are read.,
# ]
def _native_rows(db, path, include_checkpoints):
    """Read host source metadata, then verified adapter rows for each committed prefix."""
    executions = {}
    for host, raw_body in db.execute("SELECT host_uuid, body FROM agy_records WHERE kind='execution'"):
        try:
            body = json.loads(raw_body)
        except (TypeError, ValueError):
            continue
        if isinstance(body, dict) and isinstance(body.get("native_session_id"), str):
            executions[host] = body["native_session_id"]
    sources = []
    for host, record_key, raw_body in db.execute(
            "SELECT host_uuid, record_key, body FROM agy_records WHERE kind='source'"):
        try:
            row = json.loads(raw_body)
        except (TypeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        if (isinstance(record_key, str) and record_key.isdigit() and int(record_key) >= 1
                and str(int(record_key)) == record_key):
            row = {**row, "generation": row.get("generation", int(record_key))}
        sources.append((host, row))
    rows = []
    for host, source in sources:
        native = source.get("native_session_id")
        native = native if isinstance(native, str) and native else executions.get(host)
        generation = source.get("generation")
        if not isinstance(native, str) or not native or type(generation) is not int or generation < 1:
            continue
        if not _candidate_source(source):
            continue
        calls, failure = _source_scalars(source["path"], native, source, include_checkpoints)
        if failure is not None:
            rows.append((host, native, None, generation, None, failure))
            continue
        for call in calls:
            rows.append((host, native, call["step"], generation, call, None))
    return rows


# @beacon[
#   id=oc-usage-neon@read_calls,
#   slice_labels=opc-basic,opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Read the exact usage snapshot with native scalar projections projected from host source metadata and the shared adapter's committed complete-line prefixes, and transcript suffixes verified against their previous prefix. Source classification and possible-generation completeness stay unchanged; partial recovery never becomes a strict quota estimate.,
# ]
def read_calls(path, cache, *, partial=False, include_executions=False, include_checkpoints=False):
    """Read one exact usage snapshot incrementally; preserve strict and partial source semantics."""
    from claude_headless import agy_context

    calls, stored, sources, seen_sources = {}, {}, [], set()
    executions, possible_generations, classified_by_host = {}, {}, {}
    errors, rejected = [], set()

    def issue(host, error):
        if not partial:
            raise error
        errors.append({"host": host, "reason": api._safe_error(error)})

    with closing(sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=3)) as db:
        db.execute("BEGIN")
        for host, encoded in db.execute(
                "SELECT host_uuid, json_extract(body, '$.native_session_id', '$.native_tier.name', "
                "'$.execution_id', '$.model', '$.effort', '$.agent', '$.program', '$.socket', "
                "'$.parent', '$.labels', '$.first_launched_at') "
                "FROM agy_records WHERE kind='execution'"):
            fields = ("native", "tier", "execution_id", "model", "effort", "agent", "program",
                      "socket", "parent", "labels", "first_launched_at")
            executions[host] = dict(zip(fields, json.loads(encoded)))
        for host, gen in db.execute(
                "SELECT DISTINCT host_uuid, json_extract(body, '$.generation') "
                "FROM agy_records WHERE kind='receipt' "
                "AND json_extract(body,'$.write_intent')=1 "
                "AND json_extract(body,'$.status') IS NOT 'not admitted'"):
            possible_generations.setdefault(host, set()).add(gen)
        for host, record_key, raw_body in db.execute(
                "SELECT host_uuid, record_key, body FROM agy_records WHERE kind='source'"):
            try:
                row = json.loads(raw_body)
            except (TypeError, ValueError):
                issue(host, api.ProviderError("A host-observed Neon source record is corrupt: invalid JSON"))
                continue
            if (isinstance(row, dict) and "generation" not in row
                    and isinstance(record_key, str) and record_key.isdigit()
                    and int(record_key) >= 1 and str(int(record_key)) == record_key):
                row = dict(row, generation=int(record_key))
            status = agy_context.classify_source(
                row, execution_native=(executions.get(host) or {}).get("native"))
            if status.cohort == "corrupt":
                issue(host, api.ProviderError(f"A host-observed Neon source record is corrupt: {status.reason}"))
                continue
            host_sources = classified_by_host.setdefault(host, {})
            if status.generation in host_sources:
                issue(host, api.ProviderError(
                    "Duplicate Neon source records exist for the same generation; usage is unknown"))
                continue
            host_sources[status.generation] = status
            if status.cohort == "observed":
                source_key = (host, executions[host]["native"], status.path)
                if source_key not in seen_sources:
                    seen_sources.add(source_key)
                    sources.append(source_key)
        for host, native, step, gen, call, error_text in _native_rows(db, path, include_checkpoints):
            try:
                if host not in executions or native != executions[host]["native"]:
                    raise api.ProviderError("Neon invocation and execution identities disagree")
                possible_generations.setdefault(host, set()).add(gen)
                if error_text is not None:
                    raise api.ProviderError(error_text)
                if call is not None:
                    _merge(stored, {**call, "tokens": list(call["tokens"])})
            except api.ProviderError as error:
                if native and type(step) is int and (native, step) in stored:
                    rejected.add((native, step))
                issue(host, error)
    for host, gens in possible_generations.items():
        host_sources = classified_by_host.get(host) or {}
        ordered_gens = sorted(
            gens,
            key=lambda g: (0, 0) if g is None else ((1, g) if type(g) is int else (2, 0)),
        )
        for gen in ordered_gens:
            if gen is None:
                has_observed = any(st.cohort == "observed" for st in host_sources.values())
                has_lost = any(st.continuity_lost for st in host_sources.values())
                if has_lost:
                    issue(host, api.ProviderError(
                        "Neon transcript continuity was lost on a generation with submitted input; usage is unknown"))
                elif not has_observed:
                    issue(host, api.ProviderError(
                        "A possibly submitted Neon execution has no recorded transcript; usage is unknown"))
            elif type(gen) is int and gen >= 1:
                gen_status = host_sources.get(gen)
                if gen_status is not None and gen_status.continuity_lost:
                    issue(host, api.ProviderError(
                        "Neon transcript continuity was lost on a generation with submitted input; usage is unknown"))
                    continue
                covered = any(
                    g_obs >= gen and st.cohort == "observed"
                    and not any(
                        host_sources[gx].continuity_lost
                        for gx in host_sources
                        if gen <= gx <= g_obs
                    )
                    for g_obs, st in host_sources.items()
                )
                if not covered:
                    issue(host, api.ProviderError(
                        "A possibly submitted Neon generation has no intact post-input transcript observation; "
                        "usage is unknown"))
            else:
                issue(host, api.ProviderError(
                    "A possibly submitted Neon generation is invalid; usage is unknown"))
    files, hits = {}, 0
    for host, native, source in sources:
        try:
            parsed, hit = _transcript(source, native, cache, include_checkpoints=include_checkpoints)
            files[source] = parsed
            hits += int(hit)
            for call in parsed["calls"] + (parsed.get("checkpoints", []) if include_checkpoints else []):
                try:
                    _merge(calls, call)
                except api.ProviderError as error:
                    rejected.add((call["native"], call["step"]))
                    issue(host, error)
        except (OSError, ValueError, api.ProviderError) as error:
            issue(host, error)
    host_only = 0
    for key, value in stored.items():
        if key not in calls:
            issue(value["native"], api.ProviderError(
                "A retained Neon invocation has no matching complete transcript row; history is partial"))
            calls[key] = value
            host_only += 1
        elif calls[key] != value:
            rejected.add(key)
            issue(value["native"], api.ProviderError("Neon transcript and host invocation counts disagree; usage is unknown"))
    for key in rejected:
        calls.pop(key, None)
    evidence = {
        "files": files, "cache_hits": hits, "host_invocations": len(stored),
        "native_invocations": len(calls), "plan_tiers": sorted({e["tier"] for e in executions.values() if e["tier"]}),
    }
    if partial:
        evidence.update(source_errors=errors, host_only_invocations=host_only, conflicting_invocations=len(rejected))
    if include_executions:
        evidence["executions"] = executions
    return sorted(calls.values(), key=lambda c: c["at"]), evidence


# @beacon[
#   id=oc-usage-neon@read_history,
#   slice_labels=opc-basic,opc-neon-usage,
#   kind=ast,
#   comment=Recheck usage source identities while reusing unchanged native scalar projections and verified transcript prefixes; save the existing scalar cache only when its files changed. Strict estimates and partial ledger recovery retain their distinct source-error semantics.,
# ]
def read_history(*, path=None, cache_dir=api._CACHE_DEFAULT, force=False, partial=False,
                 include_executions=False, include_checkpoints=False):
    """Read incremental scalar history; unchanged files cause no scalar-cache rewrite or native command."""
    directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
    cache_path = directory / "neon-native-scalars.json"
    with api._locked(cache_path):
        try:
            cache = json.loads(cache_path.read_text())
            cache = cache.get("files", {}) if cache.get("schema") == 1 and not force else {}
        except (OSError, ValueError, AttributeError):
            cache = {}
        calls, evidence = read_calls(path or HOST_DB, cache, partial=partial, include_executions=include_executions,
                                    include_checkpoints=include_checkpoints)
        if cache != evidence["files"]:
            try:
                api._save(cache_path, {"schema": 1, "files": evidence["files"]})
            except OSError:
                evidence["cache_error"] = "The local scalar cache could not be saved; this read is not cached."
        return calls, evidence


# @beacon[
#   id=oc-usage-neon@calibrate_reading,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Validate a dated hand reading; fit the pooled host calibration only when calls are supplied and keep named observations independent of pooled history.,
# ]
def calibrate_reading(payload, calls=None):
    """Validate hand evidence; only the legacy host path fits an API-value allowance."""
    if (not isinstance(payload, dict) or payload.get("bucket") != "Gemini Models"
            or not isinstance(payload.get("taken_by"), str) or not payload["taken_by"]):
        raise api.ProviderError("A manual Neon calibration needs the Gemini Models bucket and who took the reading")
    observed = _moment(payload.get("taken_at"))
    if observed is None or not isinstance(payload.get("windows"), dict):
        raise api.ProviderError("A manual Neon calibration needs its observation time and windows")
    fitted = {}
    for identifier, _, seconds, _ in WINDOWS:
        row = payload["windows"].get(identifier) or {}
        if not isinstance(row, dict):
            raise api.ProviderError("A manual Neon window must contain a fraction and reset")
        remaining, reset = row.get("remaining_fraction"), _moment(row.get("resets_at"))
        if (type(remaining) not in (int, float) or not math.isfinite(remaining) or not 0 <= remaining <= 1
                or reset is None or not reset - seconds <= observed < reset):
            raise api.ProviderError(f"The manual {identifier} fraction or reset cannot calibrate an allowance")
        if calls is None:
            fitted[identifier] = {"remaining_fraction": remaining, "resets_at": reset}
            continue
        if remaining == 1:
            raise api.ProviderError("A full remaining fraction cannot fit the pooled allowance")
        members = [call for call in calls if reset - seconds <= call["at"] <= observed and call["model"] in MODELS]
        counts = [sum(call["tokens"][i] for call in members) for i in range(3)]
        value = sum(n * rate for n, rate in zip(counts, PRICES)) / 1_000_000
        if not members or value <= 0:
            raise api.ProviderError(f"No priced native calls are available inside the manual {identifier} window")
        fitted[identifier] = {
            "remaining_fraction": remaining, "used_fraction": 1 - remaining,
            "resets_at": reset, "starts_at": reset - seconds, "api_value_usd": value,
            "allowance_usd": value / (1 - remaining), "calls": len(members), "tokens": counts,
        }
    return {"schemaVersion": 1, "observations": 1, "bucket": "Gemini Models",
            "taken_at": payload["taken_at"], "observed_at": observed, "taken_by": payload["taken_by"],
            "source_record": payload.get("source_record"), "windows": fitted}


def _calibration(directory, account="host"):
    """Read one saved observation without assigning pooled history to a named account."""
    path = directory / CALIBRATION_FILE
    try:
        result = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise api.ProviderError("The saved manual Neon calibration is unreadable") from None
    if account != "host":
        row = (result.get("accounts") or {}).get(account)
        return calibrate_reading(row) if row is not None else None
    if isinstance(result, dict) and set(result) <= {"schemaVersion", "accounts"}:
        return None
    if (not isinstance(result, dict) or result.get("schemaVersion") != 1
            or result.get("observations") != 1 or result.get("bucket") != "Gemini Models"
            or _moment(result.get("observed_at")) is None):
        raise api.ProviderError("The saved manual Neon calibration has an unknown shape")
    for identifier, _, _, _ in WINDOWS:
        row = (result.get("windows") or {}).get(identifier) or {}
        if (type(row.get("allowance_usd")) not in (int, float)
                or not math.isfinite(row["allowance_usd"]) or row["allowance_usd"] <= 0
                or _moment(row.get("resets_at")) is None):
            raise api.ProviderError("The saved manual Neon calibration has an invalid window")
    return result


# @beacon[
#   id=oc-usage-neon@import_manual_reading,
#   slice_labels=opc-basic,opc-neon-usage,
#   kind=ast,
#   comment=Import dated Gemini Models evidence into the existing observation document; named accounts retain independent hand readings while the host path alone fits pooled allowances, with no native quota invocation.,
# ]
def import_manual_reading(payload, *, account="host", cache_dir=api._CACHE_DEFAULT, path=None):
    """Save explicit hand evidence without spending the native hourly read."""
    calls = read_history(path=path, cache_dir=cache_dir)[0] if account == "host" else None
    result = calibrate_reading(payload, calls)
    directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
    target = directory / CALIBRATION_FILE
    with api._locked(target):
        try:
            saved = json.loads(target.read_text())
        except FileNotFoundError:
            saved = {"schemaVersion": 1}
        if account == "host":
            result["accounts"] = saved.get("accounts") or {}
            api._save(target, result)
        else:
            saved.setdefault("accounts", {})[account] = payload
            api._save(target, saved)
    return result


# @beacon[
#   id=oc-usage-neon@parse_neon,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Price pooled native calls into provisional or hand-calibrated windows explicitly scoped to unattributed host history, never one named account or purchased cash.,
# ]
def parse_neon(calls, now, calibration=None):
    """Price native counts at or before now; bounded post-now calls are pending, farther ones fail unknown."""
    if calibration and calibration["observed_at"] > now:
        raise api.ProviderError("The manual Neon calibration is after this reading's clock")
    priced = []
    pending_future_calls = 0
    max_future_skew = 0.0
    errored_calls = 0
    for call in calls:
        skew = call["at"] - now
        if skew > MAX_FUTURE_SKEW:
            raise api.ProviderError("Neon invocation timestamp is in the future")
        if skew > 0:
            pending_future_calls += 1
            if skew > max_future_skew:
                max_future_skew = skew
            continue
        if call.get("status") == "ERROR":
            errored_calls += 1
        usd = sum(n * rate for n, rate in zip(call["tokens"], PRICES)) / 1_000_000
        if usd > 0:
            priced.append((call["at"], usd, call["tokens"]))
    windows, rates, totals, reset_sources = [], {}, {}, {}
    for identifier, kind, seconds, allowance in WINDOWS:
        reference = (calibration.get("windows") or {}).get(identifier) if calibration else None
        start, reset, basis = None, None, "assumed first use"
        if reference:
            allowance = reference["allowance_usd"]
            known_reset = reference["resets_at"]
            if now < known_reset:
                start, reset, basis = known_reset - seconds, known_reset, "Google hand reading"
            elif identifier == "weekly":
                reset = known_reset + (math.floor((now - known_reset) / seconds) + 1) * seconds
                start, basis = reset - seconds, "inferred weekly cadence after the recorded reset"
            else:
                basis = "inferred first observed use after the recorded reset"
        if start is None:
            for stamp, _, _ in priced:
                if reference and stamp < reference["resets_at"]:
                    continue
                if start is None or stamp >= start + seconds:
                    start = stamp
            reset = start + seconds if start is not None else None
        if start is None or reset is None or now >= reset:
            raise api.ProviderError(f"No completed Neon calls in the current {identifier} window; room is unknown")
        members = [(stamp, usd, tokens) for stamp, usd, tokens in priced if stamp >= start]
        if not members:
            raise api.ProviderError(f"No completed Neon calls in the current {identifier} window; room is unknown")
        used = sum(usd for _, usd, _ in members)
        percent = used / allowance * 100
        windows.append({
            "id": identifier, "label": f"{identifier} (estimated)", "kind": kind, "seconds": seconds,
            "unit": "usd", "used": used, "limit": allowance, "remaining": max(0, allowance - used),
            "percent_used": min(percent, 100), "resets_at": reset,
            "reset_semantics": "timestamp", "scope": "product", "model": None,
        })
        rates[identifier] = {}
        for name, horizon in (("h1", 3600), ("h6", 21600)):
            since = max(start, now - horizon)
            hours = (now - since) / 3600
            rates[identifier][name] = {
                "rate": (sum(usd for stamp, usd, _ in members if stamp >= since) / allowance * 100 / hours
                         if hours > 0 else None),
                "measured_over_hours": hours,
            }
        totals[identifier] = {"calls": len(members), "api_value_usd": used, "unclamped_percent": percent,
                              "tokens": [sum(tokens[i] for _, _, tokens in members) for i in range(3)]}
        reset_sources[identifier] = basis
    notes = list(NOTES)
    data = {"estimated": True, "measurement": "pooled_estimate", "observation_state": "pooled",
            "account_identity": "unknown",
            "assumed_resets": any(value != "Google hand reading" for value in reset_sources.values()),
            "burn_per_hour": rates, "totals": totals, "calibration_source": "[ap:XFNFQR]",
            "reset_sources": reset_sources, "errored_calls": errored_calls,
            "pending_future_calls": pending_future_calls,
            "pending_future_skew_limit_seconds": MAX_FUTURE_SKEW}
    if pending_future_calls:
        data["pending_future_max_skew_seconds"] = round(max_future_skew, 3)
    if calibration:
        age = max(0, now - calibration["observed_at"])
        data.update(calibration_source=calibration.get("source_record"), calibration=calibration,
                    manual_reading_age_seconds=age, manual_reading_stale=age > MANUAL_STALE_AFTER)
        notes = [
            f"Estimate calibrated to one Google hand reading at {calibration['taken_at']} (n=1), "
            f"taken by {calibration['taken_by']}; only the Gemini Models bucket is used.",
            "The saved fraction has its original observation clock, not this local evaluation time; "
            + ("that manual quota observation is stale." if age > MANUAL_STALE_AFTER else
               f"that manual quota observation is {age:.0f} seconds old."),
            "Known reset times come from that reading; any cadence after them is inferred: "
            + "; ".join(f"{key}: {value}" for key, value in reset_sources.items()) + ".",
            "Allowances are fitted from our known calls divided by the reported used fraction. Outside-host "
            "use makes that fitted allowance read low; unknown call-completion timing limits this one-point fit.",
            *NOTES[2:],
        ]
    if pending_future_calls:
        noun = "call" if pending_future_calls == 1 else "calls"
        notes.append(
            f"Excluded {pending_future_calls} pending Neon {noun} stamped after this reading's clock "
            f"(up to {max_future_skew:.1f}s ahead, within the {MAX_FUTURE_SKEW}s skew bound); "
            "counted on the next read."
        )
    return {"windows": windows, "balances": [], "plan": "Ultra $200 (assumed)",
            "notes": notes, "provider_data": data}


# @beacon[
#   id=oc-usage-neon@read_neon,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Read one persisted native or hand account observation by immutable identity hash, projecting signed-out accounts without live readings and surfacing typed validation_required (with local-only validation_url), or the separate pooled host estimate.,
# ]
def _read_neon(*, now=None, cache_dir=api._CACHE_DEFAULT, path=None, force=False,
               account="host", identity=None, login_account=None, **_):
    """Read one account's cached evidence; only refresh_native_quota and first_read_for_open own host reads."""
    account = account or "host"
    raw_identity = identity or _.get("credential_id")
    acct_id = identity_hash(raw_identity)
    spec = api.PROVIDERS["neon"]
    stamp = api._account(label=account, identity=acct_id, active=None,
                         binding="Pooled host history; not a known login" if account == "host" else
                         "Native verified identity" if acct_id else "Operator label; native identity unknown")
    try:
        current = time.time() if now is None else now
        directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
        state = native_state(cache_dir)
        if account != "host":
            accounts_map = state.get("accounts") or {}
            candidates = []
            if acct_id:
                candidates.append(accounts_map.get(acct_id))
            if isinstance(raw_identity, str) and raw_identity and raw_identity != acct_id:
                candidates.append(accounts_map.get(raw_identity))
            if not acct_id:
                candidates.append(accounts_map.get(account))
                candidates.append(accounts_map.get("declared:" + account))
            saved = max((row for row in candidates if isinstance(row, dict)),
                        key=lambda row: row.get("observed_at") or 0, default=None)
            login_id, _, _ = _login_account_parts((login_account or _login_account)())
            saved_id = identity_hash((saved or {}).get("identity"))
            resolved_id = acct_id or saved_id
            if resolved_id and stamp["identity"] is None:
                stamp["identity"] = resolved_id
            if login_id is not None and resolved_id is not None:
                signed_in = (resolved_id == login_id)
            else:
                signed_in = None
            stamp["active"] = signed_in

            vr = (saved.get("validation_required")
                  if isinstance(saved, dict) and isinstance(saved.get("validation_required"), dict)
                  and saved["validation_required"].get("state") == "validation_required"
                  else None)
            manual = _calibration(directory, raw_identity or acct_id or account)
            if not manual and acct_id:
                manual = _calibration(directory, acct_id)
            if manual and not vr and (not saved or manual["observed_at"] > (saved.get("observed_at") or 0)):
                windows = [{"id": key, "label": key, "kind": kind, "seconds": seconds, "unit": "percent",
                            "used": (1 - manual["windows"][key]["remaining_fraction"]) * 100, "limit": 100,
                            "remaining": manual["windows"][key]["remaining_fraction"] * 100,
                            "percent_used": (1 - manual["windows"][key]["remaining_fraction"]) * 100,
                            "resets_at": manual["windows"][key]["resets_at"], "reset_semantics": "timestamp",
                            "scope": "account", "model": None} for key, kind, seconds, _ in WINDOWS]
                saved = {"windows": windows, "observed_at": manual["observed_at"]}
                measurement = "manual"
            else:
                measurement = "native"
            if not saved:
                reading = api._base_reading(spec, stamp, "Room is unknown; no observation for this account")
                reading["provider_data"].update(measurement="unknown", observation_state="missing",
                                                account_state="signed_out" if signed_in is False else "missing",
                                                signed_in=signed_in, projected=False, projected_windows=[],
                                                validation_required=False,
                                                account_identity="known" if resolved_id else "operator_label",
                                                next_read_at=state.get("next_read_at"),
                                                last_attempt_at=state.get("last_attempt_at"),
                                                last_read_status=state.get("last_read_status"),
                                                last_skipped_at=state.get("last_skipped_at"),
                                                last_skip_reason=state.get("last_skip_reason"),
                                                last_read_error=state.get("error"))
                return reading
            attribution = saved.get("attribution") or {"kind": "operator_label"}
            provider_data = {
                "measurement": measurement,
                "estimated": False,
                "account_identity": "operator_label" if measurement == "manual" else attribution.get("kind", "unknown"),
                "attribution": attribution,
                "signed_in": signed_in,
                "validation_required": bool(vr),
                "validation_since": vr.get("since") if vr else None,
                "validation_url": vr.get("validation_url") if vr else None,
                "next_read_at": state.get("next_read_at"),
                "last_attempt_at": state.get("last_attempt_at"),
                "last_read_status": state.get("last_read_status"),
                "last_skipped_at": state.get("last_skipped_at"),
                "last_skip_reason": state.get("last_skip_reason"),
                "last_read_error": state.get("error"),
                "saved_at_drain": saved.get("saved_at_drain"),
                "manual_reading": manual if measurement == "manual" else None,
            }
            if vr:
                err_msg = "Google asks to verify the account (VALIDATION_REQUIRED)"
                reading = api._base_reading(spec, stamp, err_msg, status="auth_needed")
                reading["source"] = "native agy usage · blocked (validation_required)"
                reading["observed_at"] = saved.get("observed_at")
                reading["windows"] = [api._window(row) for row in saved.get("windows") or []]
                reading["provider_data"].update(provider_data)
                reading["notes"] = ["Google refused this account with 403 VALIDATION_REQUIRED; Neon is closed while it is signed in."]
                return project_neon_reading(reading, current, signed_in=signed_in)
            parsed = {"windows": saved.get("windows") or [], "plan": saved.get("plan"),
                      "provider_data": provider_data,
                      "notes": ["Last observed quota only; Dan switches accounts through the native sign-in flow.",
                                "No non-active account selector is exposed by agy usage; no account rotation occurs."]}
            if attribution.get("kind") == "native_verified":
                stamp["binding"] = "Native verified login identity (before and after quota_read)"
            elif attribution.get("kind") == "operator_declared":
                stamp["binding"] = "Operator-declared attribution; native identity is not verified"
            elif not resolved_id:
                stamp["binding"] = "Native quota observation; account identity unknown"
            reading = api._success(spec, stamp, parsed, saved["observed_at"])
            reading["source"] = ("native agy usage · cached account observation" if measurement == "native"
                                 else "manual · hand-imported account observation")
            return project_neon_reading(reading, current, signed_in=signed_in)
        calls, evidence = read_history(path=path, cache_dir=cache_dir, force=force)
        current = time.time() if now is None else now
        parsed = parse_neon(calls, current, _calibration(directory))
        parsed["provider_data"].update(next_read_at=state.get("next_read_at"), last_read_error=state.get("error"),
                                       last_read_status=state.get("last_read_status"),
                                       last_skipped_at=state.get("last_skipped_at"),
                                       last_skip_reason=state.get("last_skip_reason"))
        parsed["provider_data"].update({key: value for key, value in evidence.items() if key != "files"})
        reading = api._success(spec, stamp, parsed, current)
        reading["estimated"] = True
        if evidence.get("cache_error"):
            reading["notes"].append(evidence["cache_error"])
        return reading
    except Exception as error:  # one failed local source never becomes fresh room or an old estimate
        reading = api._base_reading(spec, stamp, f"Neon reading unknown: {api._safe_error(error)}")
        reading["estimated"], reading["notes"] = account == "host", list(NOTES) if account == "host" else []
        reading["provider_data"].update(measurement="unknown", observation_state="missing")
        return reading


def _utc_stamp(ts) -> str:
    if not isinstance(ts, (int, float)):
        return "unknown"
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# @beacon[
#   id=oc-usage-neon@render_neon,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Render named Neon account rows for oc.sh usage: show native_verified active readings, signed-out projected full-after-reset without live readings, and typed validation_required with the second-verification step and validation_url.,
# ]
def render_neon(reading):
    data = reading.get("provider_data") or {}
    kind = data.get("measurement", "unknown")
    account = reading.get("account") or {}
    label = account.get("label") or "host"
    active = account.get("active")
    attribution_kind = (data.get("attribution") or {}).get("kind")
    if data.get("validation_required") is True:
        since = _utc_stamp(data.get("validation_since"))
        state_tail = " · active" if active is True else " · signed out" if data.get("signed_in") is False else ""
        lines = [f"Neon · {label} · BLOCKED · validation_required · Google asks to verify the account (since {since}){state_tail}"]
        url = data.get("validation_url")
        if url:
            lines.append(f"   verify: open {url} and complete Google's second verification, then retry")
        else:
            lines.append("   verify: complete Google's second verification (no validation_url in ErrorInfo), then retry")
        if active is True:
            lines.append("   allocator: Neon is closed for new seat starts while this account is signed in")
        lines.extend(api.source_lines(reading))
        return lines
    if data.get("signed_in") is False and kind != "pooled_estimate":
        projected = set(data.get("projected_windows") or ())
        status_label = "projected full after reset (not a reading)" if projected else "no live reading"
        lines = [f"Neon · {label} · signed out · {status_label}", *api.source_lines(reading)]
        if not reading.get("windows"):
            return lines + [str(reading.get("error") or "No saved reading for this signed-out account")]
        from oc_usage import when
        for window in reading["windows"]:
            if window["id"] in projected:
                room = "projected full after reset (not a reading)"
            else:
                room = "signed out · no live reading"
            lines.append(f"   {window['label']}: {room} · recorded reset {when(window.get('resets_at'))}")
        return lines
    header_tail = ("pooled estimate · account identity unknown" if kind == "pooled_estimate" else
                   f"{kind} · {data.get('observation_state', 'missing')}"
                   + (f" · {attribution_kind}" if attribution_kind == "native_verified" else "")
                   + (" · active" if active is True else "")
                   + (f" · last read skipped ({data.get('last_skip_reason')})"
                      if data.get("last_read_status") == "skipped" and data.get("last_skip_reason") else ""))
    lines = [f"Neon · {label} · {header_tail}", *api.source_lines(reading)]
    if not reading.get("windows"):
        return lines + [str(reading.get("error") or "Room is unknown")]
    from oc_usage import when
    for window in reading["windows"]:
        basis = ((reading.get("provider_data") or {}).get("reset_sources") or {}).get(window["id"])
        reset_label = "recorded reset" if kind != "pooled_estimate" or basis == "Google hand reading" else "inferred reset"
        used = window.get("percent_used")
        room = "room unknown" if used is None else f"{api.fmt_percent(100 - used)} left · {api.fmt_percent(used)} used"
        value = (f" · ${window['used']:.2f} / ${window['limit']:g} API value" if kind == "pooled_estimate" and used is not None else "")
        lines.append(f"   {window['label']}: {room}{value} · {reset_label} {when(window.get('resets_at'))}")
    return lines


# @beacon[
#   id=oc-usage-neon@neon_usage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reuse provider dispatch for cached account observations or the pooled token estimate; native quota invocations belong only to the global hourly owner and this read never switches accounts.,
# ]
def neon_usage(**kwargs):
    """Use the existing provider dispatch, including public identity references, without a quota bypass."""
    if "identity" in kwargs:
        kwargs["credential_id"] = kwargs.pop("identity")
    return api.read_provider("neon", **kwargs)


def wake_due(reading, now):
    """Explicit-only wake: passive 5-minute sampler and ordinary usage calls stay strictly hourly."""
    return None


def _persist_wake_reading(label: str, identity: str, *, now=None, cache_dir=api._CACHE_DEFAULT,
                          login_account=None, db=None) -> int:
    """Best-effort persist a freshly woken Neon reading into usage.sqlite (CLI path only, never inside host)."""
    if (db is None and not os.environ.get("OC_USAGE_DB")
            and (cache_dir is not api._CACHE_DEFAULT or NATIVE_STATE != api.STATE_DIR / "neon-native-quota.json")):
        return 0
    try:
        import oc_subscriptions as subs
        import usage_db_quota as quota
        target_db = quota.default_db() if db is None else db
        reading = _read_neon(account=label, identity=identity, now=now,
                             cache_dir=cache_dir, login_account=login_account)
        if not reading.get("ok"):
            return 0
        acct = subs.Account("neon", label, f"neon:{label}", True, None,
                            ({"kind": "local", "id": identity},), {}, "discovered")
        normalized = subs.conform(reading, acct)
        sampled_at = time.time() if now is None else now
        return quota.import_reading(target_db, normalized, source="oc.sh usage --wake neon",
                                    sampled_at=sampled_at)
    except Exception:  # noqa: BLE001 — SQLite busy or unavailable must never fail a wake
        return 0


# @beacon[
#   id=oc-usage-neon@wake_run,
#   slice_labels=opc-neon-usage,opc-session-lifecycle,
#   kind=ast,
#   comment=Explicit-only governed Neon wake behind oc.sh usage --wake neon[:label]: validate target against active antigravity.login_account() (refusing signed-out accounts, host, unattributed or unknown login without spawning agy), invoke refresh_native_quota(force=True) through host quota_read under the 4-minute anti-storm floor, map every outcome honestly, and best-effort persist fresh ok observations immediately into usage.sqlite.,
# ]
def wake_run(target, *, now=None, cache_dir=api._CACHE_DEFAULT, host=None,
             login_account=None, run=None, min_wake_interval: float = MIN_WAKE_INTERVAL,
             persist_db: bool = True, db=None) -> dict:
    """Run one explicit governed quota_read for the active signed-in Neon login."""
    read_login = login_account or _login_account
    active_id, active_label, active_ref = _login_account_parts(read_login())
    raw_label = target.get("label") if isinstance(target, dict) else None
    requested = raw_label.strip().removeprefix("neon:") if isinstance(raw_label, str) else ""
    if requested not in ("", "main", "active"):
        if requested == "host":
            hint = f"wake {active_ref} or omit the label" if active_id else "wake the active signed-in Neon account"
            return {"ok": False, "detail": f"neon:host is a pooled token estimate, not a native login; {hint}"}
        if requested == "unattributed":
            hint = f"wake {active_ref} or omit the label" if active_id else "wake the active signed-in Neon account"
            return {"ok": False, "detail": f"neon:unattributed is a legacy unattributed entry; {hint}"}
        if active_id is None:
            return {"ok": False, "detail": f"cannot wake neon:{requested}; active signed-in Neon login is unknown"}
        if requested != active_label:
            return {"ok": False, "detail": f"neon:{requested} is signed out; only the active signed-in account ({active_ref}) can be read"}
    elif active_id is None:
        return {"ok": False, "detail": "active signed-in Neon login is unknown; sign in before waking the meter"}

    state = refresh_native_quota(
        now=now, cache_dir=cache_dir, run=run, login_account=read_login, host=host,
        force=True, min_wake_interval=min_wake_interval,
    )
    if state.get("wake_throttled"):
        mins = max(1, int(round(min_wake_interval / 60)))
        acct_entry = (state.get("accounts") or {}).get(active_id)
        has_fresh_ok = (
            state.get("last_read_status") == "ok"
            and isinstance(acct_entry, dict)
            and bool(acct_entry.get("windows"))
            and not isinstance(acct_entry.get("validation_required"), dict)
        )
        if has_fresh_ok:
            return {"ok": True, "detail": f"reading is already fresh (<{mins}m old)"}
        clock = time.time() if now is None else now
        retry_at = state.get("wake_retry_at")
        wait_s = max(1, int(math.ceil(retry_at - clock))) if isinstance(retry_at, (int, float)) else int(min_wake_interval)
        reason = state.get("error") or state.get("last_read_status") or "recent attempt"
        return {"ok": False, "detail": f"wake throttled (<{mins}m anti-storm floor; retry in {wait_s}s): {reason}"}

    if state.get("error") == "The saved native quota state is unreadable":
        return {"ok": False, "detail": state["error"]}

    status = state.get("last_read_status")
    if status == "ok":
        acct_id = state.get("last_observed_account") or active_id
        acct_entry = (state.get("accounts") or {}).get(acct_id) or {}
        acct_label = acct_entry.get("label") or active_label
        if persist_db and acct_id and acct_label:
            _persist_wake_reading(acct_label, acct_id, now=now, cache_dir=cache_dir,
                                  login_account=read_login, db=db)
        return {"ok": True, "detail": f"fresh native quota reading recorded for neon:{acct_label}"}
    if status == "skipped":
        reason = state.get("last_skip_reason") or "skipped"
        if reason == "neon_gate_closed":
            return {"ok": False, "detail": "Neon start gate is closed; open the gate before waking the meter"}
        return {"ok": False, "detail": f"native quota read skipped ({reason})"}
    if status == "validation_required":
        return {"ok": False,
                "detail": f"Google requires account verification for {active_ref} (VALIDATION_REQUIRED); see oc.sh usage --provider neon"}
    return {"ok": False, "detail": state.get("error") or f"native quota read {status or 'failed'}"}


api.register_provider({
    "id": "neon",
    "read": _read_neon, "render": render_neon, "source": SOURCE,
    "wake": {
        "what": "one governed host quota_read for the active Neon login",
        "due": wake_due,
        "run": wake_run,
        "ttl": 60,
        "cooldown": 60,
        "scope": "provider",
    },
    "capabilities": {
        "quota_kind": "windows", "read_usage": True, "renew": "none", "switch_modes": [],
        "running_account_semantics": "unknown", "switch_spends_quota": None, "at_limit": "unknown",
        "concurrency_limit": None, "model_families": ["antigravity/"],
    },
})


if __name__ == "__main__":
    import sys
    # Shared save and rendering helpers import oc_usage, which imports this provider.
    sys.modules["oc_usage_neon"] = sys.modules[__name__]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--account", default="neon:host", help="enrolled Neon account; host is pooled diagnostic history")
    parser.add_argument("--import-reading", type=Path,
                        help="import a hand-recorded Gemini Models reading; never invokes the native quota command")
    args = parser.parse_args()
    import oc_subscriptions as subs
    if args.account != "neon:host":
        selected = subs.account(args.account)
        if selected.provider != "neon":
            parser.error("--account must name a Neon subscription")
        identity = selected.credentials[0].get("id")
        label = selected.label
    else:
        label, identity = "host", None
    if args.import_reading:
        import_manual_reading(json.loads(args.import_reading.read_text()), account=identity or label)
    else:
        refresh_native_quota()
    result = neon_usage(account=label, identity=identity)
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else "\n".join(render_neon(result)))
