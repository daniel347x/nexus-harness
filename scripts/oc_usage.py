#!/usr/bin/env python3
"""oc_usage.py — how much of each subscription is left: Claude Max (incl. Fable's own weekly limit) and the ChatGPT plan.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh usage
    bash …/oc.sh usage --json

Spends no model quota on either side:
  • Claude Max: GET https://api.anthropic.com/api/oauth/usage (what Claude Code's /usage screen reads) with Claude
    Code's own OAuth token from the SELECTED account's login folder (~/.claude for the default account, or the
    account's own CLAUDE_CONFIG_DIR) → five-hour, weekly (all models) and every model-scoped weekly limit (Fable
    today). Every reading names the account it belongs to (label, epoch and a stable login identity, never the token).
    If that call is impossible, it falls back to the host's newest native rate-limit frame for that SAME account
    (oc_backend.quota_line: five-hour and seven-day only, no Fable). Banked limit resets come from a second GET,
    ?cedar_ember=1&skip_spend=1, sent with Claude Code's CLI User-Agent (any other agent is refused as "surface").
    An old account's cached frame never describes the account Dan just switched to; with no frame for it yet the
    quota is unknown, not the other account's.
  • ChatGPT plan: GET https://chatgpt.com/backend-api/wham/usage with ~/.codex/auth.json. Its access token renews
    automatically within five minutes of expiry (or once on HTTP 401), using Codex's OAuth refresh flow. The complete
    Codex-format file is replaced atomically, with a private auth.json.usage.bak backup. OpenCode's credentials are
    NEVER changed. --refresh-codex exercises renewal now. Never run a Codex login/refresh concurrently with this command.
    An uncertain refresh outcome leaves a private .usage-pending.json journal and blocks automatic reuse of the possibly
    consumed refresh token; review it/reconnect rather than retrying rotation blindly.
    The token-sharing OpenCode route supplies neither quota headers nor a token accepted by wham/usage.
Every ChatGPT reading names its source and age. On failure the last successful reading is explicitly STALE, never
treated as current (even across a reset). Cache: $XDG_STATE_HOME/opencode-companion/chatgpt-usage.json. Codex and
OpenCode can be signed into different accounts: this reading is for the Codex account, not a verified OpenCode match.
Tokens are never printed. Missing/revoked refresh credentials need `codex login`, not routine access-token expiry.
Exit 0 when at least one provider answered, 1 when neither did. Study: [ap:K39RWO].
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_backend  # the Claude account selector (label/config dir/epoch/identity) and the host frame fallback

CLAUDE_CREDENTIALS = Path.home() / ".claude" / ".credentials.json"   # the fallback default login; the selector chooses
CODEX_AUTH = Path.home() / ".codex" / "auth.json"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_RESETS_URL = CLAUDE_USAGE_URL + "?cedar_ember=1&skip_spend=1"  # banked limit resets ("cedar_ember"), [ap:9YSIGI]
CLAUDE_VERSIONS = Path.home() / ".local/share/claude/versions"
CLAUDE_CLI_VERSION_FALLBACK = "2.1.300"
CHATGPT_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CHATGPT_RESET_CREDITS_URL = "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits"
CODEX_TOKEN_URL = "https://auth.openai.com/oauth/token"
CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
CHATGPT_CACHE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "opencode-companion/chatgpt-usage.json"
TIMEOUT = 20

Fetch = Callable[[str, dict], Any]  # (url, headers) -> parsed JSON; raises on failure


class UsageHTTPError(RuntimeError):
    def __init__(self, status: int, code: str = ""):
        self.status, self.code = status, code
        super().__init__(f"HTTP {status}" + (f" ({code})" if code else ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never forward credentials to a redirect target


def _request_json(url: str, headers: dict, body: dict | None = None) -> Any:
    req = urllib.request.Request(url, headers=headers, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as r:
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
        raise UsageHTTPError(e.code, code) from None
    except Exception as e:  # do not echo server bodies, request headers or tokens
        raise RuntimeError(f"request failed ({type(e).__name__})") from None


def http_json(url: str, headers: dict) -> Any:
    return _request_json(url, headers)


def refresh_codex_token(refresh_token: str) -> dict:
    """Codex CLI login/auth/manager.rs: JSON refresh grant; no retry of a possibly rotated refresh token."""
    return _request_json(CODEX_TOKEN_URL, {"Content-Type": "application/json", "Accept": "application/json"},
                         {"client_id": CODEX_CLIENT_ID, "grant_type": "refresh_token", "refresh_token": refresh_token})


def _atomic_private(path: Path, data: bytes) -> None:
    """Durable 0600 same-directory replacement (also used for the credential backup)."""
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# @beacon[
#   id=oc-usage@codex_login,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Renews Codex near expiry or on 401 under an interprocess lock; durable pre-POST journal prevents retrying ambiguous rotation; private atomic backup/replacement and recovery guard concurrent changes; never touches OpenCode credentials.,
# ]
def codex_login(auth_path: Path, now: float, force: bool = False, refresh=refresh_codex_token) -> tuple[dict, list[str], bool]:
    """Return document, safe notes and whether a renewal POST was attempted. CLI writers do not share our lock."""
    try:
        raw = auth_path.read_bytes()
        auth = json.loads(raw)
        tokens = auth["tokens"]
        if auth.get("auth_mode", "chatgpt") != "chatgpt" or not isinstance(tokens.get("access_token"), str):
            raise ValueError()
    except Exception:
        raise RuntimeError("no usable Codex ChatGPT login; `codex login` creates it") from None
    exp = jwt_exp(tokens["access_token"])
    try:
        old_refresh = datetime.fromisoformat(auth["last_refresh"].replace("Z", "+00:00")).timestamp() < now - 8 * 86400
    except (KeyError, ValueError, TypeError):
        old_refresh = False
    if not force and not (exp is not None and exp <= now + 300) and not (exp is None and old_refresh):
        return auth, [], False
    if not tokens.get("refresh_token"):
        message = "Codex login cannot renew: missing refresh token; run `codex login`"
        if exp is not None and exp > now:
            return auth, [message + "; trying the still-valid access token"], False
        raise RuntimeError(message + (f" (access token expired at {when(exp)})" if exp is not None else ""))
    attempted = False
    pending = Path(str(auth_path) + ".usage-pending.json")
    try:
        import fcntl  # the launcher runs in WSL; never attempt an unlocked credential rewrite
        if auth_path.is_symlink():
            raise RuntimeError("refusing to replace a symlinked Codex auth file")
        fd = os.open(str(auth_path) + ".usage.lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a") as lock:
            deadline = time.monotonic() + TIMEOUT + 5
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("another usage reader is renewing Codex; try again shortly")
                    time.sleep(0.05)
            current = auth_path.read_bytes()
            if current != raw:  # another reader/CLI already changed it; re-evaluate rather than rotate twice
                fcntl.flock(lock, fcntl.LOCK_UN)
                return codex_login(auth_path, now, force=False, refresh=refresh)
            recovery = Path(str(auth_path) + ".usage-recovery.json")
            if recovery.exists():
                raise RuntimeError(f"an interrupted renewal needs review: {recovery}; not rotating again")
            fingerprint = hashlib.sha256(tokens["refresh_token"].encode()).hexdigest()
            if pending.exists():
                journal = json.loads(pending.read_text())
                saved_key = journal.get("refresh_sha256") if isinstance(journal, dict) else None
                if not isinstance(saved_key, str) or len(saved_key) != 64 or any(c not in "0123456789abcdef" for c in saved_key):
                    raise RuntimeError(f"invalid renewal journal needs manual review: {pending}")
                if saved_key == fingerprint:
                    raise RuntimeError(f"previous Codex renewal outcome is uncertain; NOT retrying its refresh token; "
                                       f"review {pending} or run `codex login`")
                pending.unlink()  # an actually different refresh token, not merely a reformatted auth file
            _atomic_private(Path(str(auth_path) + ".usage.bak"), raw)
            _atomic_private(pending, json.dumps({"refresh_sha256": fingerprint, "started_at": now}).encode())
            attempted = True
            try:
                response = refresh(tokens["refresh_token"])
            except UsageHTTPError as e:
                # An explicit rejection did not issue tokens. A timeout/5xx or unreadable success may have rotated them.
                if e.status in (400, 401, 403, 404, 405, 415, 422, 429):
                    pending.unlink()
                raise
            if not isinstance(response, dict) or not isinstance(response.get("access_token"), str) or not response["access_token"]:
                raise RuntimeError("Codex renewal returned no access token")
            updated = copy.deepcopy(auth)
            for key in ("id_token", "access_token", "refresh_token"):
                if response.get(key) is not None:
                    if not isinstance(response[key], str) or not response[key]:
                        raise RuntimeError("Codex renewal returned an invalid token field")
                    updated["tokens"][key] = response[key]
            updated["last_refresh"] = datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z")
            encoded = (json.dumps(updated, indent=2) + "\n").encode()
            # Keep issued tokens recoverable if a CLI login raced us or storage replacement fails after rotation.
            _atomic_private(recovery, encoded)
            if auth_path.read_bytes() != raw:
                raise RuntimeError(f"Codex auth changed during renewal; NOT overwritten; issued credentials retained in {recovery}")
            _atomic_private(auth_path, encoded)
            pending.unlink()
            try:
                recovery.unlink()
            except OSError:
                return updated, [f"Codex access token renewed; could not remove private recovery file {recovery}"], True
            return updated, ["Codex access token renewed automatically"], True
    except Exception as e:
        # Our errors are fixed text; never stringify arbitrary refresh/IO exceptions (they may carry secrets).
        detail = str(e) if type(e) in (RuntimeError, UsageHTTPError) and refresh is refresh_codex_token else type(e).__name__
        message = f"Codex renewal failed: {detail}; revoked/expired refresh credentials require `codex login`"
        recovery = Path(str(auth_path) + ".usage-recovery.json")
        if recovery.exists():
            message += f"; private issued-token recovery file needs review: {recovery}"
        elif pending.exists():
            message += f"; renewal outcome uncertain, automatic refresh retry blocked by {pending}"
        if exp is not None and exp > now:
            return auth, [message + "; trying the still-valid access token"], attempted
        raise RuntimeError(message) from None


def when(value: Any) -> str:
    """Local 'Sun 17:00' from an epoch number or an ISO timestamp; '?' when unreadable."""
    try:
        if isinstance(value, (int, float)):
            ts = float(value)
        else:
            ts = datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        return time.strftime("%a %H:%M", time.localtime(round(ts / 60) * 60))  # 20:59:59.7 reads as 21:00
    except (TypeError, ValueError, OverflowError):
        return "?"


def jwt_exp(token: str) -> float | None:
    try:
        payload = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"])
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------------------------ Claude Max

def claude_cli_version(versions: Path = CLAUDE_VERSIONS) -> str:
    """The newest installed Claude Code version (its folder name), else a known-good one."""
    try:
        found = [p.name for p in versions.iterdir() if re.fullmatch(r"\d+(\.\d+)+", p.name)]
        return max(found, key=lambda v: tuple(int(n) for n in v.split("."))) if found else CLAUDE_CLI_VERSION_FALLBACK
    except OSError:
        return CLAUDE_CLI_VERSION_FALLBACK


def _claude_resets(data: Any, now: float) -> tuple[list[dict] | None, str | None]:
    """Banked limit resets from the cedar_ember block: (grants still held, soonest expiry first, None) or (None, why
    unreadable). Only "no_grant" with no grants is a verified zero; "surface", a missing or malformed block is not."""
    block = data.get("cedar_ember") if isinstance(data, dict) else None
    if not isinstance(block, dict) or not isinstance(block.get("grants"), list):
        return None, "no cedar_ember block in the response"
    reason, grants = block.get("ineligible_reason"), block["grants"]
    if reason == "surface":
        return None, "refused for this client (ineligible_reason: surface)"
    if not grants and reason != "no_grant" and not block.get("eligible"):
        return None, f"not readable (ineligible_reason: {reason})"
    out = []
    for g in grants:
        left = g.get("resets_left") if isinstance(g, dict) else None
        if not isinstance(left, int) or isinstance(left, bool):
            return None, "malformed grant in the response"
        exp = _epoch(g.get("ends_at")) if g.get("ends_at") is not None else None
        if left <= 0 or (exp is not None and exp <= now):
            continue
        clears = [c for c in g["clears"] if isinstance(c, str)] if isinstance(g.get("clears"), list) else []
        out.append({"expires_at": exp, "granted_at": _epoch(g.get("starts_at")) if g.get("starts_at") else None,
                    "title": g.get("label"), "count": left, "clears": clears,
                    "usable_now": g.get("usable_now"), "paused": bool(g.get("paused"))})
    return sorted(out, key=lambda c: c["expires_at"] if c["expires_at"] is not None else float("inf")), None


# @beacon[
#   id=oc-usage@claude_usage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reads Claude Max quota (five-hour, weekly, model-scoped weekly) with the SELECTED account's own Claude Code OAuth token (its config dir's .credentials.json, never renewed here), labelling every reading with that account's label/epoch/identity; a second GET (?cedar_ember=1, Claude Code's CLI User-Agent) lists banked limit resets as reset_credits, None with reset_credits_error when unreadable (surface refusal, malformed, HTTP failure) and never spoiling the quota reading; never prints the token.,
# ]
def claude_usage(fetch: Fetch = http_json, creds_path: Path | None = None, now: float | None = None,
                 cli_version: str | None = None, account: dict | None = None) -> dict:
    """{"ok": True, plan, windows: [{label, percent, resets_at}], opus_separate, reset_credits, account} or
    {"ok": False, "error": …, "account"}. `creds_path` overrides the selected account's login (tests); `account`
    pins the selector's record. Every reading says which account it belongs to."""
    now = time.time() if now is None else now
    missing_account = {"label": None, "epoch": None, "identity": None}
    try:
        selected = oc_backend.selected_account() if account is None else account
        summary = oc_backend.account_summary(selected)
        path = Path(creds_path) if creds_path is not None else oc_backend.credentials_path(selected)
    except Exception as e:  # noqa: BLE001 - a selector failure is a failed reading, never another account's reading
        detail = (str(e) if isinstance(e, oc_backend.SeatError)
                  else f"cannot read the selected Claude account ({type(e).__name__})")
        return {"ok": False, "error": detail, "account": missing_account}
    try:
        oauth = json.loads(path.read_text())["claudeAiOauth"]
        token = oauth["accessToken"]
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"no Claude Code login in {path} ({type(e).__name__})", "account": summary}
    expires = oauth.get("expiresAt")
    if isinstance(expires, (int, float)) and expires / 1000 <= now:
        return {"ok": False, "error": f"Claude Code's OAuth token expired at {when(expires / 1000)} "
                                      "(Claude Code renews it on its next call)", "account": summary}
    headers = {"Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
               "Accept": "application/json", "Content-Type": "application/json"}
    try:  # banked resets: their own GET (skip_spend omits the spend ledger the quota read keeps); the CLI's agent
        resets, resets_error = _claude_resets(fetch(CLAUDE_RESETS_URL, {
            **headers, "User-Agent": f"claude-cli/{cli_version or claude_cli_version()} (external, cli)"}), now)
    except Exception as e:  # noqa: BLE001
        resets, resets_error = None, f"read failed ({e if isinstance(e, UsageHTTPError) else type(e).__name__})"
    banked = {"reset_credits": resets, **({"reset_credits_error": resets_error} if resets_error else {})}
    try:
        data = fetch(CLAUDE_USAGE_URL, {**headers, "User-Agent": "claude-code/2.1"})
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"usage endpoint: {e}", "account": summary, **banked}
    windows = []
    shares = {s.get("limit_index"): s for s in data.get("weekly_scoped_shares") or [] if isinstance(s, dict)}
    for i, lim in enumerate(data.get("limits") or []):
        if not isinstance(lim, dict):
            continue
        kind = lim.get("kind")
        if kind == "session":
            label = "five-hour"
        elif kind == "weekly_all":
            label = "weekly"
        elif kind == "weekly_scoped":
            scope = lim.get("scope") or {}
            model = (scope.get("model") or {}).get("display_name") or (scope.get("surface") or "scoped")
            label = f"{model} weekly"
        else:
            label = str(kind or "?")
        row = {"label": label, "kind": kind, "percent": lim.get("percent"), "resets_at": lim.get("resets_at")}
        share = shares.get(i)
        if kind == "weekly_scoped" and share:
            row["allowance_percent_of_weekly"] = share.get("allowance_percent_of_weekly")
            row["used_percent_of_weekly"] = share.get("used_percent_of_weekly")
        windows.append(row)
    if not windows:  # older payload shape: the named windows only
        for key, label in (("five_hour", "five-hour"), ("seven_day", "weekly")):
            w = data.get(key)
            if isinstance(w, dict):
                windows.append({"label": label, "kind": key, "percent": w.get("utilization"),
                                "resets_at": w.get("resets_at")})
    opus_scoped = any("opus" in w["label"].lower() for w in windows)
    return {"ok": True, "plan": oauth.get("rateLimitTier") or oauth.get("subscriptionType"), "windows": windows,
            "opus_separate": bool(data.get("seven_day_opus")) or opus_scoped,
            "extra_usage_enabled": bool((data.get("extra_usage") or {}).get("is_enabled")), "account": summary,
            **banked}


def claude_frame_line(rows: list[dict] | None = None, account: dict | None = None) -> str | None:
    """Fallback: the host's newest native rate-limit frame for the SELECTED account (no Fable), or None when the host
    is unreachable. Frames of the account Dan switched away from are never printed as the current quota."""
    try:
        from oc_backend import connect, quota_line, quota_snapshot
        rows = connect(require_seats=False).call("list") if rows is None else rows
        return quota_line(quota_snapshot(rows, account=account))
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------------------------ ChatGPT plan

def _window(w: Any, now: float) -> dict | None:
    if not isinstance(w, dict):
        return None
    secs = w.get("limit_window_seconds")
    label = ("weekly" if secs == 604800 else "five-hour" if secs == 18000 else
             f"{round(secs / 3600)}-hour" if isinstance(secs, (int, float)) else "window")
    reset = w.get("reset_at")
    if reset is None and isinstance(w.get("reset_after_seconds"), (int, float)):
        reset = now + w["reset_after_seconds"]
    return {"label": label, "percent": w.get("used_percent"), "resets_at": reset}


def _chatgpt_payload(data: Any, now: float) -> dict:
    """Normalize only known quota fields; a changed/empty response must not look like available quota."""
    if not isinstance(data, dict) or not isinstance(data.get("rate_limit"), dict):
        raise RuntimeError("usage endpoint returned no rate-limit object")
    rl = data["rate_limit"]
    windows = [w for w in (_window(rl.get("primary_window"), now), _window(rl.get("secondary_window"), now)) if w]
    if not windows or not all(isinstance(w["percent"], (int, float)) and 0 <= w["percent"] <= 100
                              and isinstance(w["resets_at"], (int, float)) for w in windows):
        raise RuntimeError("usage endpoint returned no valid quota windows")
    extra = data.get("additional_rate_limits")
    for item in extra if isinstance(extra, list) else []:
        if isinstance(item, dict):
            name = item.get("limit_name") or item.get("metered_feature") or item.get("name") or "extra"
            for w in (_window((item.get("rate_limit") or {}).get("primary_window"), now),
                      _window((item.get("rate_limit") or {}).get("secondary_window"), now)):
                if w:
                    windows.append({**w, "label": f"{name} {w['label']}"})
    models = {name: {"available": m.get("available"), "available_at": m.get("available_at")}
              for name, m in (data.get("model_usage") or {}).items() if isinstance(m, dict)}
    return {"ok": True, "plan": data.get("plan_type"), "windows": windows, "models": models,
            "limit_reached": bool(rl.get("limit_reached")), "source": "wham/usage · Codex login (auto-refresh)",
            "observed_at": now, "age_seconds": 0, "stale": False}


def _epoch(value: Any) -> float | None:
    try:
        if isinstance(value, (int, float)):
            return float(value)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _reset_credits(data: Any, now: float) -> list[dict]:
    """Banked weekly resets still usable, soonest expiry first (each expires 30 days after its grant)."""
    out = []
    for c in (data.get("credits") if isinstance(data, dict) else None) or []:
        if not isinstance(c, dict) or c.get("redeemed_at") or c.get("redeem_started_at"):
            continue
        if str(c.get("status") or "available").lower() not in ("available", "active", "unused"):
            continue
        exp = _epoch(c.get("expires_at"))
        if exp is not None and exp <= now:
            continue
        out.append({"expires_at": exp, "granted_at": _epoch(c.get("granted_at")), "title": c.get("title")})
    return sorted(out, key=lambda c: c["expires_at"] if c["expires_at"] is not None else float("inf"))


def _cached_chatgpt(cache_path: Path | None, now: float, error: str, account_key: str | None) -> dict:
    result = {"ok": False, "error": error}
    if cache_path is None:
        return result
    try:
        saved = json.loads(cache_path.read_text())
        if account_key and saved.get("account_key") != account_key:
            return {**result, "notes": ["last reading belongs to a different Codex account; not shown"]}
        age = now - saved["observed_at"]
        if age < 0 or not isinstance(saved.get("windows"), list) or not saved["windows"]:
            return result
        return {**saved, **result, "stale": True, "age_seconds": age,
                "notes": ["historical Codex-account reading only; NOT current quota or verified OpenCode account"]}
    except Exception:
        return result


# @beacon[
#   id=oc-usage@chatgpt_usage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reads wham quota with auto-renewed Codex credentials; retries one 401 after renewal and falls back only to an explicitly stale account-bound last reading with age; also lists banked weekly resets (soonest expiry first) from wham/rate-limit-reset-credits, quietly omitted on failure; never prints credentials.,
# ]
def chatgpt_usage(fetch: Fetch = http_json, auth_path: Path = CODEX_AUTH, now: float | None = None,
                  cache_path: Path | None = CHATGPT_CACHE, force_refresh: bool = False,
                  refresh=refresh_codex_token) -> dict:
    """Fresh endpoint reading or an explicitly stale last-good snapshot, never stale quota presented as live."""
    now = time.time() if now is None else now
    account_key = None
    notes = []
    try:
        # Identify the cache account even when renewal fails. Never emit the account ID itself.
        try:
            before = json.loads(auth_path.read_text())
        except Exception:
            raise RuntimeError("no usable Codex ChatGPT login; run `codex login`") from None
        account = (before.get("tokens") or {}).get("account_id")
        if account:
            account_key = hashlib.sha256(account.encode()).hexdigest()
        auth, notes, renewal_attempted = codex_login(auth_path, now, force_refresh, refresh)
        tokens = auth["tokens"]
        account = tokens.get("account_id")
        if not account:
            raise RuntimeError("Codex login has no account ID; run `codex login`")
        account_key = hashlib.sha256(account.encode()).hexdigest()
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {tokens['access_token']}", "User-Agent": "codex_cli_rs/0.161.0",
                       "originator": "codex_cli_rs", "Accept": "application/json", "ChatGPT-Account-Id": account}
            try:
                data = fetch(CHATGPT_USAGE_URL, headers)
                break
            except UsageHTTPError as e:
                if e.status != 401 or attempt or renewal_attempted:
                    raise
                auth, renewed_notes, renewal_attempted = codex_login(auth_path, now, force=True, refresh=refresh)
                notes.extend(renewed_notes)
                tokens = auth["tokens"]
                if tokens.get("account_id") != account:
                    raise RuntimeError("Codex account changed during usage request; try again")
        reading = _chatgpt_payload(data, now)
        reading.update(token_expires_at=jwt_exp(tokens["access_token"]), account_key=account_key, notes=notes)
        try:  # banked resets live on their own endpoint; failure never spoils the quota reading
            reading["reset_credits"] = _reset_credits(fetch(CHATGPT_RESET_CREDITS_URL, headers), now)
        except Exception as e:  # noqa: BLE001
            reading["reset_credits"] = None
            notes.append(f"banked resets unavailable ({type(e).__name__})")
        if cache_path is not None:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                _atomic_private(cache_path, (json.dumps(reading) + "\n").encode())
            except Exception:
                reading["notes"].append("could not save last-good usage snapshot")
        return reading
    except Exception as e:
        error = str(e) if type(e) in (RuntimeError, UsageHTTPError) else f"usage unavailable ({type(e).__name__}); check Codex login/network"
        reading = _cached_chatgpt(cache_path, now, error, account_key)
        reading["notes"] = notes + reading.get("notes", [])
        return reading


# ------------------------------------------------------------------------------------ output

def _pct(v: Any) -> str:
    return f"{v:g}%" if isinstance(v, (int, float)) else "?"


def _as_of(reading: dict) -> str:
    at = reading.get("observed_at")
    if not isinstance(at, (int, float)):
        return "as of unknown"
    age = max(0, reading.get("age_seconds", 0))
    age_text = f"{age:.0f}s" if age < 60 else f"{age / 60:.0f}m" if age < 3600 else f"{age / 3600:.1f}h"
    return f"as of {datetime.fromtimestamp(at).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')} ({age_text} old)"


CLEARS = {"five_hour": "five-hour", "seven_day": "weekly"}


def _banked_line(credits: list[dict]) -> str:
    """'banked resets   2   next expires Thu 10-22 15:24 EDT  (then …)'; a grant may hold several (count) and name
    the limits it clears (Claude)."""
    def _exp(c: dict) -> str:
        at = c.get("expires_at")
        stamp = datetime.fromtimestamp(at).astimezone().strftime("%a %m-%d %H:%M %Z") if isinstance(at, (int, float)) else "?"
        clears = " + ".join(CLEARS.get(k, k) for k in c.get("clears") or [])
        return stamp + (f" ×{c['count']}" if (c.get("count") or 1) > 1 else "") + (f" (clears {clears})" if clears else "")
    if not credits:
        return "   banked resets   0"
    total = sum(c.get("count") or 1 for c in credits)
    rest = ", ".join(_exp(c) for c in credits[1:])
    return f"   banked resets {total:>3}   next expires {_exp(credits[0])}" + (f"  (then {rest})" if rest else "")


def _account_tail(reading: dict) -> str:
    """' · account work (login 1a2b3c4d, epoch 2)' — every Claude reading says whose quota it is."""
    account = reading.get("account") if isinstance(reading.get("account"), dict) else None
    return f" · account {oc_backend.account_text(account)}" if account else ""


def render(claude: dict, chatgpt: dict, frame_line: str | None = None) -> list[str]:
    lines = []
    if claude.get("ok"):
        lines.append(f"🔋 Claude Max ({claude.get('plan') or '?'})" + _account_tail(claude))
        for w in claude["windows"]:
            tail = ""
            if w.get("allowance_percent_of_weekly") is not None:
                tail = (f"  (may use up to {_pct(w['allowance_percent_of_weekly'])} of the weekly total; "
                        f"so far {_pct(w.get('used_percent_of_weekly'))} of it)")
            lines.append(f"   {w['label']:<14}{_pct(w['percent']):>5}  resets {when(w['resets_at'])}{tail}")
        if not claude.get("opus_separate"):
            lines.append("   Opus: no separate limit (it draws on the weekly total)")
    else:
        lines.append(f"🔋 Claude Max: unavailable: {claude.get('error')}" + _account_tail(claude))
        if frame_line:
            lines.append(f"   last host frame (no Fable limit): {frame_line}")
    if isinstance(claude.get("reset_credits"), list):
        lines.append(_banked_line(claude["reset_credits"]))
    elif claude.get("reset_credits_error"):
        lines.append(f"   banked resets   unavailable: {claude['reset_credits_error']}")
    if chatgpt.get("ok") or chatgpt.get("stale"):
        exp = chatgpt.get("token_expires_at")
        lines.append(f"🔋 ChatGPT plan ({chatgpt.get('plan') or '?'})"
                     + ("  ⚠️ STALE — historical reading, NOT current quota" if chatgpt.get("stale") else "")
                     + ("  ⏸️ LIMIT REACHED" if chatgpt.get("limit_reached") else "")
                     + (f"  · access token valid until {datetime.fromtimestamp(exp).astimezone().strftime('%Y-%m-%d %H:%M %Z')}"
                        if exp and not chatgpt.get("stale") else ""))
        lines.append(f"   source: {chatgpt.get('source') or '?'} · {_as_of(chatgpt)}")
        if chatgpt.get("stale"):
            lines.append(f"   current reading unavailable: {chatgpt.get('error')}")
        else:
            lines.append("   account: Codex login; match to OpenCode's selected account is not verified")
        for w in chatgpt["windows"]:
            lines.append(f"   {w['label']:<14}{_pct(w['percent']):>5}  "
                         + ("recorded reset " if chatgpt.get("stale") else "resets ") + when(w['resets_at']))
        if not chatgpt["windows"]:
            lines.append("   no rate-limit window reported")
        for name, m in chatgpt["models"].items():
            state = ("availability unknown" if m.get("available") is None else "available now" if m.get("available") else
                     f"NOT available until {when(m['available_at'])}" if m.get("available_at") else "NOT available")
            if chatgpt.get("stale"):
                state = "historical availability only; current state unknown"
            lines.append(f"   {name}: {state} (no separate % reported)")
        if isinstance(chatgpt.get("reset_credits"), list) and not chatgpt.get("stale"):
            lines.append(_banked_line(chatgpt["reset_credits"]))
    else:
        lines.append(f"🔋 ChatGPT plan: unavailable: {chatgpt.get('error')}")
    for note in chatgpt.get("notes", []):
        lines.append(f"   note: {note}")
    return lines


# @beacon[
#   id=oc-usage@main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=`oc.sh usage`: Claude Max OAuth quota from the SELECTED account's own login, labelled with its label/epoch/identity and falling back only to that account's host frame, plus ChatGPT wham quota with automatic Codex renewal and explicit source/age or stale snapshot, each with its banked resets line; --json and --refresh-codex; never prints tokens or changes OpenCode credentials.,
# ]
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh usage", description=__doc__.split("\n\n")[0],
                                 epilog="ChatGPT: auto-renews Codex OAuth (private atomic backup); never changes OpenCode credentials. "
                                        "Do not run Codex login/refresh concurrently. Failed readings fall back explicitly STALE with age.")
    ap.add_argument("--json", action="store_true", help="print one JSON object instead of lines")
    ap.add_argument("--refresh-codex", action="store_true", help="renew Codex OAuth now (normally automatic near expiry)")
    args = ap.parse_args(argv)
    claude, chatgpt = claude_usage(), chatgpt_usage(force_refresh=args.refresh_codex)
    frame = None if claude.get("ok") else claude_frame_line()
    if args.json:
        print(json.dumps({"claude": claude, "chatgpt": chatgpt, "claude_frame_line": frame}, indent=1))
    else:
        print("\n".join(render(claude, chatgpt, frame)))
    return 0 if claude.get("ok") or chatgpt.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
