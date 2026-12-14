#!/usr/bin/env python3
"""oc_usage.py — every subscription's quota in one call: Claude, ChatGPT, Kimi, z.ai, Ollama Cloud, Grok and OpenRouter.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh usage
    bash …/oc.sh usage --verbose                          # full per-account prose blocks, notes and disabled ledgers
    bash …/oc.sh usage --json                             # normalized `subscriptions` snapshot (no duplicate keys)
    bash …/oc.sh usage --account work                     # a bare label still means Claude
    bash …/oc.sh usage --account kimi:main --json         # any provider's P:LABEL account → `subscription`
    bash …/oc.sh usage --provider chatgpt --account work --json
    bash …/oc.sh usage --provider chatgpt --list-accounts [--json]
    bash …/oc.sh subscriptions snapshot [--provider P] [--refresh-only]  # the same normalized snapshot object
    bash …/oc.sh usage --wake grok [--json]               # wake one stale meter now (P or P:LABEL), then read it

The private registry holds account labels, order, settings and credential references, never secrets. Plain text shows
every enabled account in ADAPTERS order; --json adds the normalized `subscriptions` snapshot without changing raw keys.
Focused calls read only what they name (the merged bare-Claude-label census excepted) and add `subscription`.

Spends no model quota on any provider:
  • Claude Max: GET https://api.anthropic.com/api/oauth/usage (what Claude Code's /usage screen reads) with Claude
    Code's own OAuth token from the SELECTED account's login folder (~/.claude for the default account, or the
    account's own CLAUDE_CONFIG_DIR) → weekly (all models) and every model-scoped weekly limit (Fable today). Every
    reading names the account it belongs to (label, epoch and a stable login identity, never the token).
    Extra usage keeps its enabled/disabled state, provider minor-unit monthly limit and spend, and cap headroom.
    The monthly spending allowance is NOT a prepaid balance; an unreported balance stays unknown ([ap:6932VR]).
    `--account ‹label›` reads that named Claude account for the legacy `claude` value — resolved against the live native
    logins, never selecting it, never touching ChatGPT. `--account P:‹label›` names any provider's account instead.
    Plain and named CLI calls also list every enrolled Claude
    account in enrolment order under `claude_accounts`; the selected-for-new-work account is marked. A due login gets
    one detached native renewal per account, while the caller returns at once with its stale last-good reading or
    "not available yet — refresh triggered; retry in about a minute" and `retry_at`.
    All callers (pane and CLI) share one private identity-keyed snapshot: ordinary quota TTL 120s, banked resets
    1h, an interprocess lock and persistent 429 Retry-After/backoff (shared across readers per account/endpoint).
    Primary quota is read first; its 429 stops all GETs, while a secondary banked-only 429 never hides healthy quota.
    --refresh deliberately renews an expired/near-expiry login through that account's own native Claude Code
    /context command (no model turn, hooks, user plugins, MCP or saved session), then reads both endpoints.
    --refresh-only forces only the primary read without starting Claude or triggering a background renewal; other
    Claude accounts stay cache-first to protect the pane's child timeout. The existing 30s request minimum remains,
    except after a renewal/local-auth recovery; provider backoff always wins.
    A failed refresh keeps last-good windows explicitly
    historical with their original observed_at/age_seconds; it never restamps old quota as current. A failed detached
    renewal has a short cooldown, shown as auth-needed/stale with its error instead of another native call each poll.
    If that call is impossible, it falls back to the host's newest native rate-limit frame for that SAME account
    (oc_backend.quota_line: seven-day only, no Fable). Banked limit resets come from a second GET,
    ?cedar_ember=1&skip_spend=1, sent with Claude Code's CLI User-Agent (any other agent is refused as "surface").
    Secret-free endpoint/caller/status receipts: $XDG_STATE_HOME/opencode-companion/claude-usage/requests.jsonl
    (bounded to 1 MiB); private snapshots and shared backoff live beside it. No tokens or server bodies are logged.
    An old account's cached frame never describes the account Dan just switched to; with no frame for it yet the
    quota is unknown, not the other account's.
  • ChatGPT plan: GET https://chatgpt.com/backend-api/wham/usage with ONE account's Codex login — the default
    ~/.codex/auth.json, or a configured account's own <codex_home>/auth.json. Neither its token nor its quota is ever
    taken from another account. Its access token renews automatically within five minutes of expiry (or once on
    HTTP 401), using Codex's OAuth refresh flow. The complete Codex-format file is replaced atomically, with a private
    auth.json.usage.bak backup. OpenCode's credentials are NEVER changed. --refresh-codex exercises renewal now.
    Never run a Codex login/refresh concurrently with this command. An uncertain refresh outcome leaves a private
    .usage-pending.json journal and blocks automatic reuse of the possibly consumed refresh token; review it or
    reconnect rather than retrying rotation blindly. The token-sharing OpenCode route supplies neither quota headers
    nor a token accepted by wham/usage.
    Accounts: ~/.config/opencode-companion/chatgpt-accounts.json maps labels to {codex_home, opencode_credential_id}.
    `--provider chatgpt --account ‹label›` reads that account's own login, and every reading is stamped with its label
    and whether OpenCode reports that exact credential active. `--provider chatgpt` without `--account` reads the
    account OpenCode is actually using (explicit UNKNOWN rather than a guess when that cannot be read); with no
    registry at all the old default Codex login is read and marked NOT verified. `--provider chatgpt --list-accounts
    [--json]` shows the configured entries and OpenCode's live active ID/label without reading quota (never a
    credential value). Active state comes from the secret-free public GET /api/integration list — its first credential
    connection is the CLI's own "(active)" account — and is a configured binding, not a cryptographic identity proof.
  • Kimi Code: GET https://api.kimi.ai/coding/v1/usages with the registry account's `kimi-code-plan-global` OpenCode API key,
    Bearer auth, JSON Accept and an honest NEXUS-Harness User-Agent (Python's default urllib identity is Cloudflare-
    blocked). Ratio-only 5-hour, optional weekly and monthly windows use the percent unit (limit 100), never invented
    token/request counts; the Extra Usage wallet is a separate balance. The old Console-only claim is false: this is
    the official client's API-key route.
  • z.ai GLM Coding Plan: GET https://api.z.ai/api/monitor/usage/quota/limit with the registry account's `zai-coding-plan`
    OpenCode API key as raw Authorization (NO Bearer) and Accept-Language en-US,en. `unit:3, number:5` is the rolling
    five-hour credit window and `unit:6, number:1` the weekly one; counts are credits, and exact percentages are
    computed from them when present. An absent first-use reset is unknown, not an error.
  • Ollama Cloud (Max): GET https://ollama.com/api/balance with the registry account's `ollama-cloud` OpenCode API
    key as a Bearer token. The plan is one monthly dollar allowance (`included.allowance_usd` minus
    `included.balance_usd`, reset at `included.period.until`); `purchased.balance_usd` is a separate prepaid balance
    that lifts the refusal to extra usage, never a window. A legacy plan's `included.session`/`included.weekly`
    percentages are reported as their own windows with a note. An unsaved key reads plainly as no credential saved,
    never as a failed command.
  • Open Design (Max): the saved Vela prod control login reads the current workspace's DeepSeek Flash funding-check.
    Only returned Coding Plan windows are real meters; the separate subscription/recharge wallet is not added to
    their limits. The Cloud API key cannot read billing. Missing or rejected control logins name the full Vela
    sign-in command; an absent monthly window stays an explicitly labelled ledger estimate.
  • Grok (xAI subscription): GET the Grok CLI billing endpoint with the saved subscription OAuth selected by credential
    id, never the metered API key. The account-wide weekly percentage is coarse and rounded up; above 100% reads 100 used
    / 0 left with an exhaustion note. At 100% Grok refuses because overage is off. OpenCode alone refreshes the OAuth,
    on its next Grok call; when the token has lapsed or lapses within OpenCode's five-minute margin, the meter wake
    makes that call (one tiny prompt in a throwaway session, deleted), and meanwhile the reading stays auth-needed or
    historical with "meter wake in flight; retry about HH:MM". The reader itself never refreshes, rotates or activates.
  • OpenRouter prepaid credit: GET /api/v1/key and /api/v1/credits with the account's saved inference key. The lifetime
    balance is total_credits - total_usage, not a window, and warns below the registry's warn_below_usd (default $50).
    Per-key usage and an optional key limit stay separate; a /credits 403 or failure leaves the balance unknown, not zero.
  • The API-key readers share `oc_usage_api.py`: one provider module plus one import registration line here adds a
    provider. Each resolves its active or `credential_id`-selected saved key through the public integration list and
    GET /api/credential in memory (never prints the secret response), uses short timeouts, and keeps an identity-keyed
    0600 last-good/backoff cache under $XDG_STATE_HOME/opencode-companion/api-key-usage/. New providers are read
    concurrently in the default call; --json adds top-level keys. Readings follow the locked contract [ap:LCTHYT] §3:
    schemaVersion/id/provider/account/ok/status/source/observed_at/age_seconds/stale/error/retry_at/windows/balances/
    banked_resets/models/capabilities/provider_data/notes. Null never means zero.
  • Stale meters heal themselves (`oc_usage_wake.py`): a provider module may declare a wake (what renews its meter,
    when a reading is due, a claim and a failure cooldown). Every ordinary read hands its reading to it, so the
    5-minute sampler, this command, `oc.sh subscriptions` and the Manager App start one detached, claimed wake per
    due meter and return the last-good reading at once; a failed wake leaves the reading STALE with its reason and
    never fails the call. Declared today: Grok (a tiny call through OpenCode) and the usage ledger (one call load).
    Claude keeps its detached native renewal above; ChatGPT renews its Codex token on the read; Kimi, z.ai, Ollama
    Cloud and OpenRouter read saved keys that do not lapse. `--wake P[:LABEL]` wakes one meter now and reads it again;
    `--refresh-only` reads never wake. A wake records itself only in its claim file under
    $XDG_STATE_HOME/opencode-companion/meter-wake/.
Every ChatGPT reading names its source and age. On failure the last successful reading is explicitly STALE, never
treated as current (even across a reset). Cache: $XDG_STATE_HOME/opencode-companion/chatgpt-usage.json, or
chatgpt-usage-<label>.json per configured account — a cache is never shown under another account. Tokens are never
printed. Missing/revoked refresh credentials need `codex login`, not routine access-token expiry.
Exit 0 when at least one account answered, 1 when none did; a named read is 0 iff its primary reading is ok, and
`--provider P` for a new provider is 0 iff any of its accounts is ok. Malformed registry input is reported without
changing those exit rules. Study: [ap:K39RWO].
"""

from __future__ import annotations

import argparse
import atexit
import base64
import copy
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_backend  # the Claude account selector (label/config dir/epoch/identity) and the host frame fallback
import chatgpt_accounts  # the ChatGPT label → CODEX_HOME/OpenCode-credential registry and the live active-account read
import oc_usage_api  # the explicit API-key provider registry, credential selection and normalized last-good cache
# A new API-key provider needs its own module, one import here (import performs its one registration) and its
# adapter in oc_subscriptions.py; docs/subscription-providers.md lists every step.
import oc_usage_kimi  # noqa: F401
import oc_usage_zai  # noqa: F401
import oc_usage_go  # noqa: F401
import oc_usage_grok  # noqa: F401
import oc_usage_openrouter  # noqa: F401
import oc_usage_ollama  # noqa: F401
import oc_usage_opendesign  # noqa: F401
import oc_usage_cmdcode  # noqa: F401
import oc_usage_neon  # noqa: F401  (one hourly native observation owner plus the local pooled estimate)
import oc_usage_ledger  # noqa: F401  (registry-only: the estimate for plans with no usage endpoint)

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
CLAUDE_CACHE_DIR = CHATGPT_CACHE.parent / "claude-usage"
CLAUDE_TTL = 120
CLAUDE_ANNUAL_SOURCE = "native rate-limit frame · Claude Code annual OAuth"
CLAUDE_BANKED_TTL = 3600
CLAUDE_MIN_GAP = 30
CLAUDE_RENEWAL_TTL = 180  # longer than lock wait + native renewal + both endpoint reads
CLAUDE_RENEWAL_RETRY = 60
CLAUDE_RENEWAL_MESSAGE = "not available yet — refresh triggered; retry in about a minute"
_CLAUDE_CACHE_DEFAULT = object()

Fetch = Callable[[str, dict], Any]  # (url, headers) -> parsed JSON; raises on failure


class UsageHTTPError(RuntimeError):
    def __init__(self, status: int, code: str = "", retry_after: float | None = None):
        self.status, self.code, self.retry_after = status, code, retry_after
        super().__init__(f"HTTP {status}" + (f" ({code})" if code else ""))


class CodexAuthError(RuntimeError):
    """Typed Codex login/renewal failure carrying needs_login and optional provider error_code/http_status."""

    def __init__(self, message: str, *, code: str = "", status: int | None = None, needs_login: bool = True):
        super().__init__(message)
        self.code = code
        self.status = status
        self.needs_login = needs_login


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
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT if timeout is None else timeout) as r:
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
        raise CodexAuthError("no usable Codex ChatGPT login; `codex login` creates it") from None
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
        raise CodexAuthError(message + (f" (access token expired at {when(exp)})" if exp is not None else ""))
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
                    raise CodexAuthError(f"previous Codex renewal outcome is uncertain; NOT retrying its refresh token; "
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
        detail = str(e) if isinstance(e, (RuntimeError, UsageHTTPError)) and refresh is refresh_codex_token else type(e).__name__
        message = f"Codex renewal failed: {detail}; revoked/expired refresh credentials require `codex login`"
        recovery = Path(str(auth_path) + ".usage-recovery.json")
        if recovery.exists():
            message += f"; private issued-token recovery file needs review: {recovery}"
        elif pending.exists():
            message += f"; renewal outcome uncertain, automatic refresh retry blocked by {pending}"
        if exp is not None and exp > now:
            return auth, [message + "; trying the still-valid access token"], attempted
        err_code = e.code if isinstance(e, (UsageHTTPError, CodexAuthError)) else ""
        err_status = e.status if isinstance(e, (UsageHTTPError, CodexAuthError)) else None
        needs_login = (isinstance(e, CodexAuthError) and e.needs_login) or bool(err_code) or err_status in (400, 401, 403)
        raise CodexAuthError(message, code=err_code, status=err_status, needs_login=needs_login) from None


def when(value: Any, now: float | None = None) -> str:
    """Local weekday/time, with the date included when a reset is over six days out; '?' when unreadable."""
    try:
        if isinstance(value, (int, float)):
            ts = float(value)
        else:
            ts = datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        current = time.time() if now is None else now
        pattern = "%a %m-%d %H:%M" if ts - current > 6 * 86400 else "%a %H:%M"
        return time.strftime(pattern, time.localtime(round(ts / 60) * 60))  # 20:59:59.7 reads as 21:00
    except (TypeError, ValueError, OverflowError):
        return "?"


def jwt_exp(token: str) -> float | None:
    try:
        payload = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"])
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------------------------ Claude Max

# @beacon[
#   id=oc-usage@claude_request,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=One Claude usage GET with bounded private secret-free receipts: actual endpoint attempts record account label, active/named view, parent caller, status and latency only, never request headers, credentials or provider bodies; diagnostics cannot fail a quota read.,
# ]
def _claude_request(fetch: Fetch, url: str, headers: dict, summary: dict) -> Any:
    """Secret-free endpoint receipts: account label, parent caller, status and latency, never headers/bodies."""
    started, status = time.time(), "error"
    try:
        result = fetch(url, headers)
        status = 200
        return result
    except UsageHTTPError as error:
        status = error.status
        raise
    finally:
        if fetch is http_json:
            try:
                parent = Path(f"/proc/{os.getppid()}/cmdline").read_bytes().split(b"\0")
                caller = next((Path(p.decode()).name for p in parent if p.endswith((b".py", b".sh"))), "other")
                event = {"at": started, "account": summary.get("label"), "pid": os.getpid(),
                         "ppid": os.getppid(), "caller": caller,
                         "view": "named" if "--account" in sys.argv else "active",
                         "endpoint": "banked" if url == CLAUDE_RESETS_URL else "quota", "status": status,
                         "seconds": round(time.time() - started, 3)}
                CLAUDE_CACHE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
                path = CLAUDE_CACHE_DIR / "requests.jsonl"
                import fcntl
                fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a+") as out:
                    fcntl.flock(out, fcntl.LOCK_EX)
                    if os.fstat(out.fileno()).st_size > 1024 * 1024:
                        out.seek(0)
                        out.truncate()
                    out.write(json.dumps(event) + "\n")
            except Exception:
                pass  # diagnostics must never break the reading


def _claude_cached_snapshot(state: dict, summary: dict, now: float) -> dict:
    """Compose provenance without restamping measurements; old readers' enabled-only snapshots
    retain that entitlement during rolling deployment, with cap and balance explicitly unknown.
    """
    latest = copy.deepcopy(state.get("latest") or {"ok": False, "error": "no Claude quota reading yet"})
    good = copy.deepcopy(state.get("last_good") or {})
    reading = latest if latest.get("ok") else {**good, **latest}
    if not isinstance(reading.get("extra_usage"), dict) and type(reading.get("extra_usage_enabled")) is bool:
        reading["extra_usage"] = {"is_enabled": reading["extra_usage_enabled"]}
    if good and not latest.get("ok"):
        reading["stale"] = True
    observed = reading.get("observed_at")
    reading.update(account=summary, age_seconds=max(0.0, now - observed) if isinstance(observed, (int, float)) else None)
    if isinstance(observed, (int, float)) and now - observed >= CLAUDE_TTL:
        reading["stale"] = True
    if isinstance(state.get("banked_at"), (int, float)):
        reading["reset_credits_observed_at"] = state["banked_at"]
        reading["reset_credits_age_seconds"] = max(0.0, now - state["banked_at"])
    if not isinstance(reading.get("reset_credits"), list) and isinstance(state.get("banked"), dict):
        reading.update(copy.deepcopy(state["banked"]))
        reading["reset_credits_stale"] = True
    if isinstance(reading.get("reset_credits"), list):
        reading["reset_credits"] = [g for g in reading["reset_credits"]
                                    if g.get("expires_at") is None or g["expires_at"] > now]
    retry_at = state.get("retry_at", 0)
    if retry_at > now:
        reading["retry_at"] = retry_at
        if latest.get("rate_limited"):
            reading["note"] = ("Claude quota refresh is waiting for the provider's retry time. "
                               + ("Last reading kept." if good else "No reading yet."))
    banked_retry = state.get("banked_retry_at", 0)
    if banked_retry > now:
        reading.update(reset_credits_rate_limited=True, reset_credits_retry_at=banked_retry,
                       reset_credits_stale=True,
                       reset_credits_note="Claude banked reset refresh is waiting for the provider's retry time.")
    return reading


def _claude_backoff(count: int, retry_after: float | None) -> float:
    return (max(CLAUDE_MIN_GAP, retry_after) if isinstance(retry_after, (int, float))
            else min(1800, 120 * 2 ** (min(10, count) - 1)))


# @beacon[
#   id=oc-usage@claude_login,
#   slice_labels=opc-basic,opc-claude-seats,opc-pane,
#   kind=ast,
#   comment=Read one Claude login; only an explicit renewal runs its native zero-turn /context with sanitized account-local auth and customizations disabled. Claude Code alone owns locks and credential writes; missing/failed renewal is an account-named needs-login reading, never a prompt or switch.,
# ]
def claude_login(path: Path, selected: dict, now: float, renew: bool = False) -> tuple[dict, dict | None, bool]:
    """(OAuth in memory, local failure, renewed). Never POST or write Claude credentials ourselves."""
    summary = oc_backend.account_summary(selected)
    label = summary.get('label') or 'default'

    def failure(reason, needs_login=True):
        return {'ok': False, 'account': summary, 'local_auth_error': True, 'needs_login': needs_login,
                'error': f"Claude account {label} needs login: {reason}" if needs_login else reason}

    def stored():
        oauth = json.loads(path.read_text())['claudeAiOauth']
        if not isinstance(oauth, dict):
            raise ValueError('no OAuth object')
        return oauth

    try:
        oauth = stored()
    except Exception:
        return {}, failure('no usable Claude Code login'), False
    expires = oauth.get('expiresAt')
    due = isinstance(expires, (int, float)) and expires / 1000 <= now + 300
    renewed = False
    if renew and due:
        if not isinstance(oauth.get('refreshToken'), str) or not oauth['refreshToken'].strip():
            return oauth, failure('no refresh token'), False
        from claude_headless.accounts import account_environment
        from claude_headless.launch import CLI, sanitize_environment
        env = account_environment(sanitize_environment(os.environ)[0], selected)
        env.update(DISABLE_AUTOUPDATER='1', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
        try:
            cwd = CLAUDE_CACHE_DIR / 'native-read'
            cwd.mkdir(parents=True, exist_ok=True, mode=0o700)
            # --bare is deliberately NOT used: it disables OAuth. Safe mode retains native OAuth
            # while skipping user/project hooks/plugins/instructions; no managed hooks are installed here.
            subprocess.run([CLI, '-p', '/context', '--model', 'haiku', '--safe-mode',
                            '--setting-sources', '', '--settings', '{"disableAllHooks":true}',
                            '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--tools', '',
                            '--no-chrome', '--permission-mode', 'dontAsk', '--permission-prompts', 'none',
                            '--no-session-persistence', '--output-format', 'json',
                            '--system-prompt', 'Reply with exactly OK.'], env=env, cwd=cwd,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=45)
        except Exception:
            # A CLI diagnostic/exception can contain credentials: never publish or log it.
            pass
        try:
            # Even a CLI that failed/timed out after its save may have renewed successfully.
            # Native lock/CAS (or another native session) owns that result, not the exit code.
            oauth = stored()
            expires = oauth.get('expiresAt')
            renewed = (isinstance(expires, (int, float)) and expires / 1000 > now + 300
                       and isinstance(oauth.get('accessToken'), str) and bool(oauth['accessToken']))
        except Exception:
            return {}, failure('native renewal failed; no login was opened'), False
        if not renewed:
            return oauth, failure('native renewal did not produce a current token; no login was opened'), False
    if not isinstance(oauth.get('accessToken'), str) or not oauth['accessToken']:
        return oauth, failure('no access token'), renewed
    if isinstance(expires, (int, float)) and expires / 1000 <= now:
        if not oauth.get('refreshToken'):
            return oauth, failure('no refresh token'), renewed
        return oauth, failure(f"Claude account {label}: OAuth access token expired at {when(expires / 1000)}; "
                              "press Refresh (CLI: --refresh) to renew it without switching accounts", False), renewed
    return oauth, None, renewed


# @beacon[
#   id=oc-usage@shared_claude_usage,
#   slice_labels=opc-basic,opc-claude-seats,opc-pane,
#   kind=ast,
#   comment=One identity-keyed Claude snapshot: flock coalesces native deliberate renewal and endpoint reads; local auth failures never stamp a request attempt, and recovery bypasses stale admission gates once. Ordinary quota/banked TTLs 120s/1h and refresh 30s remain; primary and banked 429 backoffs always win, with historical figures retained.,
# ]
def _shared_claude_usage(fetch: Fetch, path: Path, now: float, cli_version: str | None,
                         selected: dict, directory: Path, force: bool, fixed_now: bool, renew: bool = False) -> dict:
    """Disk owns admission; only an actual GET stamps attempted_at, never a local expiry check."""
    import fcntl
    summary = oc_backend.account_summary(selected)
    identity = str(selected.get("identity") or ("folder:" + str(path.resolve().parent)))
    key = hashlib.sha256(identity.encode()).hexdigest()
    cache = Path(directory) / (key + ".json")
    state = {}
    try:
        cache.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(cache.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a") as lock:
            deadline = time.monotonic() + TIMEOUT * 2 + 5
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("another Claude quota reader is still refreshing; try again shortly")
                    time.sleep(.05)
            if not fixed_now:
                now = time.time()  # waiting for another process never freezes the freshness clock
            try:
                candidate = json.loads(cache.read_text())
                if isinstance(candidate, dict) and candidate.get("identity") == identity:
                    state = candidate
            except (OSError, ValueError):
                pass
            if state.get("retry_at", 0) > now:
                return _claude_cached_snapshot(state, summary, now)
            oauth, local_error, renewed = claude_login(path, selected, now, renew=renew)
            latest = state.get('latest') or {}
            # Accept old-format local failures too: a pre-upgrade expiry check stamped attempted_at
            # even though it sent nothing. A now-valid login must not replay that failure for 120/30s.
            recovered = (local_error is None and (latest.get('local_auth_error') or
                         str(latest.get('error', '')).startswith(("Claude Code's OAuth token expired at ",
                                                                'no Claude Code login in '))))
            if local_error is not None:
                state.update(identity=identity, latest=local_error)
                _atomic_private(cache, (json.dumps(state) + '\n').encode())
                return _claude_cached_snapshot(state, summary, now)
            if not fixed_now:
                now = time.time()
            attempted = state.get("attempted_at")
            good = state.get("last_good") or {}
            observed = good.get("observed_at")
            limited = bool((state.get("latest") or {}).get("rate_limited"))
            fresh = (not limited and isinstance(observed, (int, float)) and 0 <= now - observed <
                     (CLAUDE_MIN_GAP if force else CLAUDE_TTL))
            gap = isinstance(attempted, (int, float)) and now - attempted < (CLAUDE_MIN_GAP if force or limited else CLAUDE_TTL)
            if not (renewed or recovered) and (gap or fresh):
                return _claude_cached_snapshot(state, summary, now)
            state.update(identity=identity, attempted_at=now)
            # Record admission before I/O. A killed reader cannot cause immediate retries by every caller.
            _atomic_private(cache, (json.dumps(state) + "\n").encode())
            banked = state.get("banked")
            banked_at = state.get("banked_at")
            banked_ttl = CLAUDE_MIN_GAP if force else CLAUDE_BANKED_TTL
            if not isinstance(banked_at, (int, float)) or not 0 <= now - banked_at < banked_ttl:
                banked = None
            if state.get("banked_retry_at", 0) > now:
                banked = copy.deepcopy(state.get("banked") or {"reset_credits": None})
                banked.update(reset_credits_rate_limited=True, reset_credits_retry_at=state["banked_retry_at"])
            try:
                reading = _read_claude_usage(fetch, path, now, cli_version, selected, _banked=banked, _oauth=oauth)
            except Exception as error:
                reading = {"ok": False, "error": "Claude usage response unavailable (" + type(error).__name__ + ")"}
            if not fixed_now:
                now = time.time()  # Retry-After starts at the response, never at a slow request's start.
            reading.update(source="api/oauth/usage · Claude Code login", stale=False)
            if reading.get("reset_credits") is not None and banked is None:
                state["banked"] = {"reset_credits": reading["reset_credits"]}
                state["banked_at"] = now
                state.update(banked_retry_at=0, banked_rate_limit_count=0)
            if "reset_credits_retry_after" in reading:
                count = min(10, int(state.get("banked_rate_limit_count", 0)) + 1)
                delay = _claude_backoff(count, reading.pop("reset_credits_retry_after"))
                state.update(banked_rate_limit_count=count, banked_retry_at=now + delay)
                reading["reset_credits_retry_at"] = state["banked_retry_at"]
            if reading.get("ok"):
                reading.update(observed_at=now, age_seconds=0)
                state["last_good"] = {k: copy.deepcopy(v) for k, v in reading.items() if k not in
                                      ("rate_limited", "retry_after", "retry_at", "note", "reset_credits_rate_limited",
                                       "reset_credits_retry_after", "reset_credits_retry_at", "reset_credits_note")}
            if reading.get("rate_limited"):
                count = min(10, int(state.get("rate_limit_count", 0)) + 1)
                delay = _claude_backoff(count, reading.pop("retry_after", None))
                state.update(rate_limit_count=count, retry_at=now + delay)
                reading["retry_at"] = state["retry_at"]
            else:
                state.update(rate_limit_count=0, retry_at=0)
            state["latest"] = reading
            _atomic_private(cache, (json.dumps(state) + "\n").encode())
            return _claude_cached_snapshot(state, summary, now)
    except Exception as error:
        # No unlocked fallback: broken cache admission must not turn many callers into a provider storm.
        if not state:
            try:  # Atomic replacements make a lock-free LAST-GOOD read safe; never use it to admit requests.
                candidate = json.loads(cache.read_text())
                if isinstance(candidate, dict) and candidate.get("identity") == identity:
                    state = candidate
            except (OSError, ValueError):
                pass
        state["latest"] = {"ok": False, "error": "Claude quota cache unavailable (" + type(error).__name__ + ")"}
        return _claude_cached_snapshot(state, summary, now)


def _claude_renewal_cached_snapshot(selected: dict, path: Path, directory: Path, now: float) -> dict | None:
    """While our detached renewal is claimed, serve its account's atomic last-good state without its flock.

    The marker is only an admission hint: quota figures still come from the identity-keyed snapshot, with their
    original observation time. No cache means no reading yet; the census supplies the exact pending message."""
    identity = str(selected.get("identity") or ("folder:" + str(path.resolve().parent)))
    key = hashlib.sha256(identity.encode()).hexdigest()
    try:
        marker = json.loads((CLAUDE_CACHE_DIR / (key + ".renewal.json")).read_text())
        if not (isinstance(marker, dict) and isinstance(marker.get("expires_at"), (int, float))
                and marker["expires_at"] > now):
            return None
    except (OSError, ValueError):
        return None
    return _claude_retained_snapshot(selected, directory, key, identity, now)


def _claude_retained_snapshot(selected: dict, directory: Path, key: str, identity: str, now: float,
                              failure: dict | None = None) -> dict:
    """The existing identity-keyed snapshot, read atomically without admitting a request."""
    state = {}
    try:
        candidate = json.loads((Path(directory) / (key + ".json")).read_text())
        if isinstance(candidate, dict) and candidate.get("identity") == identity:
            state = candidate
    except (OSError, ValueError):
        pass
    if failure is not None:
        state["latest"] = failure
    return _claude_cached_snapshot(state, oc_backend.account_summary(selected), now)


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
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Claude OAuth quota reader called by oc_backend._quota_usage and oc_usage.account_usage: real HTTP callers always route through _shared_claude_usage (flock-coalesced 120 s identity cache and 429 backoff); only cache_dir=None or an injected fetch calls _read_claude_usage directly. Passive guard calls pass renew=False.,
# ]
def claude_usage(fetch: Fetch = http_json, creds_path: Path | None = None, now: float | None = None,
                 cli_version: str | None = None, account: dict | None = None, *,
                  cache_dir=_CLAUDE_CACHE_DEFAULT, force: bool = False, renew: bool = False) -> dict:
    """One account's quota, with persistent shared admission for real endpoint callers.

    Injected fetches remain uncached unless cache_dir is supplied (offline fixtures); cache_dir=None
    explicitly disables caching. Failure keeps same-identity last-good windows marked stale, not current.
    ``force`` shortens request TTL only; ``renew`` is the separate deliberate-native-call signal.
    """
    missing_account = {"label": None, "epoch": None, "identity": None}
    try:
        selected = oc_backend.selected_account() if account is None else account
        path = Path(creds_path) if creds_path is not None else oc_backend.credentials_path(selected)
    except Exception as e:  # noqa: BLE001 - a selector failure is a failed reading, never another account's reading
        detail = (str(e) if isinstance(e, oc_backend.SeatError)
                  else f"cannot read the selected Claude account ({type(e).__name__})")
        return {"ok": False, "error": detail, "account": missing_account}
    if cache_dir is _CLAUDE_CACHE_DEFAULT:
        cache_dir = CLAUDE_CACHE_DIR if fetch is http_json else None
    if cache_dir is not None:
        return _shared_claude_usage(fetch, path, time.time() if now is None else now, cli_version,
                                    selected, Path(cache_dir), force, fixed_now=now is not None, renew=renew)
    now = time.time() if now is None else now
    oauth, failure, _ = claude_login(path, selected, now, renew=renew)
    return failure if failure is not None else _read_claude_usage(fetch, path, now, cli_version, selected, _oauth=oauth)


# @beacon[
#   id=oc-usage@claude_extra_usage,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Normalize public subscription usage-credit fields and minor-unit monthly cap headroom; preserve unknown prepaid balance instead of confusing it with the spend limit.,
# ]
def _claude_extra_usage(data: dict) -> dict:
    """Subscription usage credits, in provider minor currency units, not a prepaid balance.

    Keep only known public fields. A null monthly limit can be unlimited; an absent balance
    stays unknown rather than being replaced with the monthly spending allowance.
    """
    raw = data.get("extra_usage")
    raw = raw if isinstance(raw, dict) else {}
    extra = {k: raw.get(k) for k in ("is_enabled", "monthly_limit", "used_credits", "utilization", "currency",
             "decimal_places", "disabled_reason", "user_disabled", "spend_limit_reached", "credits_ever_enabled",
             "daily", "weekly")}
    spend = data.get("spend")
    spend = spend if isinstance(spend, dict) else {}
    limit, used = spend.get("limit"), spend.get("used")
    limit = limit if isinstance(limit, dict) else {}
    used = used if isinstance(used, dict) else {}
    for key, value in (("is_enabled", spend.get("enabled")), ("monthly_limit", limit.get("amount_minor")),
                       ("used_credits", used.get("amount_minor")), ("currency", limit.get("currency") or used.get("currency")),
                       ("decimal_places", limit.get("exponent") if limit else used.get("exponent")),
                       ("disabled_reason", spend.get("disabled_reason"))):
        if extra[key] is None:
            extra[key] = value
    cap, consumed = extra["monthly_limit"], extra["used_credits"]
    numeric = lambda x: type(x) in (int, float) and math.isfinite(x) and x >= 0
    extra["monthly_remaining"] = max(0, cap - consumed) if numeric(cap) and numeric(consumed) else None
    balance = spend.get("balance")
    extra["prepaid_balance"] = ({k: balance.get(k) for k in ("amount_minor", "currency", "exponent")}
                                if isinstance(balance, dict) and numeric(balance.get("amount_minor")) else None)
    return extra


def _claude_five_hour(percent: Any, resets_at: Any) -> dict | None:
    """Project only the reported quota and reset; an empty window is not a reading."""
    if type(percent) not in (int, float) or not 0 <= percent <= 100:
        percent = None
    reset = _epoch(resets_at) if type(resets_at) in (str, int, float) else None
    if reset is None or not math.isfinite(reset):
        resets_at = None
    if percent is None and resets_at is None:
        return None
    return {"label": "five-hour", "kind": "five_hour", "percent": percent, "resets_at": resets_at}


# @beacon[
#   id=oc-usage@read_claude_usage,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Live OAuth GETs for one stored Claude login: GET CLAUDE_USAGE_URL (/api/oauth/usage) for five-hour, weekly, scoped weekly windows and extra_usage spend fields, plus GET CLAUDE_RESETS_URL (?cedar_ember=1&skip_spend=1) for banked resets (skipped on primary 429 or fresh cached _banked).,
# ]
def _read_claude_usage(fetch: Fetch, path: Path, now: float, cli_version: str | None,
                       selected: dict, _banked: dict | None = None, _oauth: dict | None = None) -> dict:
    """Read the stored login's weekly and five-hour windows; a primary 429 stops both GETs."""
    summary = oc_backend.account_summary(selected)
    oauth = _oauth
    if oauth is None:
        oauth, failure, _ = claude_login(path, selected, now)
        if failure is not None:
            return failure
    token = oauth['accessToken']
    headers = {"Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
               "Accept": "application/json", "Content-Type": "application/json"}
    quota_error = None
    try:
        data = _claude_request(fetch, CLAUDE_USAGE_URL, {**headers, "User-Agent": "claude-code/2.1"}, summary)
    except Exception as e:  # noqa: BLE001
        safe_request_error = type(e) is RuntimeError and re.fullmatch(r"request failed \([A-Za-z_][A-Za-z_0-9]*\)", str(e))
        detail = str(e) if isinstance(e, UsageHTTPError) or safe_request_error else type(e).__name__
        quota_error = {"ok": False, "error": f"usage endpoint: {detail}", "account": summary}
        if isinstance(e, UsageHTTPError) and e.status == 429:
            return {**quota_error, "rate_limited": True, "retry_after": e.retry_after,
                    **copy.deepcopy(_banked or {})}
    banked = copy.deepcopy(_banked)
    if banked is None:
        try:  # banked resets: skip_spend omits the spend ledger; the native CLI's agent is required
            resets, resets_error = _claude_resets(_claude_request(fetch, CLAUDE_RESETS_URL, {
                **headers, "User-Agent": f"claude-cli/{cli_version or claude_cli_version()} (external, cli)"}, summary), now)
        except Exception as e:  # noqa: BLE001
            resets, resets_error = None, f"read failed ({e if isinstance(e, UsageHTTPError) else type(e).__name__})"
            if isinstance(e, UsageHTTPError) and e.status == 429:
                banked = {"reset_credits_rate_limited": True, "reset_credits_retry_after": e.retry_after}
        banked = {**(banked or {}), "reset_credits": resets,
                  **({"reset_credits_error": resets_error} if resets_error else {})}
    if quota_error is not None:
        return {**quota_error, **banked}
    if not isinstance(data, dict):
        return {"ok": False, "error": "usage endpoint returned no quota object", "account": summary, **banked}
    windows = []
    short = None
    shares = {s.get("limit_index"): s for s in data.get("weekly_scoped_shares") or [] if isinstance(s, dict)}
    for i, lim in enumerate(data.get("limits") or []):
        if not isinstance(lim, dict):
            continue
        kind = lim.get("kind")
        if kind == "five_hour":
            candidate = _claude_five_hour(lim.get("percent"), lim.get("resets_at"))
            if candidate and (short is None or short["percent"] is None):
                short = candidate
            continue
        if kind == "weekly_all":
            label = "weekly"
            row = {"label": label, "kind": kind, "percent": lim.get("percent"), "resets_at": lim.get("resets_at")}
        elif kind == "weekly_scoped":
            raw_scope = lim.get("scope")
            if raw_scope is not None and not isinstance(raw_scope, dict):
                return {"ok": False, "error": "usage endpoint returned malformed quota object", "account": summary, **banked}
            scope = raw_scope or {}
            raw_model = scope.get("model")
            if raw_model is not None and not isinstance(raw_model, dict):
                return {"ok": False, "error": "usage endpoint returned malformed quota object", "account": summary, **banked}
            model_obj = raw_model or {}
            model = model_obj.get("display_name") or (scope.get("surface") or "scoped")
            model_id = model_obj.get("id") or model_obj.get("name")
            label = f"{model} weekly"
            row = {"label": label, "kind": kind, "scope": "model", "model": model,
                   **({"model_id": model_id} if model_id else {}),
                   "percent": lim.get("percent"), "resets_at": lim.get("resets_at")}
        else:
            label = str(kind or "?")
            row = {"label": label, "kind": kind, "percent": lim.get("percent"), "resets_at": lim.get("resets_at")}
        share = shares.get(i)
        if kind == "weekly_scoped" and share:
            row["allowance_percent_of_weekly"] = share.get("allowance_percent_of_weekly")
            row["used_percent_of_weekly"] = share.get("used_percent_of_weekly")
        windows.append(row)
    if not any(w["kind"] in ("weekly_all", "seven_day") for w in windows):
        # A named account window can also sit next to model-scoped limits.
        week = data.get("seven_day")
        if isinstance(week, dict):
            windows.append({"label": "weekly", "kind": "seven_day", "percent": week.get("utilization"),
                            "resets_at": week.get("resets_at")})
    # The named short window can sit beside weekly limits. Prefer an existing listed measurement
    # and never combine a percentage from one representation with a reset from the other.
    named_short = data.get("five_hour")
    if isinstance(named_short, dict) and (short is None or short["percent"] is None):
        candidate = _claude_five_hour(named_short.get("utilization"), named_short.get("resets_at"))
        if candidate and (short is None or candidate["percent"] is not None):
            short = candidate
    if short is not None:
        windows.append(short)
    from allocator_providers import is_opus_scoped_window
    opus_scoped = any(is_opus_scoped_window(w) for w in windows)
    if not windows:
        return {"ok": False, "error": "usage endpoint returned no quota windows", "account": summary, **banked}
    extra = _claude_extra_usage(data)
    return {"ok": True, "plan": oauth.get("rateLimitTier") or oauth.get("subscriptionType"), "windows": windows,
            "opus_separate": bool(data.get("seven_day_opus")) or opus_scoped,
            "extra_usage_enabled": extra.get("is_enabled") is True, "extra_usage": extra, "account": summary,
            **banked}


def _claude_host_rows():
    """The host's quota rows for every login: oc_backend.quota_rows, the one row source (the host's quota question),
    record-shaped, so quota_snapshot, _annual_quota_snapshot and annual_meter_binding answer as on every record."""
    host = oc_backend.connect(require_seats=False, wait=False)
    return oc_backend.quota_rows(host)


# @beacon[
#   id=oc-usage@ClaudeMeterRead,
#   slice_labels=opc-claude-seats,opc-allocator,
#   kind=ast,
#   comment=Share one command's monthly health and lazily read the host's quota rows once (oc_backend.quota_rows for every login, record-shaped; never an inventory). An unreachable host is no annual evidence and is distinct from a reachable host with no legacy frame. Observer bindings use the exact enrolled revision and no process probe.,
# ]
class ClaudeMeterRead:
    """One command's monthly health and the host's quota rows, retaining host unavailability for legacy output."""

    def __init__(self, rows: list[dict] | None = None, now: float | None = None):
        self._rows = rows
        self._host_unavailable = False
        self._logins = None
        self._monthly_accounts = {}
        self.now = now

    def logins(self):
        if self._logins is None:
            from claude_headless.accounts import login_rows

            try:
                rows = login_rows(now=self.now)
            except Exception:  # failure to read a monthly warning does not suppress annual evidence
                rows = []
            self._logins = {row["label"]: row["login"] for row in rows}
            # A named login may no longer resolve for a GET. A retained number can still be
            # bound by the native folder's known account identity, not by its label alone.
            self._monthly_accounts = {row["label"]: row for row in rows if row.get("email") and row.get("identity")
                                      and (row["auth"].get("email") or row["email"]).casefold() == row["email"].casefold()}
        return self._logins

    def retained_account(self, label):
        self.logins()
        return self._monthly_accounts.get(label)

    def rows(self):
        if self._rows is None:
            try:
                self._rows = _claude_host_rows()
            except Exception:  # an absent host is no evidence, never a reason to launch a probe
                self._rows = []
                self._host_unavailable = True
        return self._rows

    def binding(self, label):
        return oc_backend.annual_meter_binding(label, self.rows)


def claude_frame_line(rows: list[dict] | None = None, account: dict | None = None,
                      now: float | None = None) -> str | None:
    """Fallback: the host's newest native rate-limit frame for the account named (default: the SELECTED one; an
    explicit read names any enrolled account), or None when the host is unreachable. Frames of any other account are
    never printed as the current quota. The rows are the host's quota rows (oc_backend.quota_rows), never a list."""
    try:
        from oc_backend import quota_line, quota_snapshot
        if rows is None:
            rows = _claude_host_rows()
        return quota_line(quota_snapshot(rows, now, account=account))
    except Exception:  # noqa: BLE001
        return None


def current_claude_week(reading: dict) -> dict | None:
    """One validated current account-wide weekly pair, not a scoped or paid window."""
    if reading.get("ok") is not True or reading.get("stale"):
        return None
    return next((w for w in reading.get("windows") or [] if w.get("kind") in ("weekly_all", "seven_day")
                 and type(w.get("percent")) in (int, float) and 0 <= w["percent"] <= 100
                 and _epoch(w.get("resets_at")) is not None), None)


def claude_observation_current(at, now) -> bool:
    return type(at) in (int, float) and 0 < at <= now and now - at < CLAUDE_TTL


def _current_claude_windows(reading: dict, now: float) -> dict:
    """Apply the existing observation clock; do not restamp or infer figures after reset."""
    at = reading.get("observed_at")
    age = now - at if type(at) in (int, float) and 0 < at <= now else None
    if age is not None:
        reading = {**reading, "age_seconds": age}
    if not claude_observation_current(at, now):
        return {**reading, "stale": True} if reading.get("ok") or reading.get("stale") else reading
    windows = []
    for w in reading.get("windows") or []:
        percent = w.get("percent")
        reset = _epoch(w.get("resets_at"))
        if (type(percent) not in (int, float) or not 0 <= percent <= 100
                or (reset is not None and (not math.isfinite(reset) or reset <= now))):
            w = {**w, "percent": None}
        windows.append(w)
    return {**reading, "windows": windows} if "windows" in reading else reading


def _monthly_history(reading: dict, now: float) -> dict:
    """Keep the monthly-only fields apart from native clocks and admission inputs."""
    detail = {k: copy.deepcopy(reading[k]) for k in
              ("account", "plan", "observed_at", "age_seconds", "error", "needs_login", "retry_at", "rate_limited",
               "reset_credits_observed_at", "reset_credits_age_seconds", "reset_credits_retry_at", "reset_credits_error")
              if k in reading}
    for observed, age in (("observed_at", "age_seconds"), ("reset_credits_observed_at", "reset_credits_age_seconds")):
        at = detail.get(observed)
        if type(at) in (int, float) and 0 < at <= now:
            detail[age] = now - at
    windows = [w for w in reading.get("windows") or [] if w.get("kind") == "weekly_scoped"]
    extra, credits = reading.get("extra_usage"), reading.get("reset_credits")
    retained = bool(windows or (isinstance(extra, dict) and any(v is not None for v in extra.values()))
                    or isinstance(credits, list))
    return {**detail, "source": "api/oauth/usage · Claude Code login",
            "status": "stale" if retained else "unknown", "stale": retained, "windows": copy.deepcopy(windows),
            "extra_usage": copy.deepcopy(extra), "reset_credits": copy.deepcopy(credits),
            "reset_credits_stale": isinstance(credits, list)}


def _with_annual_meter(monthly: dict, binding: dict, rows: list[dict], now: float) -> dict:
    """Choose one current core source. Native overage and monthly details keep their own clocks."""
    snap = oc_backend.quota_snapshot(rows, now, account=monthly["account"], credential_binding=binding)
    current = _current_claude_windows(monthly, now)
    native = {"observed_at": snap["as_of"], "age_seconds": snap["age_seconds"], "stale": snap["stale"],
              "execution_id": snap["source"], "generation": snap["generation"], "cursor": snap["cursor"],
              "status": snap["status"], "type": snap["type"], "resets_at": snap["resets_at"],
              "exhausted": snap["exhausted"]}
    common = {"credential_binding": snap["credential_binding"], "native_quota": native,
              "native_overage": snap["native_overage"]}
    if current.get("ok") and not current.get("stale") and any(
            w.get("percent") is not None for w in current.get("windows") or []):
        return {**current, **common}
    windows = [{"label": label, "kind": kind, "percent": 100 * w["utilization"] if w["utilization"] is not None else None,
                "resets_at": w["resets_at"]}
               for kind, label in (("seven_day", "weekly"), ("five_hour", "five-hour"))
               if (w := snap["windows"].get(kind))]
    ok = any(w["percent"] is not None for w in windows)
    # A fallback row is not a fresh monthly reading with new amounts. Keep the compatibility
    # keys, but never leave stale dollars or a scoped window in the current allocator inputs.
    return {"ok": ok, "status": "ok" if ok else "unavailable", "source": CLAUDE_ANNUAL_SOURCE,
            "account": monthly["account"], "windows": windows, "observed_at": snap["as_of"],
            "age_seconds": snap["age_seconds"], "stale": snap["stale"] or (
                not ok and any(w["reset_passed"] for w in snap["windows"].values())),
            "error": None if ok else "no current account-wide annual quota reading",
            "needs_login": monthly.get("needs_login"), "login": monthly.get("login"),
            "plan": None, "opus_separate": None, "extra_usage": None,
            "extra_usage_enabled": None, "reset_credits": None,
            "monthly": _monthly_history(monthly, now), **common}


# @beacon[
#   id=oc-usage@account_usage,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=Read one named or selected Claude account through the existing stored meter with the supplied transport. Match annual fallback evidence exactly and retain monthly history and sign-in state. Preserve a null legacy frame line when the shared host read fails.,
# ]
def account_usage(label: str | None, fetch: Fetch = http_json, now: float | None = None,
                  cli_version: str | None = None, rows: list[dict] | None = None, *,
                  force: bool = False, renew: bool = False,
                  return_account: bool = False, meter: ClaudeMeterRead | None = None,
                  credential_binding: dict | None = None, stored_only: bool = False
                  ) -> tuple[dict, str | None] | tuple[dict, str | None, dict | None]:
    """(reading, frame_line) for one selected or named Claude account.

    With no label read the existing selected folder; a named read never moves the selector. Forward
    the supplied transport intact so the stored reader owns both cache admission and the request. A guard
    supplies the exact ticket or process binding; observers use the named enrollment and actual host rows.
    The existing renewal worker reads the stored lane only so a fallback cannot misreport its outcome.
    A failed host read has no legacy frame line; a reachable host may report that it has no frame.
    ``return_account`` is additive for the all-account census: return a third item, the resolved account or None."""
    meter = meter or ClaudeMeterRead(rows=rows, now=now)
    account, reading = None, None
    try:
        account = oc_backend.selected_account() if label is None else oc_backend.account_for_label(label)
    except oc_backend.SeatError as e:
        from claude_headless.errors import NATIVE_LOGIN_MISSING
        if e.code == NATIVE_LOGIN_MISSING:
            reading = {'ok': False, 'needs_login': True, 'local_auth_error': True, 'not_enrolled': True,
                       'error': f'Claude account {label} needs login: no usable enrolled native login'}
        else:
            reading = {"ok": False, "error": str(e)}
    if label is None and account is not None:
        label = account.get("label")
    marked = oc_backend.account_summary(account or {"label": label})
    binding = (None if stored_only or not label else
               (credential_binding if oc_backend._is_annual(credential_binding) else None)
               if credential_binding is not None else meter.binding(label))
    # Only the annual route needs health before the monthly read. Legacy census and
    # the subscription path still attach their independent warning from the same observation.
    login = meter.logins().get(label) if binding is not None else None
    lapsed = login and login.get("state") in ("signed_out", "expired")
    if lapsed and not renew:
        retained = meter.retained_account(label)
        failure = {"ok": False, "needs_login": True, "local_auth_error": True,
                   "error": f"Claude account {label} needs login"}
        # The routing stamp is not proof that this folder still holds the monthly identity.
        bound = retained if account is None else account
        identity = (bound or {}).get("identity")
        before = time.time() if now is None else now
        reading = (_claude_retained_snapshot(bound, CLAUDE_CACHE_DIR, hashlib.sha256(identity.encode()).hexdigest(),
                                             identity, before, failure) if identity else failure)
    elif reading is None:
        before = time.time() if now is None else now
        if fetch is http_json and not renew:
            try:
                reading = _claude_renewal_cached_snapshot(account, oc_backend.credentials_path(account), CLAUDE_CACHE_DIR, before)
            except Exception:
                pass
        if reading is None:
            try:
                reading = claude_usage(fetch=fetch, now=now, cli_version=cli_version, account=account,
                                       force=force, renew=renew)
            except Exception as error:
                reading = {"ok": False, "error": f"Claude account {label} meter unavailable ({type(error).__name__})"}
    reading = {"account": marked, **reading}
    frame = None
    if binding is not None:
        if reading["account"].get("label") != label:
            reading = {"ok": False, "account": marked, "error": "stored meter did not match the named account"}
        records = meter.rows()
        observed = time.time() if now is None else now
        reading = _with_annual_meter({**reading, "login": login}, binding, records, observed)
        # An earlier pane should not mistake an annual frame string for a monthly one.
    elif not reading.get("ok") and account is not None and not stored_only:
        records = meter.rows()
        if not meter._host_unavailable:
            frame = claude_frame_line(rows=records, account=account, now=now)
    return (reading, frame, account) if return_account else (reading, frame)


# @beacon[
#   id=oc-usage@trigger_claude_renewal,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=Start the existing detached native refresh for a due monthly login, never for an annual fallback. Per-identity claims and provider backoff remain; no model turn, selection or output of private native diagnostics.,
# ]
def trigger_claude_renewal(account: dict, reading: dict, now: float | None = None,
                           spawn=None) -> dict | None:
    """Claim one detached ``oc_usage.py --account LABEL --refresh --json`` for a due login.

    The claim is independent of the reading's freshness because a valid token can be inside its five-minute
    renewal window. The marker outlives the caller and expires after the whole native-plus-read worst case, so a
    dead worker cannot suppress later attempts forever. No exception text or credential enters the marker.
    The default ``spawn`` is the meter wake's detached start (``oc_usage_wake``), which survives a systemd caller."""
    if reading.get("monthly") is not None:
        return None  # annual fallback never schedules a native monthly renewal
    if spawn is None:
        import oc_usage_wake
        spawn = oc_usage_wake._SPAWN
    now = time.time() if now is None else now
    retry_at = reading.get("retry_at")
    if isinstance(retry_at, (int, float)) and retry_at > now:
        return None  # the shared provider backoff also suppresses deliberate native renewal
    try:
        path = oc_backend.credentials_path(account)
        oauth = json.loads(path.read_text())["claudeAiOauth"]
        expires = oauth.get("expiresAt")
        due = isinstance(expires, (int, float)) and expires / 1000 <= now + 300
        if not due or not isinstance(oauth.get("refreshToken"), str) or not oauth["refreshToken"].strip():
            return None
        identity = str(account.get("identity") or ("folder:" + str(path.resolve().parent)))
        key = hashlib.sha256(identity.encode()).hexdigest()
        label = account.get("label") or "default"
    except Exception:
        return None  # the ordinary reading already reports missing/unusable local auth without diagnostics

    directory = CLAUDE_CACHE_DIR
    marker = directory / (key + ".renewal.json")
    lock_path = directory / (key + ".renewal.lock")
    owner = None
    try:
        import fcntl
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # Another caller is claiming or finishing the same account; never wait for its renewal.
                return {"status": "in_flight", "retry_at": now + CLAUDE_RENEWAL_RETRY}
            try:
                try:
                    current = json.loads(marker.read_text())
                    if (isinstance(current, dict) and isinstance(current.get("expires_at"), (int, float))
                            and current["expires_at"] > now):
                        retry = current.get("retry_at")
                        if not isinstance(retry, (int, float)) or retry <= now:
                            retry = current["expires_at"]
                        if current.get("status") == "failed":
                            return {"status": "cooldown", "retry_at": retry,
                                    "error": current.get("error") or "Claude login renewal failed recently"}
                        return {"status": "in_flight", "retry_at": retry}
                except (OSError, ValueError):
                    pass
                owner = uuid.uuid4().hex
                claim = {"schemaVersion": 1, "owner": owner, "label": label,
                         "started_at": now, "expires_at": now + CLAUDE_RENEWAL_TTL,
                         "retry_at": now + CLAUDE_RENEWAL_RETRY}
                _atomic_private(marker, (json.dumps(claim) + "\n").encode())
                env = os.environ.copy()
                env.update(OC_USAGE_RENEWAL_WORKER=owner, OC_USAGE_RENEWAL_CACHE_KEY=key)
                spawn([sys.executable, str(Path(__file__).resolve()), "--account", label, "--refresh", "--json"],
                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      env=env, cwd=str(Path(__file__).resolve().parent), start_new_session=True, close_fds=True)
                return {"status": "started", "retry_at": claim["retry_at"]}
            except Exception as error:
                detail = "could not start background Claude renewal (" + type(error).__name__ + ")"
                if owner is not None:
                    try:
                        current = json.loads(marker.read_text())
                        if isinstance(current, dict) and current.get("owner") == owner:
                            return _record_claude_renewal_failure_claim(marker, owner, label, now, detail)
                    except (OSError, ValueError):
                        pass
                return {"status": "failed", "retry_at": None, "error": detail}
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    except Exception as error:
        return {"status": "failed", "retry_at": None,
                "error": "could not claim background Claude renewal (" + type(error).__name__ + ")"}


def _record_claude_renewal_failure_claim(marker: Path, owner: str, label: str, now: float, error: str) -> dict:
    """Keep a short, secret-free failure marker so every caller does not launch another native renewal."""
    detail = str(error or "Claude login renewal failed").replace("\r", " ").replace("\n", " ").strip()
    retry_at = now + CLAUDE_RENEWAL_RETRY
    claim = {"schemaVersion": 1, "owner": owner, "label": label, "status": "failed",
             "started_at": now, "expires_at": retry_at, "retry_at": retry_at, "error": detail}
    _atomic_private(marker, (json.dumps(claim) + "\n").encode())
    return {"status": "failed", "retry_at": retry_at, "error": detail}


def _record_claude_renewal_failure(key: str, owner: str, reading: dict, now: float | None = None) -> dict | None:
    """The detached worker records only a genuine local-auth/native-renewal failure, not a quota HTTP failure."""
    if not re.fullmatch(r"[0-9a-f]{64}", key or "") or not owner:
        return None
    if not (reading.get("needs_login") or reading.get("local_auth_error")):
        return None
    now = time.time() if now is None else now
    marker = CLAUDE_CACHE_DIR / (key + ".renewal.json")
    lock_path = CLAUDE_CACHE_DIR / (key + ".renewal.lock")
    label = (reading.get("account") or {}).get("label") or "default"
    error = reading.get("error") or "Claude login renewal failed; run a deliberate --refresh to see the account error"
    try:
        import fcntl
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            try:
                current = json.loads(marker.read_text())
                if not isinstance(current, dict) or current.get("owner") != owner:
                    return None
                return _record_claude_renewal_failure_claim(marker, owner, label, now, error)
            except (OSError, ValueError):
                return None
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    except Exception:
        return None


def _clear_claude_renewal(key: str, owner: str) -> None:
    """Finish only this worker's own live claim; its short failure cooldown and a crashed worker's marker remain."""
    if not re.fullmatch(r"[0-9a-f]{64}", key or "") or not owner:
        return
    marker = CLAUDE_CACHE_DIR / (key + ".renewal.json")
    lock_path = CLAUDE_CACHE_DIR / (key + ".renewal.lock")
    try:
        import fcntl
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            try:
                current = json.loads(marker.read_text())
                if isinstance(current, dict) and current.get("owner") == owner and current.get("status") != "failed":
                    marker.unlink()
            except (OSError, ValueError):
                pass
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    except Exception:
        pass


def _apply_claude_renewal(account, reading, now=None):
    """Project the existing monthly renewal claim; the annual fallback never enters it."""
    if account is None or reading.get("monthly") is not None:
        return None
    renewal = trigger_claude_renewal(account, reading, now=now)
    if renewal and renewal.get("status") in {"started", "in_flight"}:
        reading.update(refresh_triggered=True, retry_at=renewal["retry_at"])
        if not reading.get("windows"):
            reading.update(status="refresh_triggered", error=CLAUDE_RENEWAL_MESSAGE, message=CLAUDE_RENEWAL_MESSAGE)
        else:
            reading["note"] = "Claude login renewal is in flight."
    elif renewal and renewal.get("status") in {"failed", "cooldown"}:
        error = renewal.get("error") or "Claude login renewal failed recently"
        if renewal.get("retry_at") is not None:
            reading["retry_at"] = renewal["retry_at"]
        reading.update(renewal_error=error, note=error)
        reading.pop("refresh_triggered", None)
        if not (reading.get("ok") and not reading.get("stale")):
            if reading.get("stale") or reading.get("windows"):
                reading.update(stale=True, status="stale")
            else:
                reading.update(status="auth_needed", needs_login=True, local_auth_error=True, error=error)
    return renewal


def _claude_status(reading, now):
    if reading.get("monthly") is not None:  # Monthly sign-in is a separate fact, not meter admission.
        return "ok" if reading.get("ok") else "stale" if reading.get("stale") else "unavailable"
    retry_at = reading.get("retry_at")
    return ("refresh_triggered" if reading.get("refresh_triggered") else
            "auth_needed" if reading.get("needs_login") else
            "rate_limited" if reading.get("rate_limited") or
            (isinstance(retry_at, (int, float)) and retry_at > now) else
            "ok" if reading.get("ok") and not reading.get("stale") else
            "stale" if reading.get("stale") else "unavailable")


# @beacon[
#   id=oc-usage@claude_account_census,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Read each enrolled label through the same monthly-first meter and attach its independent sign-in warning. Reuse the primary and one batch of host rows; only the existing monthly lane can claim a detached renewal.,
# ]
def claude_account_census(primary_reading: dict, primary_frame: str | None = None,
                          primary_label: str | None = None, read_options: dict | None = None,
                          allow_renewal: bool = True, skip_renewal_label: str | None = None,
                          now: float | None = None, meter: ClaudeMeterRead | None = None) -> list[dict]:
    """The CLI's all-Claude-account view; the existing selected/named ``claude`` reading stays untouched.

    ``read_options`` may contain ``force`` but ``renew`` is deliberately stripped: only the primary legacy read may
    be synchronous. Every other due account is renewed through ``trigger_claude_renewal`` instead."""
    from claude_headless import accounts as native_accounts
    meter = meter or ClaudeMeterRead(now=now)
    statuses = meter.logins()
    labels = [label for label in native_accounts.account_labels() if isinstance(label, str) and label]
    try:
        selected = oc_backend.selected_account()
    except Exception:
        selected = {}
    selected_label = selected.get("label")
    primary_account = primary_reading.get("account") if isinstance(primary_reading.get("account"), dict) else {}
    primary_label = primary_label or primary_account.get("label") or selected_label
    options = dict(read_options or {})
    options.pop("renew", None)
    rows = []
    for label in labels:
        account = None
        frame = None
        try:
            if label == primary_label and primary_account.get("label") == label:
                reading = primary_reading
                frame = primary_frame
                if allow_renewal and label != skip_renewal_label and reading.get("monthly") is None:
                    try:
                        account = selected if selected_label == label else oc_backend.account_for_label(label)
                    except Exception:
                        account = None
            else:
                reading, frame, account = account_usage(label, return_account=True, meter=meter, now=meter.now, **options)
        except Exception as error:
            reading = {"ok": False, "error": f"Claude account {label} reading unavailable ({type(error).__name__})",
                       "account": {"label": label, "epoch": None, "identity": None}}
        projected = copy.deepcopy(reading)
        as_of = time.time() if now is None else now
        projected["login"] = statuses.get(label) or native_accounts.login_health({"label": label}, {}, now=as_of)
        renewal = _apply_claude_renewal(account, projected, now=as_of) if allow_renewal and label != skip_renewal_label else None
        row = {"label": label, "selected": label == selected_label if selected_label else False,
               "status": _claude_status(projected, as_of), "retry_at": projected.get("retry_at"), "reading": projected,
               "frame_line": frame}
        if renewal and renewal.get("status") in {"started", "in_flight", "failed", "cooldown"}:
            row.update(renewal=renewal, message=projected.get("renewal_error") or CLAUDE_RENEWAL_MESSAGE)
        rows.append(row)
    return rows


# ------------------------------------------------------------------------------------ ChatGPT plan

def _window(w: Any, now: float) -> dict | None:
    if not isinstance(w, dict):
        return None
    secs = w.get("limit_window_seconds")
    kind = "weekly" if secs == 604800 else "rolling_5h" if secs == 18000 else "period"
    label = ("weekly" if secs == 604800 else "five-hour" if secs == 18000 else
             f"{round(secs / 3600)}-hour" if isinstance(secs, (int, float)) else "window")
    reset = w.get("reset_at")
    if reset is None and isinstance(w.get("reset_after_seconds"), (int, float)):
        reset = now + w["reset_after_seconds"]
    out = {"label": label, "kind": kind, "scope": "account", "percent": w.get("used_percent"), "resets_at": reset}
    if isinstance(secs, (int, float)) and not isinstance(secs, bool) and secs > 0:
        out["seconds"] = int(secs)
    return out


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
                    windows.append({**w, "label": f"{name} {w['label']}", "scope": "model", "model": name})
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


def _cached_chatgpt(cache_path: Path | None, now: float, error: str, account_key: str | None,
                    cache_tag: str | None = None) -> dict:
    result = {"error": error}
    if cache_path is None:
        return {"ok": False, **result}
    try:
        saved = json.loads(cache_path.read_text())
        if cache_tag is not None and saved.get("cache_tag") != cache_tag:
            return {"ok": False, **result,
                    "notes": ["last reading belongs to a different configured ChatGPT account; not shown"]}
        if account_key and saved.get("account_key") != account_key:
            return {"ok": False, **result, "notes": ["last reading belongs to a different Codex account; not shown"]}
        age = now - saved["observed_at"]
        if age < 0 or not isinstance(saved.get("windows"), list) or not saved["windows"]:
            return {"ok": False, **result}
        return {**saved, "ok": False, **result, "stale": True, "age_seconds": age,
                "notes": ["historical ChatGPT-account reading only; NOT current quota or a verified provider identity"]}
    except Exception:
        return {"ok": False, **result}


# @beacon[
#   id=oc-usage@chatgpt_usage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reads wham quota with one account's auto-renewed Codex credentials (its own auth path, so its own refresh lock/journal/backup/recovery); retries one 401 after renewal and falls back only to an explicitly stale reading bound to the same configured account (cache_tag) and Codex account (account_key); also lists banked weekly resets (soonest expiry first) from wham/rate-limit-reset-credits, quietly omitted on failure; never prints credentials.,
# ]
def chatgpt_usage(fetch: Fetch = http_json, auth_path: Path = CODEX_AUTH, now: float | None = None,
                  cache_path: Path | None = CHATGPT_CACHE, force_refresh: bool = False,
                  refresh=refresh_codex_token, cache_tag: str | None = None) -> dict:
    """Fresh endpoint reading or an explicitly stale last-good snapshot, never stale quota presented as live.

    `auth_path`/`cache_path` name ONE account's login and its private cache; `cache_tag` (a configured account's
    binding identity) refuses a cache written for another binding, so no account ever shows another's stale reading."""
    now = time.time() if now is None else now
    account_key = None
    notes = []
    try:
        # Identify the cache account even when renewal fails. Never emit the account ID itself.
        try:
            before = json.loads(auth_path.read_text())
        except Exception:
            raise CodexAuthError("no usable Codex ChatGPT login; run `codex login`") from None
        account = (before.get("tokens") or {}).get("account_id")
        if account:
            account_key = hashlib.sha256(account.encode()).hexdigest()
        auth, notes, renewal_attempted = codex_login(auth_path, now, force_refresh, refresh)
        tokens = auth["tokens"]
        account = tokens.get("account_id")
        if not account:
            raise CodexAuthError("Codex login has no account ID; run `codex login`")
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
        if cache_tag is not None:
            reading["cache_tag"] = cache_tag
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
        error = str(e) if isinstance(e, (RuntimeError, UsageHTTPError)) else f"usage unavailable ({type(e).__name__}); check Codex login/network"
        reading = _cached_chatgpt(cache_path, now, error, account_key, cache_tag)
        if isinstance(e, CodexAuthError):
            if e.needs_login:
                reading["needs_login"] = True
            if e.code:
                reading["error_code"] = e.code
            if e.status is not None:
                reading["http_status"] = e.status
        elif isinstance(e, UsageHTTPError):
            reading["http_status"] = e.status
            if e.code:
                reading["error_code"] = e.code
        reading["notes"] = notes + reading.get("notes", [])
        return reading


# @beacon[
#   id=oc-usage@chatgpt_account_usage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One ChatGPT reading with its provenance: `--provider chatgpt --account ‹label›` resolves that exact registry entry (its own CODEX_HOME/auth.json, cache, lock/journal), while no label resolves the entry OpenCode is actually using (registry configured) or the legacy default login marked NOT verified (no registry); every success/stale/failure carries `account` with configured label, credential ID and a tri-state active flag — missing/unmapped/unreadable is explicit UNKNOWN, never another account's quota.,
# ]
def chatgpt_account_usage(label: str | None = None, fetch: Fetch = http_json, now: float | None = None,
                          force_refresh: bool = False, refresh=refresh_codex_token,
                          get: Callable[..., Any] | None = None) -> dict:
    """One ChatGPT account's quota, stamped with its configured identity and OpenCode's live active state.

    `label` names a configured account explicitly. With no label, a registry resolves which account OpenCode is
    actually using; with no registry the existing default Codex login is read and marked unverified. A missing,
    unmapped or unreadable active state is explicit UNKNOWN (active: None), never a guess at another account."""
    now = time.time() if now is None else now
    try:
        registry = chatgpt_accounts.load_registry()
    except chatgpt_accounts.RegistryError as e:
        return {"ok": False, "error": str(e), "error_kind": "registry_invalid",
                "account": chatgpt_accounts.account_stamp(detail=str(e), quota_state="invalid")}
    if label is not None:
        try:
            account = chatgpt_accounts.lookup_account(registry, label)
        except chatgpt_accounts.RegistryError as e:
            return {"ok": False, "error": str(e), "unenrolled": True,
                    "account": chatgpt_accounts.account_stamp(detail=str(e))}
        active = chatgpt_accounts.opencode_active(get)
        reading = chatgpt_usage(fetch=fetch, auth_path=account.auth_path, now=now, cache_path=account.cache_path,
                                force_refresh=force_refresh, refresh=refresh, cache_tag=account.cache_tag)
        reading["account"] = chatgpt_accounts.account_stamp(account, active, registry)
        return reading
    if registry is None:
        detail = ("no ChatGPT account registry; reading the default Codex login; OpenCode's active account "
                  "is NOT verified")
        reading = chatgpt_usage(fetch=fetch, auth_path=CODEX_AUTH, now=now, cache_path=CHATGPT_CACHE,
                                force_refresh=force_refresh, refresh=refresh)
        reading["account"] = chatgpt_accounts.account_stamp(detail=detail, binding="default Codex login; UNVERIFIED",
                                                            quota_state="unverified")
        return reading
    active = chatgpt_accounts.opencode_active(get)
    bound = chatgpt_accounts.active_binding(registry, active)
    if bound["label"] is None:
        if bound["known"] and bound["credential_id"]:
            reason = (f"OpenCode's active OpenAI credential {bound['credential_id']} is not bound to a configured label")
        else:
            reason = str(bound.get("detail") or "OpenCode's active OpenAI account is unknown")
        error = (f"cannot tell which configured ChatGPT account OpenCode is using: {reason}; not reading any "
                 "configured account (run `oc.sh usage --provider chatgpt --list-accounts`)")
        return {"ok": False, "error": error,
                "account": chatgpt_accounts.account_stamp(active=active, registry=registry, detail=reason)}
    account = registry[bound["label"]]
    reading = chatgpt_usage(fetch=fetch, auth_path=account.auth_path, now=now, cache_path=account.cache_path,
                            force_refresh=force_refresh, refresh=refresh, cache_tag=account.cache_tag)
    reading["account"] = chatgpt_accounts.account_stamp(account, active, registry)
    reading["account"]["selected_by"] = "opencode-active"
    return reading


# ------------------------------------------------------------------------------------ output

def _pct(v: Any) -> str:
    return f"{v:g}%" if isinstance(v, (int, float)) else "?"


def _as_of(reading: dict) -> str:
    at = reading.get("observed_at")
    if not isinstance(at, (int, float)):
        return "as of unknown"
    age = reading.get("age_seconds")
    if type(age) not in (int, float):
        return f"as of {when(at)} (age unknown)"
    age = max(0, age)
    age_text = f"{age:.0f}s" if age < 60 else f"{age / 60:.0f}m" if age < 3600 else f"{age / 3600:.1f}h"
    return f"as of {datetime.fromtimestamp(at).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')} ({age_text} old)"


CLEARS = {"seven_day": "weekly"}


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


def _chatgpt_account_lines(reading: dict) -> list[str]:
    """Which configured account this reading belongs to, and whether OpenCode is actually on it."""
    account = reading.get("account")
    if not isinstance(account, dict):
        return ["   account: Codex login (no account record)"]
    label = account.get("label")
    if not label:
        return ["   account: default Codex login (unregistered) — "
                + str(account.get("detail") or "OpenCode's active account is NOT verified")]
    credential = account.get("opencode_credential_id")
    lines = [f"   account: {label} — configured binding to "
             + (f"OpenCode credential {credential}" if credential else "no OpenCode credential id")]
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


def render_chatgpt(chatgpt: dict) -> list[str]:
    """The ChatGPT block for one reading, its account stamp included."""
    lines = []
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
        lines.extend(_chatgpt_account_lines(chatgpt))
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
        if isinstance(chatgpt.get("account"), dict) and chatgpt["account"].get("label"):
            lines.extend(_chatgpt_account_lines(chatgpt))
    for note in chatgpt.get("notes", []):
        lines.append(f"   note: {note}")
    return lines


def render_chatgpt_accounts(data: dict) -> list[str]:
    """`--list-accounts` lines: configured entries and OpenCode's live active account; no quota was read."""
    lines = []
    where = data.get("registry") or "?"
    if not data.get("configured"):
        lines.append(f"💬 ChatGPT accounts: no registry at {where}; create one entry per native Codex login")
    else:
        lines.append(f"💬 ChatGPT accounts — {where}")
        rows = data.get("accounts") or []
        if not rows:
            lines.append("   (no accounts configured)")
        for row in rows:
            state = ("ACTIVE in OpenCode" if row.get("active") is True
                     else "not active" if row.get("active") is False else "active state UNKNOWN")
            lines.append(f"   {row.get('label')}  codex_home {row.get('codex_home') or '?'}  "
                         f"{row.get('opencode_credential_id') or 'no opencode_credential_id'}  "
                         f"{'auth.json present' if row.get('auth_present') else 'NO auth.json'}  {state}")
    active = data.get("active") if isinstance(data.get("active"), dict) else {}
    if active.get("known") and active.get("credential_id"):
        if active.get("label"):
            text = (f"OpenCode active OpenAI account: {active['label']} (credential {active['credential_id']}"
                    + (f", OpenCode label {active['credential_label']!r}" if active.get("credential_label") else "") + ")")
        else:
            text = (f"OpenCode active OpenAI credential {active['credential_id']}"
                    + (f" ({active['credential_label']!r})" if active.get("credential_label") else "")
                    + " is not bound to a configured label")
        lines.append(text)
    else:
        lines.append(f"OpenCode active OpenAI account: UNKNOWN — {active.get('detail') or 'unreadable'}")
    return lines


def render(claude: dict, chatgpt: dict | None, frame_line: str | None = None,
           api_readings: dict[str, dict] | None = None) -> list[str]:
    """Show Claude windows, native overage and monthly detail under their own clocks."""
    lines = []
    if claude is not None:
        monthly = claude.get("monthly")
        if claude.get("ok") or claude.get("stale"):
            title = claude.get("plan") or "?"
            lines.append(f"🔋 Claude Max ({title})" + _account_tail(claude)
                         + (" · STALE — historical reading, NOT current quota" if claude.get("stale") else ""))
            observed = claude.get("observed_at")
            if observed is not None:
                lines.append("   " + _as_of(claude))
            for w in claude["windows"]:
                if w.get("kind") == "five_hour":
                    reset = _epoch(w["resets_at"])
                    if reset is not None and reset <= time.time() and (observed is None or observed < reset):
                        lines.append(f"   {w['label']:<14}unknown (reset since the last reading)")
                        continue
                tail = ""
                if w.get("allowance_percent_of_weekly") is not None:
                    tail = (f"  (may use up to {_pct(w['allowance_percent_of_weekly'])} of the weekly total; "
                            f"so far {_pct(w.get('used_percent_of_weekly'))} of it)")
                lines.append(f"   {w['label']:<14}{_pct(w['percent']):>5}  "
                             + ("recorded reset " if claude.get("stale") else "resets ") + when(w['resets_at']) + tail)
            if not any(w.get("kind") == "five_hour" for w in claude["windows"]):
                lines.append("   five-hour     unknown (no reading for this window)")
            if not any(w.get("label") == "weekly" for w in claude["windows"]):
                lines.append("   weekly        unknown (no reading for this window)")
            if monthly is None and not claude.get("opus_separate"):
                lines.append("   Opus: no separate limit (it draws on the weekly total)")
            if monthly is None:
                lines.append("   " + oc_backend.extra_usage_line(claude.get("extra_usage")))
        else:
            lines.append(f"🔋 Claude Max: unavailable: {claude.get('error')}" + _account_tail(claude))
            if frame_line:
                lines.append(f"   last host frame (no Fable limit): {frame_line}")
        if monthly is not None:
            lines.append("   source: " + CLAUDE_ANNUAL_SOURCE)
            if monthly.get("stale"):
                lines.append("   monthly details: STALE · " + _as_of(monthly))
                for window in monthly.get("windows") or []:
                    lines.append(f"   {window['label']}: {_pct(window['percent'])} (historical, "
                                 f"recorded reset {when(window.get('resets_at'))})")
                lines.append("   (historical) " + oc_backend.extra_usage_line(monthly.get("extra_usage")))
                if isinstance(monthly.get("reset_credits"), list):
                    lines.append("   (historical) " + _banked_line(monthly["reset_credits"]).strip())
                    if monthly.get("reset_credits_observed_at") is not None:
                        lines.append("   banked resets " + _as_of({"observed_at": monthly["reset_credits_observed_at"],
                                                                  "age_seconds": monthly.get("reset_credits_age_seconds")}))
            else:
                lines.append("   monthly details unknown: Fable weekly, dollars and banked resets")
        if native := claude.get("native_overage"):
            tail = (" · " + _as_of(native)) if native.get("observed_at") is not None else ""
            lines.append("   native overage: " + native["state"] + tail)
        login = claude.get("login")
        if login:
            lines.append("   " + ("⚠️ " + login["warning"] if login.get("warning") else login["message"]))
        refreshing = claude.get("refresh_triggered") is True or claude.get("status") == "refresh_triggered"
        if refreshing:
            retry = claude.get("retry_at")
            retry_text = time.strftime("%H:%M", time.localtime(round(retry / 60) * 60)) if isinstance(retry, (int, float)) else "?"
            lines.append(f"   ⏳ not available yet — refresh triggered; retry about {retry_text}")
            if claude.get("note") and claude["note"] != CLAUDE_RENEWAL_MESSAGE:
                lines.append("   " + claude["note"])
        elif claude.get("note"):
            lines.append("   " + claude["note"] + (f" Retry after {when(claude['retry_at'])}." if claude.get("retry_at") else ""))
        elif claude.get("stale") and claude.get("error"):
            lines.append("   current reading unavailable: " + claude["error"])
        if isinstance(claude.get("reset_credits"), list):
            lines.append(_banked_line(claude["reset_credits"]))
        elif claude.get("reset_credits_note"):
            lines.append("   banked resets: " + claude["reset_credits_note"]
                         + (f" Retry after {when(claude['reset_credits_retry_at'])}." if claude.get("reset_credits_retry_at") else ""))
        elif claude.get("reset_credits_error"):
            lines.append(f"   banked resets   unavailable: {claude['reset_credits_error']}")
    if chatgpt is not None:
        lines.extend(render_chatgpt(chatgpt))
    for name, reading in (api_readings or {}).items():
        lines.extend(oc_usage_api.PROVIDERS[name]["render"](reading))
    return lines


def render_claude_account_census(rows: list[dict]) -> list[str]:
    """One ordinary Claude block per enrolled account; only the true new-work selection is marked."""
    lines = []
    for row in rows:
        block = render(row.get("reading") or {}, None, row.get("frame_line"))
        if block and row.get("selected"):
            block[0] += " · selected for new work"
        lines.extend(block)
    return lines


def _primary_login(claude, rows):
    label = (claude.get("account") or {}).get("label")
    login = next((r["reading"].get("login") for r in rows or [] if r["label"] == label), None)
    return {**claude, "login": login} if login else claude


def _compat_subscription_account(provider: str, label: str):
    """A discovery-fallback identity only; a configured registry account always wins."""
    import oc_subscriptions as subs
    adapter = subs.ADAPTERS[provider]
    credential = ({"kind": adapter.credential_kind} if adapter.credential_kind in ("enrolled", "local") else
                  {"kind": "opencode", "integration": adapter.integration, "id": None})
    return subs.Account(provider, label, f"{provider}:{label}", True, None, (credential,),
                        dict(adapter.settings), "discovered")


def _preload_active_api_readings(registry, readings: dict[str, dict], raw_readings: dict[str, dict]) -> None:
    """Reuse today's active-provider reads only where the registry names the same credential."""
    for item in registry.accounts:
        if item.provider not in oc_usage_api.active_providers() or item.id in raw_readings:
            continue
        raw = readings.get(item.provider)
        if not isinstance(raw, dict):
            continue
        if item.credentials[0].get("kind") != "opencode" and raw.get("id") != item.id:
            continue  # A pooled local reading is never another account's preload.
        identity = (raw.get("account") or {}).get("identity")
        credential_id = item.credentials[0].get("id")
        if credential_id is None or identity == credential_id:
            if item.provider == "openrouter":
                oc_usage_openrouter._apply_warning(raw, item.settings["warn_below_usd"])
            raw_readings[item.id] = raw


def _pace_lines(reading: dict) -> list[str]:
    """One pace line per window of a normalized reading, for the raw Claude/ChatGPT blocks that render
    their own lines; the pace itself is computed on the normalized reading, never in a legacy renderer."""
    lines = []
    for window in reading.get("windows") or []:
        pace = window.get("pace") if isinstance(window, dict) else None
        if not isinstance(pace, dict):
            continue
        text = oc_usage_api.pace_line(window)
        if text:
            lines.append(f"   pace {window.get('label') or window.get('id')}: {text}")
    return lines


def _short_age(reading: dict) -> str:
    age = reading.get("age_seconds")
    if type(age) not in (int, float) or not math.isfinite(age):
        return ""
    age = max(0.0, float(age))
    return f"{age:.0f}s" if age < 60 else f"{age / 60:.0f}m" if age < 3600 else f"{age / 3600:.1f}h"


def _short_pct(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return "?"
    return f"{value:.1f}".rstrip("0").rstrip(".") + "%"


def _short_rate(value: float, unit: str) -> str:
    num = (f"{value:,.0f}" if abs(value) >= 100 else
           f"{value:.1f}".rstrip("0").rstrip(".") if abs(value) >= 10 else
           f"{value:.2f}".rstrip("0").rstrip("."))
    if unit == "usd":
        return f"${num}/h"
    sfx = {"percent": "", "credits": "cr", "tokens": "tok", "requests": "req"}.get(unit, unit)
    return f"{num}{sfx}/h"


def _short_window_label(window: dict) -> str:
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


def _compact_window(window: dict, *, stale: bool = False) -> str:
    lbl = _short_window_label(window)
    pct = window.get("percent_used")
    pace = window.get("pace") if isinstance(window.get("pace"), dict) else None
    est = " est" if pace and pace.get("estimated") else ""
    part = f"{lbl} ?" if pct is None else f"{lbl} {_short_pct(pct)}{est}"
    resets = window.get("resets_at")
    if resets is not None:
        stamp = when(resets)
        part += f" (rec {stamp})" if stale else f" →{stamp}"
    if pace:
        bits = []
        state = pace.get("state")
        if isinstance(state, str) and state:
            bits.append(state.replace("_", "-"))
        line_v = pace.get("line_per_hour")
        if isinstance(line_v, (int, float)) and not isinstance(line_v, bool) and math.isfinite(line_v):
            bits.append("line " + _short_rate(float(line_v), str(window.get("unit") or "percent")))
        projs = pace.get("projected_percent_at_reset")
        proj = next((projs[k] for k in ("h24", "h6", "h1")
                     if isinstance(projs, dict) and isinstance(projs.get(k), (int, float))
                     and not isinstance(projs.get(k), bool) and math.isfinite(projs[k])), None)
        if proj is not None and (pct is None or abs(proj - float(pct)) >= 1.0):
            bits.append(f"→{proj:.0f}%")
        if bits:
            if len(bits) >= 2 and bits[1].startswith("line "):
                text = bits[0] + ", " + " ".join(bits[1:])
            else:
                text = " ".join(bits)
            part += " [" + text + "]"
    return part


def _compact_balance(balance: dict) -> str | None:
    kind = balance.get("kind")
    bid = balance.get("id")
    enabled = balance.get("enabled")
    rem = balance.get("remaining")
    cur = "$" if balance.get("currency") == "USD" else balance.get("currency")
    if kind == "prepaid" and enabled is not False:
        text = f"bal {oc_usage_api.fmt_money(rem, cur)}"
        pace = balance.get("pace") if isinstance(balance.get("pace"), dict) else None
        rates = (pace.get("burn_per_day") or {}) if pace else {}
        burns = []
        for k, tag in (("d1", "1d"), ("d7", "7d")):
            b = rates.get(k) if isinstance(rates, dict) else None
            if isinstance(b, dict) and isinstance(b.get("rate"), (int, float)):
                burns.append(f"{oc_usage_api.fmt_money(b['rate'], cur)}/d {tag}")
        if burns:
            text += " (" + " · ".join(burns) + ")"
        if balance.get("low"):
            text += " ⚠️ LOW"
        return text
    if bid == "extra_usage" and enabled is True:
        return f"extra on ({oc_usage_api.fmt_money(rem, cur)} left)" if rem is not None else "extra on"
    if kind == "wallet" and enabled is True and isinstance(rem, (int, float)) and rem > 0:
        return f"wallet {oc_usage_api.fmt_money(rem, cur)}"
    return None


def _compact_row(reading: dict, raw: dict | None = None) -> str:
    account = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    ident = str(reading.get("id") or f"{reading.get('provider') or '?'}:{account.get('label') or 'main'}")
    if account.get("active") is True:
        ident += " *"
    raw_status = str(reading.get("status") or ("ok" if reading.get("ok") else "stale" if reading.get("stale") else "unavailable"))
    short_st = {"unavailable": "unavail", "auth_needed": "auth", "refresh_triggered": "refresh"}.get(raw_status, raw_status)
    age = _short_age(reading)
    st_col = f"{short_st} {age}" if age and short_st in ("ok", "stale") else short_st
    stale = bool(reading.get("stale") or raw_status == "stale")
    parts: list[str] = []
    for w in reading.get("windows") or []:
        if isinstance(w, dict):
            parts.append(_compact_window(w, stale=stale))
    for b in reading.get("balances") or []:
        if isinstance(b, dict):
            text = _compact_balance(b)
            if text:
                parts.append(text)
    credits = reading.get("banked_resets")
    if isinstance(credits, list) and credits:
        total = sum(int(c.get("count") or 1) for c in credits if isinstance(c, dict))
        if total > 0:
            parts.append(f"{total} banked")
    peak = oc_usage_api.peak_note(reading).strip()
    if peak:
        parts.append(peak.lstrip("· ").replace("⏰ ×", "⏰×").replace(" peak ", " "))
    src = raw if isinstance(raw, dict) else reading
    if src.get("limit_reached"):
        parts.append("⏸️ LIMIT")
    if raw_status == "refresh_triggered":
        retry = reading.get("retry_at")
        rt = time.strftime("%H:%M", time.localtime(round(retry / 60) * 60)) if isinstance(retry, (int, float)) else "?"
        parts.append(f"⏳ refresh (retry ~{rt})")
    login = src.get("login") if isinstance(src.get("login"), dict) else None
    if login and login.get("warning"):
        parts.append(f"⚠️ {login['warning']}")
    overage = src.get("native_overage") if isinstance(src.get("native_overage"), dict) else None
    if overage and overage.get("state") == "allowed":
        parts.append("overage: allowed")
    for mname, mval in (reading.get("models") or {}).items():
        if isinstance(mval, dict) and mval.get("available") is False:
            parts.append(f"{mname} unavail")
    err = reading.get("error")
    if (not reading.get("ok") and not reading.get("stale")
            and reading.get("provider") == "ollama" and oc_usage_ollama._no_credential(reading)):
        parts.append("no credential saved — `opencode auth login ollama-cloud`")
    elif not reading.get("ok") and err and (not parts or raw_status in ("auth_needed", "unavailable")):
        parts.append(str(err))
    if not parts:
        parts.append("no windows")
    return f"{ident:<20} {st_col:<10} " + " · ".join(parts)


# @beacon[
#   id=oc-usage@render_compact_table,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Compact one-line-per-account subscription table for default `oc.sh usage`: shows active marker, status/age, each window's used %, reset time, pace band and line, actionable balances/banked resets/peak/warnings, and collapses disabled accounts via oc_common.cap_line.,
# ]
def _render_compact_table(readings: list[dict], raw_readings: dict[str, dict],
                          fallback_api: dict[str, dict] | None = None,
                          fallback_blocks: dict[str, list[str]] | None = None) -> list[str]:
    """One compact row per enabled account; disabled accounts collapse to one cap_line."""
    import oc_subscriptions as subs
    from oc_common import cap_line

    fallback_api = fallback_api or {}
    fallback_blocks = fallback_blocks or {}
    rows: list[str] = []
    disabled = 0
    for provider in subs.PROVIDERS:
        group = [reading for reading in readings if reading.get("provider") == provider]
        if not group and provider in fallback_blocks:
            rows.extend(fallback_blocks[provider])
            continue
        if not group and provider in fallback_api:
            fb = fallback_api[provider]
            if isinstance(fb, dict) and ("windows" in fb or "balances" in fb or "status" in fb):
                rows.append(_compact_row(fb, fb))
            else:
                rows.extend(oc_usage_api.PROVIDERS[provider]["render"](fb))
            continue
        for reading in group:
            if reading.get("status") == "disabled":
                disabled += 1
                continue
            rows.append(_compact_row(reading, raw_readings.get(reading["id"], reading)))
    header = "Account              Status     Usage (used · resets · [band line])  (* = active)"
    lines = [header, *rows] if rows else []
    more = cap_line(disabled, noun="disabled", flag="--verbose")
    if more:
        lines.append(more)
    return lines


def _render_subscription_blocks(readings: list[dict], raw_readings: dict[str, dict],
                                claude_frames: dict[str, str | None] | None = None,
                                fallback_api: dict[str, dict] | None = None,
                                fallback_blocks: dict[str, list[str]] | None = None) -> list[str]:
    """Render enabled registry accounts in adapter order, with legacy raw blocks for enrolled providers."""
    import oc_subscriptions as subs
    lines = []
    frames = claude_frames or {}
    fallback_api = fallback_api or {}
    fallback_blocks = fallback_blocks or {}
    for provider in subs.PROVIDERS:
        group = [reading for reading in readings if reading.get("provider") == provider]
        if not group and provider in fallback_blocks:
            lines.extend(fallback_blocks[provider])
            continue
        if not group and provider in fallback_api:
            lines.extend(oc_usage_api.PROVIDERS[provider]["render"](fallback_api[provider]))
            continue
        for reading in group:
            if reading.get("status") == "disabled":
                lines.append(f"🔋 {subs.ADAPTERS[provider].title} · {reading['account']['label']} · disabled")
                continue
            raw = raw_readings.get(reading["id"], reading)
            if provider == "claude":
                block = render(raw, None, frames.get(reading["id"]))
                if block and reading["account"].get("active") is True:
                    block[0] += " · selected for new work"
            elif provider == "chatgpt":
                block = render_chatgpt(raw)
            else:
                block = oc_usage_api.PROVIDERS[provider]["render"](reading)
            lines.extend(block)
            if provider in ("claude", "chatgpt"):
                lines.extend(_pace_lines(reading))
    return lines


def _list_accounts(json_output: bool) -> int:
    """`--provider chatgpt --list-accounts`: the configured entries and OpenCode's live active ID/label; no quota read."""
    try:
        data = chatgpt_accounts.list_accounts()
    except chatgpt_accounts.RegistryError as exc:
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
#   id=oc-usage@wake_command,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh usage --wake P[:LABEL]: wake one meter now (a declared wake in the foreground through oc_usage_wake.wake_now including Neon's explicit-only host quota_read, Claude's native --refresh, ChatGPT's Codex refresh, or none), then print the ordinary forced reading of that meter (skipping a redundant Neon hourly refresh after wake) with one wake line first (text) or an added wake key (--json); the exit status is the reading's.,
# ]
def _wake_command(args: argparse.Namespace, ap: argparse.ArgumentParser) -> int:
    import io
    from contextlib import redirect_stdout
    import oc_subscriptions as subs
    import oc_usage_wake
    provider, _, label = args.wake.partition(":")
    choices = ("claude", "chatgpt", *oc_usage_api.PROVIDERS)
    if provider not in choices or (args.wake.endswith(":") and not label):
        ap.error("--wake takes P or P:LABEL with a built-in provider: " + ", ".join(choices))
    if (args.account or args.provider or args.list_accounts or args.refresh or args.refresh_only
            or args.refresh_codex):
        ap.error("--wake names its meter itself; it combines only with --json")
    if provider == "claude":
        outcome = {"status": "native", "detail": "Claude's own login renewal (--refresh), then a forced read"}
        follow = (["--account", f"claude:{label}"] if label else ["--provider", "claude"]) + ["--refresh"]
    elif provider == "chatgpt":
        outcome = {"status": "native", "detail": "the Codex token refresh (--refresh-codex), then a read"}
        follow = ["--provider", "chatgpt", *(["--account", label] if label else []), "--refresh-codex"]
    else:
        credential_id = None
        if label:
            try:
                item = subs._resolve_account(subs._current_registry(), f"{provider}:{label}")
                credential_id = (item.credentials[0] or {}).get("id")
            except (subs.RegistryError, IndexError, AttributeError):
                credential_id = None
        if oc_usage_wake.hook(provider) is None:
            outcome = {"status": "none", "detail": f"{provider} declares no meter wake: its reader uses a saved key "
                                                   "that does not lapse, so it is simply read again"}
        else:
            outcome = oc_usage_wake.wake_now(provider, label or "main", credential_id=credential_id)
        follow = (["--account", f"{provider}:{label}"] if label else ["--provider", provider]) + ["--refresh-only"]
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code = main(follow + (["--json"] if args.json else []) + (["--verbose"] if args.verbose else []),
                    _skip_neon_refresh=(provider == "neon"))
    text = buffer.getvalue()
    if args.json:
        try:
            payload = json.loads(text)
            payload["wake"] = {"target": args.wake, **outcome}
            print(json.dumps(payload, indent=1))
        except ValueError:
            print(text, end="")
    else:
        print(f"⏰ meter wake · {args.wake}: {outcome.get('status')} — {outcome.get('detail') or ''}".rstrip(" —"))
        print(text, end="")
    return code


# @beacon[
#   id=oc-usage@main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Compose native and normalized subscription views: default text prints a compact one-line-per-account table (--verbose for full blocks, notes and disabled ledgers); bare --json prints only the normalized subscriptions envelope without duplicate top-level provider copies, while focused --provider/--account --json keeps legacy keys for the Manager App; Neon uses its one global hourly quota owner (skipped on follow-up reads immediately after --wake neon).,
# ]
def main(argv: list[str] | None = None, *, _skip_neon_refresh: bool = False) -> int:
    """Read native and registered subscriptions; Neon shares one hourly owner and never switches login."""
    import oc_subscriptions as subs

    ap = argparse.ArgumentParser(prog="oc.sh usage", description=__doc__.split("\n\n")[0],
                                 epilog="Every subscription appears in one call. Claude and ChatGPT keep their account "
                                        "bindings; API-key readers and Open Design's saved Vela control login read "
                                        "credentials without printing them. Use --account P:LABEL for any provider. Failed readings "
                                        "fall back explicitly STALE with age; unknown is never zero or another account.")
    provider_choices = ("claude", "chatgpt", *oc_usage_api.PROVIDERS)
    ap.add_argument("--provider", choices=provider_choices, metavar="{" + ",".join(provider_choices) + "}",
                    help="read only this provider (default: Claude, ChatGPT and every other subscription); "
                         "with --account it selects the account kind")
    ap.add_argument("--account", metavar="P:LABEL",
                    help="read one account explicitly: a bare label means Claude; P:LABEL works for Claude, ChatGPT, "
                          "Kimi, z.ai, OpenCode Go, Ollama Cloud, Open Design, Grok, OpenRouter and ledger (a usage-database estimate for a plan with no usage "
                         "endpoint); --provider P --account LABEL is equivalent; nothing is switched")
    ap.add_argument("--list-accounts", action="store_true",
                    help="with --provider chatgpt: list the configured accounts and OpenCode's live active one, "
                         "reading no quota")
    ap.add_argument("--json", action="store_true", help="print one JSON object instead of lines")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="full per-account blocks with notes, credentials, sign-in windows, banked-reset expiry and disabled ledgers")
    ap.add_argument("--refresh", action="store_true", help="deliberately renew a due Claude login with native /context and refresh quota/banked resets; never bypasses provider backoff")
    ap.add_argument("--refresh-only", action="store_true", help="force readings without starting Claude, renewing its login, or triggering a background renewal; provider backoff always wins")
    ap.add_argument("--refresh-codex", action="store_true",
                    help="renew the Codex OAuth of the ChatGPT account being read (ignored by a Claude-only read)")
    ap.add_argument("--wake", metavar="P[:LABEL]",
                    help="wake one meter now, then read it again: its declared wake in the foreground (Grok: one tiny "
                         "call through OpenCode, which renews its own OAuth; ledger: one call load; Neon: one governed "
                         "host quota_read for the active login with a 4-minute floor), Claude's native "
                         "renewal (--refresh) or ChatGPT's Codex refresh; a meter with no wake is simply read again. "
                         "Stale meters with auto-wake heal on ordinary reads; Neon is explicit-only")
    args = ap.parse_args(argv)
    if args.wake is not None:
        return _wake_command(args, ap)
    renewal_owner = os.environ.get("OC_USAGE_RENEWAL_WORKER")
    renewal_key = os.environ.get("OC_USAGE_RENEWAL_CACHE_KEY", "")
    if renewal_owner and renewal_key:
        atexit.register(_clear_claude_renewal, renewal_key, renewal_owner)

    if args.list_accounts:
        if args.provider != "chatgpt":
            ap.error("--list-accounts needs --provider chatgpt")
        if args.account is not None:
            ap.error("--list-accounts lists every configured account; it takes no --account")
        if args.refresh_codex:
            ap.error("--list-accounts reads no quota and cannot refresh Codex OAuth")
        return _list_accounts(json_output=args.json)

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

    if not _skip_neon_refresh and (args.provider == "neon" or account_provider == "neon" or
            args.provider is None and account_provider is None):
        oc_usage_neon.refresh_native_quota()
    registry = subs._current_registry()
    ctx = subs.Context()
    renew_mode = "never" if args.refresh_only else "auto"
    claude_options = ({'force': True, **({'renew': True} if args.refresh else {})}
                      if args.refresh or args.refresh_only else {})
    census_options = dict(claude_options)
    census_options.pop("force", None)  # B2: only the primary read is forced; the pane's other accounts stay cache-first.

    def find_account(ref):
        try:
            return subs._resolve_account(registry, ref)
        except subs.RegistryError:
            return None

    def census(primary, frame):
        if renewal_owner:
            return None, None  # the detached worker performs only its one legacy named read
        try:
            skip = (account_label or ((primary.get("account") or {}).get("label"))) if args.refresh else None
            return (claude_account_census(primary, frame, account_label, census_options,
                                          allow_renewal=not args.refresh_only, skip_renewal_label=skip,
                                          meter=ctx.claude_meter()), None)
        except Exception as error:
            return [], "could not enumerate Claude accounts (" + type(error).__name__ + ")"

    def claude_raw(primary, frame, rows):
        raws, frames = {}, {}
        for row in rows or []:
            label = row.get("label")
            if label:
                raws[f"claude:{label}"] = row.get("reading") or {}
                frames[f"claude:{label}"] = row.get("frame_line")
        label = (primary.get("account") or {}).get("label") or account_label
        if label:
            raws.setdefault(f"claude:{label}", primary)
            frames.setdefault(f"claude:{label}", frame)
        return raws, frames

    def registry_notice():
        lines = []
        if registry.error:
            lines.append(f"❌ subscriptions.json: {registry.error}; showing enrolled and discovered accounts")
        lines.extend(f"⚠️ {warning}" for warning in registry.warnings)
        return lines

    def normalized_one(item, raw):
        return subs._read_usage_account(item, subs.ReadOptions(), ctx, raw)

    if args.provider in oc_usage_api.PROVIDERS or account_provider in oc_usage_api.PROVIDERS:
        provider = args.provider or account_provider
        if account_label is not None:
            ref = f"{provider}:{account_label}"
            item = find_account(ref)
            if item is None:
                raw = oc_usage_api.read_provider(provider, account=account_label, force=args.refresh_only)
                item = _compat_subscription_account(provider, account_label)
                reading = normalized_one(item, raw)
            else:
                raws = {}
                reading = subs._read_usage_account(
                    item, subs.ReadOptions(force=args.refresh_only, renew=renew_mode), ctx, raw_readings=raws)
                raw = raws[item.id]
            if args.json:
                print(json.dumps({"provider": provider, "account_requested": args.account,
                                  provider: raw, "subscription": reading}, indent=1))
            else:
                print("\n".join(registry_notice() + oc_usage_api.PROVIDERS[provider]["render"](reading)))
            return 0 if reading.get("ok") else 1

        primary = oc_usage_api.read_provider(provider, force=args.refresh_only)
        raws = {}
        _preload_active_api_readings(registry, {provider: primary}, raws)
        readings = subs._read_selected(registry, provider, force=args.refresh_only,
                                       renew=renew_mode, ctx=ctx, raw_readings=raws)
        result = subs._snapshot_from_readings(registry, readings, time.time(), provider)
        if args.json:
            print(json.dumps({"provider": provider, "account_requested": args.account,
                              provider: primary, "subscriptions": result}, indent=1))
        else:
            render_fn = _render_subscription_blocks if args.verbose else _render_compact_table
            lines = registry_notice() + render_fn(
                readings, raws, fallback_api={provider: primary})
            print("\n".join(lines))
        return 0 if any(reading.get("ok") for reading in readings) else 1

    if args.provider == "chatgpt" or account_provider == "chatgpt":
        raw = chatgpt_account_usage(account_label, force_refresh=args.refresh_codex)
        label = account_label or (raw.get("account") or {}).get("label") or "default"
        item = find_account(f"chatgpt:{label}") or _compat_subscription_account("chatgpt", label)
        reading = normalized_one(item, raw)
        if args.json:
            print(json.dumps({"provider": "chatgpt", "account_requested": args.account,
                              "chatgpt": raw, "subscription": reading}, indent=1))
        else:
            print("\n".join(registry_notice() + render_chatgpt(raw)))
        return 0 if raw.get("ok") else 1

    if args.provider == "claude" or account_provider == "claude":
        claude, frame = account_usage(account_label, **claude_options, meter=ctx.claude_meter(),
                                      **({"stored_only": True} if renewal_owner else {}))
        if renewal_owner:
            _record_claude_renewal_failure(renewal_key, renewal_owner, claude)
        accounts, accounts_error = census(claude, frame)
        claude = _primary_login(claude, accounts)
        raws, frames = claude_raw(claude, frame, accounts)
        readings = ([] if renewal_owner else
                    subs._read_selected(registry, "claude", renew=renew_mode, ctx=ctx, raw_readings=raws))
        if args.json:
            payload = {"claude": claude, "chatgpt": None, "claude_frame_line": frame}
            if accounts is not None:
                payload["claude_accounts"] = accounts
            if accounts_error:
                payload["claude_accounts_error"] = accounts_error
            if account_label is not None:
                payload["account_requested"] = args.account
                reading = next((row for row in readings if row["id"] == f"claude:{account_label}"), None)
                if reading is None:
                    item = _compat_subscription_account("claude", account_label)
                    reading = normalized_one(item, claude)
                payload["subscription"] = reading
            else:
                payload["subscriptions"] = subs._snapshot_from_readings(registry, readings, time.time(), "claude")
            print(json.dumps(payload, indent=1))
        else:
            if account_label is not None:
                lines = render_claude_account_census(accounts) if accounts else render(claude, None, frame)
            elif args.verbose:
                lines = _render_subscription_blocks(readings, raws, frames)
            else:
                lines = _render_compact_table(readings, raws)
            if accounts_error:
                lines.append("   " + accounts_error)
            print("\n".join(registry_notice() + lines))
        return 0 if claude.get("ok") else 1

    claude, frame = account_usage(None, **claude_options, meter=ctx.claude_meter())
    chatgpt = chatgpt_account_usage(force_refresh=args.refresh_codex)
    api_readings = ({name: oc_usage_api.read_provider(name, force=True) for name in oc_usage_api.active_providers()}
                    if args.refresh_only else oc_usage_api.read_all())
    accounts, accounts_error = census(claude, frame)
    claude = _primary_login(claude, accounts)
    raws, frames = claude_raw(claude, frame, accounts)
    chatgpt_label = (chatgpt.get("account") or {}).get("label") or "default"
    raws[f"chatgpt:{chatgpt_label}"] = chatgpt
    _preload_active_api_readings(registry, api_readings, raws)
    readings = []
    for provider in subs.PROVIDERS:
        readings.extend(subs._read_selected(
            registry, provider, force=args.refresh_only if provider in oc_usage_api.PROVIDERS else False,
            renew=renew_mode, ctx=ctx, raw_readings=raws))
    if not any(r.get("provider") == "claude" for r in readings):
        if accounts:
            for row in accounts:
                rraw = row.get("reading")
                label = row.get("label")
                if label and isinstance(rraw, dict):
                    norm_r = normalized_one(_compat_subscription_account("claude", label), rraw)
                    if isinstance(norm_r.get("account"), dict):
                        norm_r["account"]["active"] = bool(row.get("selected"))
                    readings.append(norm_r)
        elif isinstance(claude, dict):
            label = (claude.get("account") or {}).get("label") or "default"
            readings.append(normalized_one(_compat_subscription_account("claude", label), claude))
    if not any(r.get("provider") == "chatgpt" for r in readings) and isinstance(chatgpt, dict):
        label = (chatgpt.get("account") or {}).get("label") or "default"
        readings.append(normalized_one(_compat_subscription_account("chatgpt", label), chatgpt))
    for provider, raw in api_readings.items():
        if not any(r.get("provider") == provider for r in readings) and isinstance(raw, dict):
            label = (raw.get("account") or {}).get("label") or "main"
            readings.append(normalized_one(_compat_subscription_account(provider, label), raw))
    result = subs._snapshot_from_readings(registry, readings, time.time())
    if args.json:
        payload = {"subscriptions": result}
        if accounts_error:
            payload["claude_accounts_error"] = accounts_error
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        fallback = {}
        if not any(reading["provider"] == "claude" for reading in readings):
            fallback["claude"] = (render_claude_account_census(accounts) if accounts else render(claude, None, frame))
        if not any(reading["provider"] == "chatgpt" for reading in readings):
            fallback["chatgpt"] = render_chatgpt(chatgpt)
        if args.verbose:
            lines = registry_notice() + _render_subscription_blocks(
                readings, raws, frames, fallback_api=api_readings, fallback_blocks=fallback)
        else:
            lines = registry_notice() + _render_compact_table(
                readings, raws, fallback_api=api_readings, fallback_blocks=fallback)
        if accounts_error:
            lines.append("   " + accounts_error)
        print("\n".join(lines))
    any_claude_ok = any((row.get("reading") or {}).get("ok") for row in accounts or [])
    return 0 if (any(reading.get("ok") for reading in readings) or claude.get("ok") or chatgpt.get("ok")
                 or any_claude_ok or any(r.get("ok") for r in api_readings.values())) else 1


if __name__ == "__main__":
    sys.exit(main())
