"""Native Claude login folders and F1 single-store login selection/admission (Design §3.7 & §3.8).

Rebuilt for Destination 2 F1:
- Selection lives strictly in `engine.sqlite3` (`login_selection`, Store module `"login"`), never in a JSON
  selector file or selector lock.
- Identity is strictly `email_identity(email)` (`sha256(email.casefold())`) from `claude auth status --json`;
  billing scope is strictly `<account.uuid>/<organization.uuid>` from `GET /api/oauth/profile` read on the
  exact same stored token bytes sent to `GET /api/oauth/usage`.
- All four legacy reconstruction branches, annual credentials, `.credentials.json` mtime checks,
  `login_health` windows, `known_login_expiry`, `recovery_peer`, and the legacy JSON selector file are deleted.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request

from engine.login import schema as login_schema
from engine.state import StateRefused
import seat_roles

SHARED_STORES: frozenset[str] = frozenset({
    "projects",
    "sessions",
    "file-history",
    "todos",
    "session-env",
    "history.jsonl",
    "settings.json",
    "plugins",
    "skills",
    "agents",
    "commands",
    "rules",
    "CLAUDE.md",
})
PROJECT_KEYS = {
    "allowedTools",
    "hasTrustDialogAccepted",
    "mcpServers",
    "mcpContextUris",
    "enabledMcpjsonServers",
    "disabledMcpjsonServers",
    "hasClaudeMdExternalIncludesApproved",
    "hasClaudeMdExternalIncludesWarningShown",
}
PREFERENCE_KEYS = {
    "hasCompletedOnboarding",
    "lastOnboardingVersion",
    "installMethod",
    "autoUpdates",
    "autoUpdatesProtectedForNative",
    "theme",
    "verbose",
    "preferredNotifChannel",
    "mcpServers",
}
LOGIN_RUNBOOK = "https://workflowy.com/#/a1b2c3d4e5f6"  # [ap:MKM0TW]
STORED_OAUTH = "stored_oauth"
DEFAULT_CONFIG_DIR_TOKEN = "default"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
ANTHROPIC_OAUTH_BETA = "oauth-2025-04-20"


def registry_path() -> Path:
    return Path.home() / ".config/opencode-companion/claude-accounts.json"


def valid_label(value: Any) -> bool:
    """Account names are nonempty lowercase letters, digits and hyphens, never paths."""
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9-]+", value) is not None


def email_identity(email: str) -> str:
    """§3.7 email comparator: lowercase hex SHA-256 of UTF-8 bytes after `str.casefold()`."""
    if not isinstance(email, str) or not email.strip():
        raise ValueError("email must be a non-empty string")
    return hashlib.sha256(email.casefold().encode("utf-8")).hexdigest()


def parse_scope(profile: Mapping[str, Any]) -> str:
    """Extract exact `<account.uuid>/<organization.uuid>` from a provider profile payload (zero trimming/casefold)."""
    if not isinstance(profile, Mapping):
        raise ValueError("profile answer must be a JSON object")
    acct = profile.get("account")
    org = profile.get("organization")
    acct_uuid = acct.get("uuid") if isinstance(acct, Mapping) else None
    org_uuid = org.get("uuid") if isinstance(org, Mapping) else None
    if not isinstance(acct_uuid, str) or not acct_uuid or "/" in acct_uuid:
        raise ValueError("profile answer missing valid account.uuid")
    if not isinstance(org_uuid, str) or not org_uuid or "/" in org_uuid:
        raise ValueError("profile answer missing valid organization.uuid")
    return f"{acct_uuid}/{org_uuid}"


def _now_iso(now: float | None = None) -> str:
    ts = time.time() if now is None else float(now)
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 UTC timestamp strictly; return None if absent or unparsable."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None or dt.year <= 1:
        return None
    return dt.astimezone(timezone.utc)


def _format_iso_utc(dt: datetime | None) -> str | None:
    return dt.isoformat().replace("+00:00", "Z") if dt is not None else None


def _sync_parent(path: Path) -> None:
    fd = os.open(Path(path).parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_json_atomic(path: Path, data: Any) -> None:
    """Atomic JSON replacement with file and directory fsync."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync_parent(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_registry(path: str | Path | None = None, *, allow_missing: bool = False) -> dict[str, Any]:
    """Read the enrollment registry fail-closed (never silently returning `{}` on unreadable/malformed JSON)."""
    target = registry_path() if path is None else Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        if allow_missing:
            return {"emails": {}, "directories": [], "scopes": {}, "folders": {}}
        raise FileNotFoundError(f"Claude enrollment registry missing: {target}") from None
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Claude enrollment registry {target} must be a JSON object")
    emails = data.get("emails")
    if not isinstance(emails, dict):
        raise ValueError(f"Claude enrollment registry {target} missing 'emails' object")
    directories = data.get("directories", [])
    if not isinstance(directories, list) or not all(isinstance(d, str) and d for d in directories):
        raise ValueError(f"Claude enrollment registry {target} has invalid 'directories' list")
    scopes = data.get("scopes", {})
    if not isinstance(scopes, dict):
        raise ValueError(f"Claude enrollment registry {target} has invalid 'scopes' object")
    folders = data.get("folders", {})
    if not isinstance(folders, dict):
        raise ValueError(f"Claude enrollment registry {target} has invalid 'folders' object")
    return {
        "emails": dict(emails),
        "directories": list(directories),
        "scopes": dict(scopes),
        "folders": dict(folders),
    }


def enrolled_entries(registry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return enrolled accounts in enrollment order from a validated registry."""
    emails = registry.get("emails") or {}
    scopes = registry.get("scopes") or {}
    folders = registry.get("folders") or {}
    out: list[dict[str, Any]] = []
    for label, email in emails.items():
        if not valid_label(label) or not isinstance(email, str) or not email.strip():
            raise ValueError(f"invalid enrolled entry {label!r}: {email!r}")
        raw_folder = folders.get(label)
        config_dir = DEFAULT_CONFIG_DIR_TOKEN if raw_folder in (None, "", DEFAULT_CONFIG_DIR_TOKEN) else str(raw_folder)
        out.append(
            {
                "label": label,
                "email": email,
                "identity": email_identity(email),
                "config_dir": config_dir,
                "scope": scopes.get(label),
            }
        )
    return out


def is_default_config_dir(config_dir: Any) -> bool:
    return config_dir is None or config_dir == DEFAULT_CONFIG_DIR_TOKEN


def credentials_path(account: Mapping[str, Any]) -> Path:
    """Return `.credentials.json` for an explicit admitted account mapping (never falling back to any selector)."""
    if not isinstance(account, Mapping):
        raise ValueError("credentials_path requires an explicit account mapping")
    cfg = account.get("config_dir")
    base = Path.home() / ".claude" if is_default_config_dir(cfg) else Path(str(cfg))
    return base / ".credentials.json"


def account_environment(env: Mapping[str, str], account: Mapping[str, Any]) -> dict[str, str]:
    """Apply the deliberate login folder AFTER launch sanitization (`default`/None leaves CLAUDE_CONFIG_DIR unset)."""
    out = dict(env)
    out.pop("CLAUDE_CONFIG_DIR", None)
    cfg = account.get("config_dir")
    if not is_default_config_dir(cfg):
        out["CLAUDE_CONFIG_DIR"] = str(cfg)
    return out


def max_plan(name: Any) -> bool:
    """Whether auth status / initialize subscriptionType names an enrolled Max/Ultra plan."""
    from allocator_providers import is_claude_max_plan

    return is_claude_max_plan(name)


def is_api_key_auth(auth: Any) -> bool:
    """Whether auth status facts carry an API key (API billing)."""
    from allocator_providers import is_claude_api_key_auth

    return is_claude_api_key_auth(auth)


# @beacon[
#   id=opc@native_claude_auth_status,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read native claude auth status --json in one explicit folder (default unsets CLAUDE_CONFIG_DIR) with zero timeout cap, returning whitelisted fields including verbatim ISO-8601 loginExpiresAt or None.,
# ]
def auth_status(config_dir: str | None = None, *, runner: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Read `claude auth status --json` for one folder; returns whitelisted fields including verbatim loginExpiresAt."""
    from .launch import CLI, sanitize_environment

    env = account_environment(sanitize_environment(dict(os.environ))[0], {"config_dir": config_dir})
    run = subprocess.run if runner is None else runner
    result = run([CLI, "auth", "status", "--json"], env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise ValueError(f"native auth status exited {result.returncode}; run claude auth status in the terminal")
    try:
        raw = json.loads(result.stdout)
        if not isinstance(raw, dict):
            raise TypeError("not a dict")
        answer = {
            key: raw.get(key)
            for key in ("loggedIn", "authMethod", "apiProvider", "email", "accountId", "subscriptionType")
        }
    except (ValueError, TypeError, AttributeError):
        raise ValueError("native auth status returned invalid JSON; run claude auth status in the terminal") from None
    answer["loginExpiresAt"] = _format_iso_utc(parse_iso_utc(raw.get("loginExpiresAt")))
    return answer


def validate_engine_auth(status: Mapping[str, Any], *, expected_identity: str | None = None) -> tuple[bool, str | None, str | None]:
    """Verify §3.7 item 2(a) engine auth report fields. Returns (ok, identity, failure_reason)."""
    if not isinstance(status, Mapping):
        return False, None, "engine auth report is not an object"
    if status.get("loggedIn") is not True:
        return False, None, "logged_out"
    if status.get("authMethod") != "claude.ai":
        return False, None, f"unsupported_auth_method:{status.get('authMethod')!r}"
    if status.get("apiProvider") != "firstParty":
        return False, None, f"unsupported_api_provider:{status.get('apiProvider')!r}"
    if not max_plan(status.get("subscriptionType")):
        return False, None, f"not_max:{status.get('subscriptionType')!r}"
    email = status.get("email")
    if not isinstance(email, str) or not email.strip():
        return False, None, "the login folder reports no account"
    ident = email_identity(email)
    if expected_identity is not None and ident != expected_identity:
        return False, ident, "wrong_account"
    return True, ident, None


# @beacon[
#   id=opc@read_stored_access,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Sole reader and classifier of Claude Code's stored OAuth record; one read; access current/lapsed/grant_expired/not_known from expiresAt and the passed-in loginExpiresAt; never renews, copies or logs.,
# ]
def read_stored_access(config_dir: str | None, *, login_expires_at: str | None) -> dict[str, Any]:
    """Read and classify one owner record at this act; never send a token the owner recorded as expired."""
    path = credentials_path({"config_dir": config_dir})
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        oauth = raw.get("claudeAiOauth") if isinstance(raw, dict) else None
        token = oauth.get("accessToken") if isinstance(oauth, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise ValueError(f"{path}: missing claudeAiOauth.accessToken")
    except (OSError, ValueError) as exc:
        return {"token": None, "expires_at": None, "access": "not_known", "error": f"credential_unreadable: {exc}"}

    now = time.time()
    expiry = oauth.get("expiresAt")
    expires_at = None
    access = "not_known"
    if isinstance(expiry, (int, float)) and not isinstance(expiry, bool):
        try:
            expiry_seconds = expiry / 1000
            expires_at = _format_iso_utc(datetime.fromtimestamp(expiry_seconds, timezone.utc))
        except (OSError, OverflowError, ValueError):
            pass
        else:
            grant = parse_iso_utc(login_expires_at)
            access = "current" if expiry_seconds > now else (
                "grant_expired" if grant is not None and grant.timestamp() <= now else "lapsed"
            )
    error = None
    if access == "lapsed":
        error = f"access_lapsed: stored access token expired at {expires_at}; Claude Code refreshes it on its next use"
    elif access == "grant_expired":
        error = f"login_grant_expired: loginExpiresAt {login_expires_at} passed and the stored access token lapsed at {expires_at}"
    return {"token": token, "expires_at": expires_at, "access": access, "error": error}


def _read_with_owner_reread(config_dir, *, login_expires_at, attempt, unsent):
    """Own R1: classify before sending, re-read once on refusal outside the attempt's lock, never loop."""
    def sendable(reading):
        return reading["token"] is not None and reading["access"] in ("current", "not_known")

    def stamp(answer, reading):
        return {**answer, "access": reading["access"], "access_expires_at": reading["expires_at"]}

    first = read_stored_access(config_dir, login_expires_at=login_expires_at)
    if not sendable(first):
        return stamp(unsent(first), first)
    answer = attempt(first["token"])
    if not answer.get("auth_refused"):
        return stamp(answer, first)
    second = read_stored_access(config_dir, login_expires_at=login_expires_at)
    if not sendable(second):
        return stamp(unsent(second), second)
    if second["token"] == first["token"]:
        return stamp(answer, first)
    return stamp(attempt(second["token"]), second)


def _http_get_json(url: str, headers: Mapping[str, str]) -> tuple[int, Any]:
    """Perform one uncached HTTPS GET returning (status, parsed_json_or_None)."""
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(req) as resp:
            body = resp.read()
            status = int(resp.status)
    except urllib.error.HTTPError as err:
        body = err.read()
        status = int(err.code)
    if not body:
        return status, None
    try:
        return status, json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return status, None


# The genuine network reader: only reads through it are memoized (a test that swaps it reads live).
_REAL_HTTP_GET_JSON = _http_get_json


def _oauth_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "anthropic-beta": ANTHROPIC_OAUTH_BETA,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "claude-code/2.1",
    }


# @beacon[
#   id=opc@read_provider_profile,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Unmemoized profile reader for selection, login_flow and strict enroll: the sole _read_with_owner_reread owner classifies before sending, re-reads once on 401/403 and retries only rotated sendable bytes; at most 2 requests, no memo or lock. _profile_request is the token-only request and parser shared with the bound pair.,
# ]
def read_provider_profile(
    config_dir: str | None,
    *,
    login_expires_at: str | None,
    fetch: Callable[[str, Mapping[str, str]], tuple[int, Any]] | None = None,
) -> dict[str, Any]:
    """Read the live profile through R1-R2, with no memo or lock and at most two requests."""
    getter = _http_get_json if fetch is None else fetch
    return _read_with_owner_reread(
        config_dir, login_expires_at=login_expires_at,
        attempt=lambda token: _profile_request(token, getter),
        unsent=lambda reading: {
            "ok": False, "auth_refused": False, "status_code": None, "error": reading["error"],
        },
    )


def _profile_request(token: str, getter: Callable[..., Any]) -> dict[str, Any]:
    """Request and parse one profile with exactly the supplied token, without opening the record."""
    try:
        status_code, payload = getter(CLAUDE_PROFILE_URL, _oauth_headers(token))
    except Exception as exc:
        return {"ok": False, "auth_refused": False, "status_code": None, "error": f"profile_fetch_error: {type(exc).__name__}"}
    if status_code in (401, 403):
        return {"ok": False, "auth_refused": True, "status_code": status_code, "error": f"profile HTTP {status_code}"}
    if status_code != 200 or not isinstance(payload, dict):
        return {"ok": False, "auth_refused": False, "status_code": status_code, "error": f"profile HTTP {status_code}"}
    try:
        scope = parse_scope(payload)
    except ValueError as exc:
        return {"ok": False, "auth_refused": False, "status_code": status_code, "error": str(exc), "profile": payload}
    acct = payload.get("account") if isinstance(payload.get("account"), Mapping) else {}
    email = acct.get("email") if isinstance(acct.get("email"), str) and acct.get("email").strip() else None
    return {
        "ok": True,
        "auth_refused": False,
        "status_code": status_code,
        "scope": scope,
        "email": email,
        "identity": email_identity(email) if email else None,
        "profile": payload,
    }


BOUND_READ_MEMO_SECONDS = 60.0


def _bound_read_memo_path(token: str) -> Path:
    """One memo file per exact stored token (and endpoint pair), under the user's own state folder."""
    key = hashlib.sha256(f"{CLAUDE_PROFILE_URL}\n{CLAUDE_USAGE_URL}\n{token}".encode("utf-8")).hexdigest()[:40]
    return Path.home() / ".local/state/opencode-companion/claude-usage-memo" / f"{key}.json"


@contextlib.contextmanager
def _bound_read_memo_lock(path: Path):
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _bound_read_memo_get(path: Path, now: float) -> dict[str, Any] | None:
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        read_at = float(stored["read_at"])
        result = stored["result"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(result, dict) or not (0 <= now - read_at < BOUND_READ_MEMO_SECONDS):
        return None
    return {**result, "memo_age_seconds": round(now - read_at, 1)}


def _bound_read_memo_put(path: Path, result: Mapping[str, Any], read_at: float) -> None:
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"read_at": read_at, "result": dict(result)}, fh)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        with contextlib.suppress(OSError):
            tmp.unlink()


# @beacon[
#   id=opc@read_bound_usage_and_profile,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=The one shared Claude quota reader (R4): _read_with_owner_reread classifies before the 60 s memo and owns the single refusal re-read outside locks; each attempt holds only its exact token's memo lock and _bound_pair sends that token to both endpoints. At most 2 pairs = 4 requests, one lock at a time; old memo hits are stamped with this read's access on return. Lapsed, grant-expired or unreadable records send nothing and never touch the memo; injected fetches and swapped network readers remain unmemoized.,
# ]
def read_bound_usage_and_profile(
    config_dir: str | None,
    *,
    login_expires_at: str | None,
    fetch: Callable[[str, Mapping[str, str]], tuple[int, Any]] | None = None,
) -> dict[str, Any]:
    """Read one coherent pair per token through R1-R4; never classify or re-read while holding a memo lock."""
    getter = _http_get_json if fetch is None else fetch

    def attempt(token):
        if fetch is not None or _http_get_json is not _REAL_HTTP_GET_JSON:
            return _bound_pair(token, getter)
        memo = _bound_read_memo_path(token)
        with _bound_read_memo_lock(memo):
            now = time.time()
            remembered = _bound_read_memo_get(memo, now)
            if remembered is not None:
                return remembered
            result = _bound_pair(token, getter)
            _bound_read_memo_put(memo, result, now)
            return {**result, "memo_age_seconds": 0.0}

    def unsent(reading):
        return {
            "ok": False,
            "auth_refused": False,
            "profile_ok": False,
            "usage_ok": False,
            "scope": None,
            "profile_email": None,
            "profile_identity": None,
            "usage": None,
            "profile_error": reading["error"],
            "usage_error": reading["error"],
        }

    return _read_with_owner_reread(
        config_dir, login_expires_at=login_expires_at, attempt=attempt, unsent=unsent,
    )


def _bound_pair(token: str, getter: Callable[..., Any]) -> dict[str, Any]:
    """One profile then usage pair on the supplied bytes; no record read and no cross-token answer."""
    headers = _oauth_headers(token)
    # 1. Profile read on exact same token bytes
    prof = _profile_request(token, getter)
    # 2. Usage read on exact same token bytes
    usage_status: int | None = None
    usage_payload: Any = None
    usage_error: str | None = None
    usage_auth_refused = False
    try:
        usage_status, usage_payload = getter(CLAUDE_USAGE_URL, headers)
        if usage_status in (401, 403):
            usage_auth_refused = True
            usage_error = f"usage HTTP {usage_status}"
        elif usage_status != 200 or not isinstance(usage_payload, dict):
            usage_error = f"usage HTTP {usage_status}"
    except Exception as exc:
        usage_error = f"usage_fetch_error: {type(exc).__name__}"

    auth_refused = bool(prof.get("auth_refused") or usage_auth_refused)
    return {
        "ok": bool(prof.get("ok") and usage_error is None),
        "auth_refused": auth_refused,
        "profile_ok": bool(prof.get("ok")),
        "usage_ok": usage_error is None,
        "profile_status": prof.get("status_code"),
        "usage_status": usage_status,
        "scope": prof.get("scope"),
        "profile_email": prof.get("email"),
        "profile_identity": prof.get("identity"),
        "profile": prof.get("profile"),
        "usage": usage_payload if usage_error is None else None,
        "profile_error": None if prof.get("ok") else prof.get("error"),
        "usage_error": usage_error,
    }


def _extract_utilization(value: Any) -> float | None:
    """Convert provider percentage points to a fraction once, without clamping."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval) or fval < 0.0:
        return None
    return fval / 100.0


# @beacon[
#   id=opc@parse_claude_usage_metrics,
#   slice_labels=opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=Parse both provider shapes as percentage points divided once at this boundary; weekly and maximum window metrics are fractions, preserving all genuine other-window contributions and existing invalid-input handling.,
# ]
def parse_usage_metrics(usage: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Normalize percentage points from both shapes before weekly assignment and window maximum."""
    if not isinstance(usage, Mapping):
        return None

    seven_day_util: float | None = None
    window_utils: list[float] = []

    # Shape A: every utilization field is in provider percentage points.
    sd = usage.get("seven_day")
    if isinstance(sd, Mapping) and "utilization" in sd:
        u = _extract_utilization(sd.get("utilization"))
        if u is None:
            return None
        seven_day_util = u
        window_utils.append(u)
    for key, block in usage.items():
        if key in ("extra_usage", "spend", "cedar_ember", "limits", "weekly_scoped_shares", "seven_day"):
            continue
        if isinstance(block, Mapping) and "utilization" in block and block.get("utilization") is not None:
            u = _extract_utilization(block.get("utilization"))
            if u is None:
                return None
            window_utils.append(u)

    # Shape B: percent is also percentage points; every window_utils entry is a fraction.
    limits = usage.get("limits")
    if isinstance(limits, list):
        for lim in limits:
            if not isinstance(lim, Mapping):
                continue
            pct = lim.get("percent")
            if pct is None:
                continue
            if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(float(pct)) or float(pct) < 0:
                return None
            u = float(pct) / 100.0
            window_utils.append(u)
            if lim.get("kind") == "weekly_all":
                seven_day_util = u

    if seven_day_util is None:
        return None

    raw_extra = usage.get("extra_usage")
    extra_block = raw_extra if isinstance(raw_extra, Mapping) else {}
    is_enabled = extra_block.get("is_enabled") is True
    disabled_reason = extra_block.get("disabled_reason")
    user_disabled = extra_block.get("user_disabled") is True
    spend_limit_reached = extra_block.get("spend_limit_reached") is True
    monthly_limit = extra_block.get("monthly_limit")
    used_credits = extra_block.get("used_credits")
    if monthly_limit is not None and (isinstance(monthly_limit, bool) or not isinstance(monthly_limit, (int, float))):
        monthly_limit = None
    if used_credits is not None and (isinstance(used_credits, bool) or not isinstance(used_credits, (int, float))):
        used_credits = None

    extra_room = (
        is_enabled
        and not disabled_reason
        and not user_disabled
        and not spend_limit_reached
        and (monthly_limit is None or (used_credits is not None and float(used_credits) < float(monthly_limit)))
    )

    return {
        "seven_day_utilization": seven_day_util,
        "max_window_utilization": max(window_utils) if window_utils else seven_day_util,
        "extra_usage_room": extra_room,
        "extra_usage": {
            "is_enabled": is_enabled,
            "disabled_reason": disabled_reason,
            "user_disabled": user_disabled,
            "spend_limit_reached": spend_limit_reached,
            "monthly_limit": monthly_limit,
            "used_credits": used_credits,
        },
    }


# Manager conversations' own weekly line, apart from the general Claude limit: None means no usage
# percent ever refuses a Manager start or resume (Dan: "there's never a gate that prevents me from
# running a manager that is Claude, not even 99%"). Manager forks and note_writer keep the 99% line.
MANAGER_SEVEN_DAY_LIMIT: float | None = None


# @beacon[
#   id=opc@subscription_eligibility,
#   slice_labels=opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=One pure Claude subscription policy for admission, fork affinity and login watch: Manager conversations use their own MANAGER_SEVEN_DAY_LIMIT (None = no usage-percent refusal); Manager forks and the attested note_writer act use the strict 99% weekly line; none of these use extra usage; ordinary work retains its supplied line and extra-usage allowance; unknown metrics remain unknown.,
# ]
def subscription_eligibility(
    metrics: Mapping[str, Any] | None,
    *,
    seven_day_limit: float,
    role: str | None = None,
    app_act: str | None = None,
) -> dict[str, Any]:
    """Decide room from normalized provider facts and explicit role/act, never from a caller's prompt or mode."""
    manager = role in seat_roles.manager_conversation_roles()
    subscription_only = manager or role == "manager_fork" or app_act == "note_writer"
    limit = MANAGER_SEVEN_DAY_LIMIT if manager else 0.99 if subscription_only else seven_day_limit
    if metrics is None:
        return {
            "weekly_limit": limit, "subscription_only": subscription_only,
            "subscription_room": None, "extra_usage_room": None, "exhausted": None,
        }
    if limit is None:
        sub_room = True
    else:
        sub_room = metrics["seven_day_utilization"] < limit and metrics["max_window_utilization"] < 1.0
    extra_room = bool(metrics["extra_usage_room"]) and not subscription_only
    return {
        "weekly_limit": limit, "subscription_only": subscription_only,
        "subscription_room": sub_room, "extra_usage_room": extra_room,
        "exhausted": not sub_room and not extra_room,
    }


# @beacon[
#   id=opc@evaluate_claude_admission,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Pure D5 admission over bound preflight facts: after identity and observed scope checks, bound.access lapsed admits every role, act and held row with ok_with_warning for Claude Code's next-use refresh; grant_expired refuses login_grant_expired. Otherwise preserves annual, account/scope, subscription-only, follow-up and extra-usage rules via subscription_eligibility, with normalized maximum window usage on refusal.,
# ]
def evaluate_admission_result(
    preflight: Mapping[str, Any],
    *,
    seven_day_limit: float,
    follow_up: bool = False,
    held_row: bool = False,
    role: str | None = None,
    app_act: str | None = None,
) -> dict[str, Any]:
    """Apply D5 from bound facts only, admitting lapsed access for the owned next-use refresh without a clock."""
    if not isinstance(preflight, Mapping):
        return {
            "admitted": False,
            "code": "login_not_admitted",
            "reason": "missing F1 preflight facts",
            "warning": None,
            "subscription_room": None,
            "extra_usage_room": None,
        }

    if preflight.get("annual") is True:
        return {
            "admitted": False,
            "code": "annual_login_refused",
            "reason": "an annual credential admits no Claude start",
            "warning": None,
            "subscription_room": False,
            "extra_usage_room": False,
        }

    # Check admitted login identity & scope presence
    label = preflight.get("label") or preflight.get("login_label") or "unknown"
    admitted_identity = preflight.get("login") if preflight.get("login") is not None else preflight.get("identity")
    admitted_dir = preflight.get("login_dir") if preflight.get("login_dir") is not None else preflight.get("config_dir")
    admitted_scope = preflight.get("login_scope") if preflight.get("login_scope") is not None else preflight.get("scope")
    if not admitted_identity or not admitted_dir or not admitted_scope:
        return {
            "admitted": False,
            "code": "login_not_admitted",
            "reason": f"Claude start for {label!r} lacks admitted login identity, config_dir, or scope",
            "warning": None,
            "subscription_room": None,
            "extra_usage_room": None,
        }

    # Failure Kind 1: run's account is unknown or another (refuses EVERY act, follow-up included!).
    if preflight.get("engine_auth_error"):
        return {
            "admitted": False,
            "code": "account_unknown_or_mismatch",
            "reason": f"login {label}: {preflight['engine_auth_error']}",
            "warning": None,
            "subscription_room": None,
            "extra_usage_room": None,
        }
    engine_auth = preflight.get("engine_auth")
    if isinstance(engine_auth, Mapping):
        ok, _, fail_reason = validate_engine_auth(engine_auth, expected_identity=str(admitted_identity))
        if not ok:
            return {
                "admitted": False,
                "code": "account_unknown_or_mismatch",
                "reason": f"login {label}: engine auth check failed ({fail_reason})",
                "warning": None,
                "subscription_room": None,
                "extra_usage_room": None,
            }

    observed_scope = preflight.get("observed_scope")
    if observed_scope is None and isinstance(preflight.get("bound"), Mapping):
        observed_scope = preflight["bound"].get("scope")
    if observed_scope is not None and observed_scope != admitted_scope:
        return {
            "admitted": False,
            "code": "scope_mismatch",
            "reason": (
                f"the quota answer's sign-in holds another account or organization: "
                f"observed {observed_scope!r} != admitted {admitted_scope!r}"
            ),
            "warning": None,
            "subscription_room": False,
            "extra_usage_room": False,
            "details": {"observed_scope": observed_scope, "admitted_scope": admitted_scope},
        }

    bound = preflight.get("bound") if isinstance(preflight.get("bound"), Mapping) else None
    if bound is not None and bound.get("access") == "lapsed":
        return {
            "admitted": True,
            "code": "ok_with_warning",
            "reason": "lapsed access admitted for Claude Code's next-use refresh",
            "warning": (
                f"login {label}: stored access token lapsed at {bound.get('access_expires_at')}; "
                "quota not known until Claude Code refreshes it on this start"
            ),
            "subscription_room": None,
            "extra_usage_room": None,
        }
    if bound is not None and bound.get("access") == "grant_expired":
        return {
            "admitted": False,
            "code": "login_grant_expired",
            "reason": f"login {label}: login grant expired and the stored access token lapsed",
            "warning": None,
            "subscription_room": False,
            "extra_usage_room": False,
        }
    # Failure Kind 2: quota not known (profile failed/missing scope OR usage failed/incomplete).
    profile_ok = bool(preflight.get("profile_ok", bound.get("profile_ok") if bound else observed_scope == admitted_scope))
    usage_payload = preflight.get("usage") if "usage" in preflight else (bound.get("usage") if bound else None)
    auth_refused = bool(preflight.get("auth_refused", bound.get("auth_refused") if bound else False))
    if auth_refused:
        return {
            "admitted": False,
            "code": "provider_auth_refused",
            "reason": f"login {label}: provider refused sign-in (HTTP 401/403)",
            "warning": None,
            "subscription_room": False,
            "extra_usage_room": False,
        }

    metrics = parse_usage_metrics(usage_payload) if (profile_ok and observed_scope == admitted_scope) else None
    policy = subscription_eligibility(metrics, seven_day_limit=seven_day_limit, role=role, app_act=app_act)
    seven_day_limit = policy["weekly_limit"]
    subscription_only = held_row or policy["subscription_only"]
    if not profile_ok or observed_scope != admitted_scope or metrics is None:
        if follow_up and not subscription_only:
            return {
                "admitted": True,
                "code": "ok_with_warning",
                "reason": "follow-up admitted with quota not known",
                "warning": f"login {label}: quota is not known (unbound or unreadable provider answer); follow-up admitted",
                "subscription_room": None,
                "extra_usage_room": None,
            }
        return {
            "admitted": False,
            "code": "quota_not_known",
            "reason": f"login {label}: quota is not known (profile or usage read failed or incomplete)",
            "warning": None,
            "subscription_room": None,
            "extra_usage_room": None,
        }

    # Failure Kind 3: bound complete usage evaluated under D5.
    sd_util = metrics["seven_day_utilization"]
    max_util = metrics["max_window_utilization"]
    sub_room = policy["subscription_room"]
    extra_room = policy["extra_usage_room"]

    # Authorized roles/acts and held cast rows take precedence over the ordinary follow-up rule.
    if subscription_only:
        if sub_room:
            return {
                "admitted": True,
                "code": "ok",
                "reason": "subscription room available for subscription-only work",
                "warning": None,
                "subscription_room": True,
                "extra_usage_room": extra_room,
                "seven_day_utilization": sd_util,
            }
        return {
            "admitted": False,
            "code": "quota_exhausted",
            "reason": (
                f"login {label}: subscription-only work requires subscription room "
                f"(seven_day={sd_util:.1%}, limit={seven_day_limit:.0%}, max_window={max_util:.1%})"
            ),
            "warning": None,
            "subscription_room": False,
            "extra_usage_room": extra_room,
            "details": {"label": label, "seven_day_utilization": sd_util, "limit": seven_day_limit},
        }

    # Ordinary follow-up: warns on weekly quota; refuses ONLY on established exhaustion (neither sub nor extra).
    if follow_up:
        if sub_room:
            return {
                "admitted": True,
                "code": "ok",
                "reason": "subscription room available",
                "warning": None,
                "subscription_room": True,
                "extra_usage_room": extra_room,
                "seven_day_utilization": sd_util,
            }
        if extra_room:
            return {
                "admitted": True,
                "code": "ok_with_warning",
                "reason": "follow-up admitted on extra usage",
                "warning": f"login {label}: seven_day={sd_util:.1%} >= {seven_day_limit:.0%}; follow-up admitted on extra usage",
                "subscription_room": False,
                "extra_usage_room": True,
                "seven_day_utilization": sd_util,
            }
        return {
            "admitted": False,
            "code": "quota_exhausted",
            "reason": (
                f"login {label}: established exhaustion on follow-up "
                f"(seven_day={sd_util:.1%}, extra_usage unavailable)"
            ),
            "warning": None,
            "subscription_room": False,
            "extra_usage_room": False,
            "details": {"label": label, "seven_day_utilization": sd_util, "limit": seven_day_limit},
        }

    # New seat: subscription room OR extra usage room.
    if sub_room or extra_room:
        return {
            "admitted": True,
            "code": "ok",
            "reason": "subscription room available" if sub_room else "extra usage room available",
            "warning": None,
            "subscription_room": sub_room,
            "extra_usage_room": extra_room,
            "seven_day_utilization": sd_util,
        }
    return {
        "admitted": False,
        "code": "quota_exhausted",
        "reason": (
            f"login {label}: no subscription room (seven_day={sd_util:.1%}, limit={seven_day_limit:.0%}, max_window={max_util:.1%}) "
            "and extra usage unavailable"
        ),
        "warning": None,
        "subscription_room": False,
        "extra_usage_room": False,
        "details": {"label": label, "seven_day_utilization": sd_util, "limit": seven_day_limit},
    }


def _read_login_preflight_candidate(
    *,
    label: str,
    config_dir: Any,
    identity: str,
    scope: str,
    role: str,
    read_auth: Callable[[str | None], dict[str, Any]],
    read_bound: Callable[[str | None], dict[str, Any]],
    config_path: str | os.PathLike[str] | None,
    app_act: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool, str | None]:
    """Read engine auth + single-token bound profile/usage once for one candidate login folder."""
    dir_arg = None if is_default_config_dir(config_dir) else str(config_dir)
    login_dir = DEFAULT_CONFIG_DIR_TOKEN if is_default_config_dir(config_dir) else str(config_dir)

    engine_auth: dict[str, Any] | None = None
    engine_auth_error: str | None = None
    auth_ok = False
    auth_fail_reason: str | None = None
    try:
        raw_auth = read_auth(dir_arg)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        engine_auth_error = str(exc) or type(exc).__name__
        auth_fail_reason = engine_auth_error
    else:
        auth_ok, _, auth_fail_reason = validate_engine_auth(raw_auth, expected_identity=identity)
        if isinstance(raw_auth, Mapping):
            engine_auth = dict(raw_auth)
        else:
            engine_auth_error = auth_fail_reason or "engine auth report is not an object"

    bound: dict[str, Any] | None = None
    if auth_ok:
        try:
            raw_bound = read_bound(dir_arg, login_expires_at=engine_auth.get("loginExpiresAt"))
            bound = dict(raw_bound) if isinstance(raw_bound, Mapping) else None
        except (OSError, ValueError) as exc:
            err_msg = str(exc) or type(exc).__name__
            bound = {
                "ok": False,
                "auth_refused": False,
                "profile_ok": False,
                "usage_ok": False,
                "scope": None,
                "usage": None,
                "profile_error": err_msg,
                "usage_error": err_msg,
            }

    observed_scope = bound.get("scope") if isinstance(bound, Mapping) else None
    profile_ok = bool(bound.get("profile_ok")) if isinstance(bound, Mapping) else False
    usage_payload = bound.get("usage") if isinstance(bound, Mapping) else None
    auth_refused = bool(bound.get("auth_refused")) if isinstance(bound, Mapping) else False

    preflight: dict[str, Any] = {
        "label": label,
        "login": identity,
        "login_dir": login_dir,
        "login_scope": scope,
        "engine_auth": engine_auth,
        "engine_auth_error": engine_auth_error,
        "bound": bound,
        "observed_scope": observed_scope,
        "profile_ok": profile_ok,
        "usage": usage_payload,
        "auth_refused": auth_refused,
        "app_act": app_act,
    }
    if config_path is not None:
        preflight["config_path"] = str(config_path)

    if role in seat_roles.manager_conversation_roles():
        if engine_auth_error is not None:
            preflight["account_mismatch"] = f"login {label}: {engine_auth_error}"
        elif not auth_ok:
            preflight["account_mismatch"] = f"login {label}: engine auth check failed ({auth_fail_reason})"
        if observed_scope is not None and observed_scope != scope:
            preflight["scope_mismatch"] = (
                f"the quota answer's sign-in holds another account or organization: "
                f"observed {observed_scope!r} != admitted {scope!r}"
            )

    account: dict[str, Any] = {
        "label": label,
        "config_dir": login_dir,
        "identity": identity,
        "scope": scope,
    }
    return preflight, account, auth_ok, auth_fail_reason


# @beacon[
#   id=opc@prepare_claude_preflight,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Host-side bound-login preflight outside SQLite: passes each candidate's just-read loginExpiresAt into the coherent bound reader and carries bound.access verbatim. Fork affinity requires known subscription room, naming parent login access lapsed or parent login access grant_expired before the existing profile/quota reasons; preserves selected-login fallback and same-parent reuse with the recorded role and app_act.,
# ]
def prepare_claude_preflight(
    engine_store: Any,
    *,
    mode: str,
    role: str,
    canonical_model: str,
    base_session: Mapping[str, Any] | None = None,
    expect_login: str | None = None,
    is_fork_session: bool = False,
    auth_reader: Callable[[str | None], dict[str, Any]] | None = None,
    bound_usage_reader: Callable[[str | None], dict[str, Any]] | None = None,
    config_path: str | os.PathLike[str] | None = None,
    app_act: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """Carry bound access facts outside SQLite and retain the explicit lapse or grant-expiry affinity reason."""
    if mode not in ("launch", "fork", "resume"):
        raise ValueError(f"unsupported Claude preflight mode: {mode!r}")

    from engine.room import Room
    if mode == "resume" and isinstance(base_session, Mapping):
        app_act = base_session["app_act"]

    read_auth = auth_status if auth_reader is None else auth_reader
    read_bound = read_bound_usage_and_profile if bound_usage_reader is None else bound_usage_reader

    sel_ans = Room(engine_store).login_selection()
    raw_sel = sel_ans.get("data") if sel_ans.get("ok") else None
    selected: Mapping[str, Any] | None = raw_sel if isinstance(raw_sel, Mapping) else None

    use_affinity = (mode == "fork") or (mode == "resume" and is_fork_session and expect_login is None)
    if not use_affinity:
        if selected is None:
            raise StateRefused("no_claude_login_selected", "no Claude login is selected")
        sel_label = str(selected["label"])
        sel_dir = (
            DEFAULT_CONFIG_DIR_TOKEN
            if is_default_config_dir(selected.get("config_dir"))
            else str(selected["config_dir"])
        )
        sel_identity = str(selected["identity"])
        sel_scope = str(selected["scope"])
        preflight, account, _, _ = _read_login_preflight_candidate(
            label=sel_label,
            config_dir=sel_dir,
            identity=sel_identity,
            scope=sel_scope,
            role=role,
            read_auth=read_auth,
            read_bound=read_bound,
            config_path=config_path,
            app_act=app_act,
        )
        return preflight, account, None

    # Fork / fork-resume affinity (§3.7 item 2(a)): keep parent login ONLY on subscription room.
    parent_pre: dict[str, Any] | None = None
    parent_account: dict[str, Any] | None = None
    parent_login: str | None = None
    parent_login_dir: str | None = None
    parent_login_scope: str | None = None
    not_kept_why: str | None = None

    raw_p_login = base_session.get("login") if isinstance(base_session, Mapping) else None
    raw_p_dir = base_session.get("login_dir") if isinstance(base_session, Mapping) else None
    raw_p_scope = base_session.get("login_scope") if isinstance(base_session, Mapping) else None
    raw_p_model = base_session.get("model") if isinstance(base_session, Mapping) else None

    if (
        not isinstance(raw_p_login, str)
        or not raw_p_login.strip()
        or not isinstance(raw_p_dir, str)
        or not raw_p_dir.strip()
        or not isinstance(raw_p_scope, str)
        or not raw_p_scope.strip()
    ):
        not_kept_why = "parent has no recorded login or scope"
    elif not isinstance(raw_p_model, str) or not raw_p_model.strip():
        not_kept_why = "parent has no confirmed model"
    else:
        import oc_backend
        from . import controls

        req_bare = oc_backend.native_model_arg("claude", canonical_model) if canonical_model else ""
        try:
            parent_bare = oc_backend.native_model_arg("claude", raw_p_model)
        except oc_backend.SeatError as exc:
            not_kept_why = f"parent model not known: {exc}"
        else:
            if controls.compare_model(req_bare, parent_bare) != "match":
                not_kept_why = "different model"

    if not_kept_why is None:
        assert isinstance(raw_p_login, str) and isinstance(raw_p_dir, str) and isinstance(raw_p_scope, str)
        parent_login = raw_p_login.strip()
        parent_login_dir = (
            DEFAULT_CONFIG_DIR_TOKEN if is_default_config_dir(raw_p_dir) else str(raw_p_dir)
        )
        parent_login_scope = raw_p_scope.strip()
        sel_matches_parent = (
            selected is not None
            and str(selected["identity"]) == parent_login
            and (
                DEFAULT_CONFIG_DIR_TOKEN
                if is_default_config_dir(selected.get("config_dir"))
                else str(selected["config_dir"])
            )
            == parent_login_dir
            and str(selected["scope"]) == parent_login_scope
        )
        parent_label = str(selected["label"]) if (sel_matches_parent and selected is not None) else "parent"
        parent_pre, parent_account, p_auth_ok, p_auth_fail = _read_login_preflight_candidate(
            label=parent_label,
            config_dir=parent_login_dir,
            identity=parent_login,
            scope=parent_login_scope,
            role=role,
            read_auth=read_auth,
            read_bound=read_bound,
            config_path=config_path,
            app_act=app_act,
        )
        if parent_pre.get("engine_auth_error") is not None or not p_auth_ok:
            fail_detail = parent_pre.get("engine_auth_error") or p_auth_fail or "unknown"
            not_kept_why = f"parent login folder auth failed ({fail_detail})"
        elif (parent_pre.get("bound") or {}).get("access") in ("lapsed", "grant_expired"):
            not_kept_why = f"parent login access {parent_pre['bound']['access']}"
        elif (
            parent_pre.get("auth_refused")
            or not parent_pre.get("profile_ok")
            or parent_pre.get("observed_scope") != parent_login_scope
        ):
            not_kept_why = "parent profile scope mismatch or read failed"
        else:
            metrics = parse_usage_metrics(parent_pre.get("usage"))
            if metrics is None:
                not_kept_why = "parent quota read failed"
            else:
                from engine.login import fillers as login_fillers

                seven_day_limit = login_fillers.read_config_fraction(
                    "claude_quota_seven_day",
                    config_path=config_path,
                )
                policy = subscription_eligibility(
                    metrics, seven_day_limit=seven_day_limit, role=role, app_act=app_act,
                )
                if policy["subscription_room"]:
                    return parent_pre, parent_account, None
                not_kept_why = "parent login has no subscription room"

    if selected is None:
        raise StateRefused(
            "no_claude_login_selected",
            f"no Claude login is selected (and parent login not kept: {not_kept_why})",
        )
    parent_login_not_kept = f"parent login not kept: {not_kept_why}"
    sel_label = str(selected["label"])
    sel_dir = (
        DEFAULT_CONFIG_DIR_TOKEN
        if is_default_config_dir(selected.get("config_dir"))
        else str(selected["config_dir"])
    )
    sel_identity = str(selected["identity"])
    sel_scope = str(selected["scope"])

    if (
        parent_pre is not None
        and parent_account is not None
        and sel_identity == parent_login
        and sel_dir == parent_login_dir
        and sel_scope == parent_login_scope
    ):
        reused_pre = dict(parent_pre)
        reused_pre["label"] = sel_label
        reused_account = dict(parent_account)
        reused_account["label"] = sel_label
        return reused_pre, reused_account, parent_login_not_kept

    sel_pre, sel_account, _, _ = _read_login_preflight_candidate(
        label=sel_label,
        config_dir=sel_dir,
        identity=sel_identity,
        scope=sel_scope,
        role=role,
        read_auth=read_auth,
        read_bound=read_bound,
        config_path=config_path,
        app_act=app_act,
    )
    return sel_pre, sel_account, parent_login_not_kept


def _selection_access(prof, *, accept_lapsed, enrolled_scope):
    """Own selection's reading of access, strict unless the act opts into an enrollment-verified scope."""
    from .errors import ACCESS_LAPSED, LOGIN_GRANT_EXPIRED, coded

    access = prof.get("access", "not_known")
    if access == "lapsed":
        if accept_lapsed and enrolled_scope:
            return enrolled_scope, access
        raise coded(ValueError("access_lapsed: selection requires an explicit opt-in and enrolled scope"), ACCESS_LAPSED)
    if access == "grant_expired":
        raise coded(ValueError("login_grant_expired: login grant expired and the stored access token lapsed"), LOGIN_GRANT_EXPIRED)
    if not prof.get("ok"):
        raise ValueError(f"provider profile read failed ({prof.get('error')})")
    return prof["scope"], access


# @beacon[
#   id=opc@resolve_claude_account,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Resolve one enrolled Claude login from fresh engine auth and the unmemoized profile reader with that folder's loginExpiresAt. Shared _selection_access is strict by default; accept_lapsed explicitly permits only the enrolled scope, never a guessed live profile; grant_expired always refuses by code. Current reads retain profile identity/scope verification; success carries access.,
# ]
def resolve_account(
    label: str,
    *,
    accept_lapsed: bool = False,
    registry_file: str | Path | None = None,
    auth_reader: Callable[[str | None], dict[str, Any]] | None = None,
    profile_reader: Callable[[str | None], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve a verified login; only a selection act may opt into lapsed access using the enrolled scope."""
    if not valid_label(label):
        raise ValueError("account label must contain only lowercase letters, digits or hyphens")
    registry = read_registry(registry_file)
    emails = registry["emails"]
    if label not in emails:
        raise ValueError(f"{label} is not enrolled; run oc.sh claude_accounts enroll {label} --email EMAIL")
    expected_email = emails[label]
    expected_identity = email_identity(expected_email)
    enrolled_scope = registry["scopes"].get(label)
    read_auth = auth_status if auth_reader is None else auth_reader
    read_profile = read_provider_profile if profile_reader is None else profile_reader

    candidates: list[str | None] = []
    recorded_folder = registry["folders"].get(label)
    if recorded_folder is not None:
        candidates.append(None if is_default_config_dir(recorded_folder) else str(recorded_folder))
    for d in [None, *registry["directories"]]:
        if d not in candidates:
            candidates.append(d)

    unreadable = False
    for directory in candidates:
        try:
            st = read_auth(directory)
        except (OSError, ValueError, subprocess.SubprocessError):
            unreadable = True
            continue
        ok, ident, _ = validate_engine_auth(st, expected_identity=expected_identity)
        if not ok or ident is None:
            continue
        prof = read_profile(directory, login_expires_at=st.get("loginExpiresAt"))
        try:
            scope, access = _selection_access(prof, accept_lapsed=accept_lapsed, enrolled_scope=enrolled_scope)
        except ValueError as exc:
            from .errors import coded, error_code
            error = ValueError(f"Claude account {label}: {exc}")
            code = error_code(exc)
            raise (coded(error, code) if code else error) from None
        if access != "lapsed" and prof.get("identity") != ident:
            raise ValueError(
                f"Claude account {label}: provider profile email does not match engine report"
            )
        if enrolled_scope is not None and scope != enrolled_scope:
            raise ValueError(
                f"Claude account {label}: folder scope {scope!r} does not match enrolled scope {enrolled_scope!r}"
            )
        return {
            "label": label,
            "config_dir": DEFAULT_CONFIG_DIR_TOKEN if directory is None else str(directory),
            "identity": ident,
            "scope": scope,
            "access": access,
        }

    if unreadable:
        raise ValueError(f"Claude account {label} sign-in is unknown; check claude_accounts status")
    from .errors import NATIVE_LOGIN_MISSING, coded

    raise coded(
        ValueError(f"no enrolled native Max login currently holds {label}; check claude_accounts status"),
        NATIVE_LOGIN_MISSING,
    )


# @beacon[
#   id=opc@commit_claude_selection,
#   slice_labels=opc-basic,opc-claude-seats,opc-claude-restart,
#   kind=ast,
#   comment=Sole F1 login_selection writer inside Store.write('login'): re-verifies fixed registry target and engine identity, passes that folder's loginExpiresAt to the unmemoized profile reader, then shares _selection_access with resolve_account. Strict by default; accept_lapsed uses only the enrolled scope and grant_expired always refuses. The existing CAS returns unchanged/committed with access on the receipt, never stored, or raises selection_moved.,
# ]
def commit_selection(
    target: Mapping[str, Any],
    expected_version: int,
    *,
    store: Any,
    accept_lapsed: bool = False,
    registry_file: str | Path | None = None,
    auth_reader: Callable[[str | None], dict[str, Any]] | None = None,
    profile_reader: Callable[[str | None], dict[str, Any]] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Re-verify and CAS the fixed target, returning access without storing it; lapse needs the act's opt-in."""
    if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
        raise ValueError(f"expected_version must be a non-negative integer, got {expected_version!r}")
    for field in ("label", "config_dir", "identity", "scope"):
        val = target.get(field)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"selection target missing {field!r}")
    label = target["label"]
    config_dir = target["config_dir"]
    identity_val = target["identity"]
    scope_val = target["scope"]

    # Fixed-target preflight (§3.8): verify folder still holds this EXACT target before opening SQLite write tx.
    registry = read_registry(registry_file)
    if label not in registry["emails"]:
        raise StateRefused("not_enrolled", f"label {label!r} is not in the enrollment registry")
    enrolled_scope = registry["scopes"].get(label)
    if enrolled_scope is not None and scope_val != enrolled_scope:
        raise StateRefused(
            "scope_mismatch",
            f"target scope {scope_val!r} does not match enrolled scope {enrolled_scope!r}",
        )
    read_auth = auth_status if auth_reader is None else auth_reader
    read_profile = read_provider_profile if profile_reader is None else profile_reader
    folder_arg = None if is_default_config_dir(config_dir) else config_dir
    try:
        st = read_auth(folder_arg)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise StateRefused("auth_status_unreadable", f"cannot verify target folder {config_dir!r}: {exc}") from None
    ok, observed_ident, fail_reason = validate_engine_auth(st)
    if not ok or observed_ident is None:
        raise StateRefused("folder_target_mismatch", f"the folder no longer holds the target (auth: {fail_reason})")
    if observed_ident != identity_val:
        raise StateRefused(
            "folder_target_mismatch",
            f"the folder no longer holds the target: field 'identity' differs ({observed_ident} != {identity_val})",
        )
    prof = read_profile(folder_arg, login_expires_at=st.get("loginExpiresAt"))
    try:
        observed_scope, access = _selection_access(prof, accept_lapsed=accept_lapsed, enrolled_scope=enrolled_scope)
    except ValueError as exc:
        from .errors import error_code
        raise StateRefused(
            error_code(exc) or "profile_unreadable",
            str(exc) if error_code(exc) else f"cannot verify target folder profile ({prof.get('error')})",
        ) from None
    if access != "lapsed" and prof.get("identity") != observed_ident:
        raise StateRefused(
            "folder_target_mismatch",
            "the folder no longer holds the target: profile account.email differs from engine report",
        )
    if observed_scope != scope_val:
        raise StateRefused(
            "folder_target_mismatch",
            f"the folder no longer holds the target: field 'scope' differs ({observed_scope!r} != {scope_val!r})",
        )

    login_schema.ensure(store)
    selected_at = _now_iso(now)

    with store.write("login") as tx:
        row = tx.execute(
            "SELECT engine, label, config_dir, identity, scope, version, selected_at "
            "FROM login_selection WHERE engine = 'claude'"
        ).fetchone()
        if row is not None and (
            row["label"] == label
            and row["config_dir"] == config_dir
            and row["identity"] == identity_val
            and row["scope"] == scope_val
        ):
            return {
                "outcome": "unchanged",
                "changed": False,
                "version": int(row["version"]),
                "selection": dict(row),
                "access": access,
            }
        current_version = 0 if row is None else int(row["version"])
        if current_version != expected_version:
            raise StateRefused(
                "selection_moved",
                f"the selection moved: currently {row['label']!r} at version {current_version} "
                f"(expected version {expected_version})",
                details={"label": row["label"], "version": current_version, "expected_version": expected_version},
            )
        new_version = current_version + 1
        tx.execute(
            """INSERT INTO login_selection (
                   engine, label, config_dir, identity, scope, version, selected_at
               ) VALUES ('claude', ?, ?, ?, ?, ?, ?)
               ON CONFLICT(engine) DO UPDATE SET
                   label = excluded.label,
                   config_dir = excluded.config_dir,
                   identity = excluded.identity,
                   scope = excluded.scope,
                   version = excluded.version,
                   selected_at = excluded.selected_at""",
            (label, config_dir, identity_val, scope_val, new_version, selected_at),
        )
        saved = dict(
            tx.execute(
                "SELECT engine, label, config_dir, identity, scope, version, selected_at "
                "FROM login_selection WHERE engine = 'claude'"
            ).fetchone()
        )
    return {
        "outcome": "committed",
        "changed": True,
        "version": new_version,
        "selection": saved,
        "access": access,
    }


def record_signin(
    label: str,
    *,
    store: Any,
    now: float | None = None,
) -> dict[str, Any]:
    """Record an interactive sign-in timestamp in `login_signins` inside `Store.write('login')` (§3.8)."""
    if not valid_label(label):
        raise ValueError("account label must contain only lowercase letters, digits or hyphens")
    login_schema.ensure(store)
    signed_in_at = _now_iso(now)
    with store.write("login") as tx:
        tx.execute(
            """INSERT INTO login_signins (label, signed_in_at)
               VALUES (?, ?)
               ON CONFLICT(label) DO UPDATE SET
                   signed_in_at = excluded.signed_in_at""",
            (label, signed_in_at),
        )
    return {"label": label, "signed_in_at": signed_in_at}


def _link_target_in_default(target: Path, source: Path) -> Path | None:
    """Return the one-hop canonical path inside `source` when `target` is a symlink into it; else None."""
    if not target.is_symlink():
        return None
    raw = Path(os.readlink(target))
    joined = raw if raw.is_absolute() else (target.parent / raw)
    norm = Path(os.path.normpath(str(joined)))
    source_real = source.resolve()
    try:
        hop = norm.parent.resolve() / norm.name if norm.name else norm.resolve()
    except RuntimeError:
        return None
    if hop.is_relative_to(source_real):
        return hop
    return None


def is_link_into_default(target: Path, source: Path) -> bool:
    """True iff `target` is a symlink whose immediate recorded target lies inside `source`."""
    return _link_target_in_default(target, source) is not None


def is_canonical_link(target: Path, entry: Path, source: Path) -> bool:
    """True iff `target` is a symlink to `source / entry.name` (or resolves to the same existing entry)."""
    if not target.is_symlink():
        return False
    hop = _link_target_in_default(target, source)
    if hop is not None and hop == source.resolve() / entry.name:
        return True
    try:
        return entry.exists() and target.resolve() == entry.resolve()
    except RuntimeError:
        return False


def _read_optional_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected JSON object")
    return data


# @beacon[
#   id=opc@claude_account_shared_directory,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Link only existing entries named in SHARED_STORES to canonical ~/.claude (refusing any non-canonical conflict before mutating) and unlink stale non-allowlisted symlinks pointing into ~/.claude; mirror_preferences=False leaves live .claude.json writers untouched.,
# ]
def prepare_shared_directory(
    directory: str | Path,
    *,
    home: str | Path | None = None,
    check_only: bool = False,
    mirror_preferences: bool = True,
) -> dict[str, Any]:
    """Link only allowlisted stores and unlink stale links into ~/.claude; mirror_preferences=False skips .claude.json."""
    home_p = Path.home() if home is None else Path(home)
    source, target_dir = home_p / ".claude", Path(directory)
    if target_dir.resolve() == source.resolve():
        raise ValueError("the default directory must remain unset, never prepared as an extra login")
    shared: list[str] = []
    private: list[str] = []
    entries = sorted(source.iterdir(), key=lambda p: p.name) if source.exists() else []
    for entry in entries:
        name = entry.name
        if name not in SHARED_STORES:
            private.append(name)
            continue
        target = target_dir / name
        if is_canonical_link(target, entry, source):
            shared.append(name)
            continue
        if target.exists() or target.is_symlink():
            raise ValueError(f"{target}: existing store is not the canonical link; preserve/migrate it first")
        shared.append(name)
    stale_links: list[str] = []
    if target_dir.exists():
        for existing in sorted(target_dir.iterdir(), key=lambda p: p.name):
            if existing.name not in SHARED_STORES and is_link_into_default(existing, source):
                stale_links.append(existing.name)
    destination: dict[str, Any] = {}
    if mirror_preferences:
        original = _read_optional_json(home_p / ".claude.json")
        destination = _read_optional_json(target_dir / ".claude.json")
        for key in PREFERENCE_KEYS:
            if key in original:
                destination[key] = original[key]
        projects = destination.setdefault("projects", {})
        for cwd, values in original.get("projects", {}).items():
            own = projects.setdefault(cwd, {})
            for key in PROJECT_KEYS:
                if key in values:
                    own[key] = values[key]
                else:
                    own.pop(key, None)
    result = {
        "shared": sorted(shared),
        "private": sorted(private),
        "unlinked": sorted(stale_links),
        "project_preferences": "mirrored from default" if mirror_preferences else "unchanged (live account state)",
    }
    if check_only:
        return result
    target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in stale_links:
        (target_dir / name).unlink()
    for name in shared:
        target = target_dir / name
        if not target.is_symlink():
            target.symlink_to(source / name, target_is_directory=(source / name).is_dir())
    if mirror_preferences:
        _write_json_atomic(target_dir / ".claude.json", destination)
    return result


@contextlib.contextmanager
def transition_lock(*, root: str | Path | None = None, shared: bool = False):
    """Host lifecycle exclusion (`account-transition.lock`): shared during host use_account, exclusive during restart."""
    import fcntl

    lock_root = Path(root) if root is not None else Path.home() / ".local/state/opencode-companion/claude-headless"
    lock_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(lock_root / "account-transition.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            from .errors import TRANSITION_IN_PROGRESS, coded

            raise coded(
                RuntimeError("Claude account/host transition in progress; retry after it settles"),
                TRANSITION_IN_PROGRESS,
            ) from None
        yield
    finally:
        os.close(fd)


@contextlib.asynccontextmanager
async def launch_gate(root: str | Path):
    with transition_lock(root=root, shared=True):
        yield


# @beacon[
#   id=opc@claude_account_enroll,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Enroll a Claude Max account label into the enrollment registry, verifying engine auth status and a live provider profile (account.email match) read with that same folder's just-read loginExpiresAt (default_auth at the default-folder site, the new folder's own auth answer after sign-in), recording its admitted account.uuid/organization.uuid scope and folder; strict: a lapsed or grant-expired stored access sends nothing and refuses with the registry unchanged.,
# ]
def enroll(
    label: str,
    email: str,
    *,
    registry_file: str | Path | None = None,
    auth_reader: Callable[[str | None], dict[str, Any]] | None = None,
    profile_reader: Callable[[str | None], dict[str, Any]] | None = None,
    login_runner: Callable[..., int] | None = None,
    home: str | Path | None = None,
) -> dict[str, Any]:
    """Strictly verify and record a live scope using each folder's own grant answer; lapse leaves the registry unchanged."""
    if not valid_label(label):
        raise ValueError("account label must contain only lowercase letters, digits or hyphens")
    email_norm = email.casefold()
    expected_identity = email_identity(email_norm)
    reg_target = registry_path() if registry_file is None else Path(registry_file)
    registry = read_registry(reg_target, allow_missing=True)
    read_auth = auth_status if auth_reader is None else auth_reader
    read_profile = read_provider_profile if profile_reader is None else profile_reader
    home_p = Path.home() if home is None else Path(home)

    default_auth = read_auth(None)
    default_ok, default_ident, _ = validate_engine_auth(default_auth)
    if not default_ok or default_ident is None:
        raise ValueError("identify/sign into the existing default Max account first")

    if default_ident == expected_identity:
        prof = read_profile(None, login_expires_at=default_auth.get("loginExpiresAt"))
        if not prof.get("ok"):
            raise ValueError(f"cannot enroll {label}: provider profile read failed ({prof.get('error')})")
        if prof.get("identity") != expected_identity:
            raise ValueError(f"cannot enroll {label}: profile email does not match engine report")
        scope = prof["scope"]
        registry["emails"][label] = email_norm
        registry["scopes"][label] = scope
        registry["folders"][label] = DEFAULT_CONFIG_DIR_TOKEN
        _write_json_atomic(reg_target, registry)
        return {
            "label": label,
            "config_dir": DEFAULT_CONFIG_DIR_TOKEN,
            "identity": expected_identity,
            "scope": scope,
            "auth": default_auth,
        }

    directory = home_p / (".claude-" + label)
    links = prepare_shared_directory(directory, home=home_p)
    from .launch import CLI, sanitize_environment

    env = account_environment(sanitize_environment(dict(os.environ))[0], {"config_dir": str(directory)})
    run_login = subprocess.call if login_runner is None else login_runner
    code = run_login([CLI, "auth", "login", "--claudeai", "--email", email_norm], env=env)
    if code:
        raise ValueError(f"native login exited {code}; registry unchanged")
    actual = read_auth(str(directory))
    ok, actual_ident, fail_reason = validate_engine_auth(actual, expected_identity=expected_identity)
    if not ok or actual_ident is None:
        raise ValueError(f"the approved login is not the requested Max email ({fail_reason}); registry unchanged")
    prof = read_profile(str(directory), login_expires_at=actual.get("loginExpiresAt"))
    if not prof.get("ok"):
        raise ValueError(f"cannot enroll {label}: provider profile read failed ({prof.get('error')}); registry unchanged")
    if prof.get("identity") != expected_identity:
        raise ValueError(f"cannot enroll {label}: provider profile email does not match engine report; registry unchanged")
    scope = prof["scope"]
    links = prepare_shared_directory(directory, home=home_p)
    registry["emails"][label] = email_norm
    registry["scopes"][label] = scope
    registry["folders"][label] = str(directory)
    registry["directories"] = list(dict.fromkeys([*registry.get("directories", []), str(directory)]))
    _write_json_atomic(reg_target, registry)
    return {
        "label": label,
        "config_dir": str(directory),
        "identity": expected_identity,
        "scope": scope,
        "auth": actual,
        **links,
    }
