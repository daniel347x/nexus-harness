#!/usr/bin/env python3
"""oc_usage.py — how much of each subscription is left: Claude Max (incl. Fable's own weekly limit) and the ChatGPT plan.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh usage
    bash …/oc.sh usage --json

Read-only, and it spends no quota on either side:
  • Claude Max: GET https://api.anthropic.com/api/oauth/usage (what Claude Code's /usage screen reads) with Claude
    Code's own OAuth token from ~/.claude/.credentials.json → five-hour, weekly (all models) and every model-scoped
    weekly limit (Fable today). If that call is impossible, it falls back to the host's last native rate-limit frame
    (oc_backend.quota_line: five-hour and seven-day only, no Fable).
  • ChatGPT plan: GET https://chatgpt.com/backend-api/wham/usage (what Codex CLI's /status reads) with the Codex login
    in ~/.codex/auth.json → the weekly window and each model's availability flag (Astra). OpenCode's own ChatGPT login
    is refused by that endpoint, so the Codex login is the only key.
Tokens are read, never refreshed, rewritten or printed. An expired token prints one line with its expiry time.
Exit 0 when at least one provider answered, 1 when neither did. Study: [ap:K39RWO].
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

CLAUDE_CREDENTIALS = Path.home() / ".claude" / ".credentials.json"
CODEX_AUTH = Path.home() / ".codex" / "auth.json"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CHATGPT_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
TIMEOUT = 20

Fetch = Callable[[str, dict], Any]  # (url, headers) -> parsed JSON; raises on failure


def http_json(url: str, headers: dict) -> Any:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = json.loads(e.read() or b"{}")
            err = body.get("error") if isinstance(body, dict) else None
            detail = (err.get("type") or err.get("code") or err.get("message")) if isinstance(err, dict) else (err or "")
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"HTTP {e.code}" + (f" {detail}" if detail else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"{type(e).__name__}: {getattr(e, 'reason', e)}") from None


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

def claude_usage(fetch: Fetch = http_json, creds_path: Path = CLAUDE_CREDENTIALS, now: float | None = None) -> dict:
    """{"ok": True, plan, windows: [{label, percent, resets_at}], opus_separate} or {"ok": False, "error": …}."""
    now = time.time() if now is None else now
    try:
        oauth = json.loads(creds_path.read_text())["claudeAiOauth"]
        token = oauth["accessToken"]
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"no Claude Code login in {creds_path} ({type(e).__name__})"}
    expires = oauth.get("expiresAt")
    if isinstance(expires, (int, float)) and expires / 1000 <= now:
        return {"ok": False, "error": f"Claude Code's OAuth token expired at {when(expires / 1000)} "
                                      "(Claude Code renews it on its next call)"}
    try:
        data = fetch(CLAUDE_USAGE_URL, {"Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
                                        "User-Agent": "claude-code/2.1", "Content-Type": "application/json"})
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"usage endpoint: {e}"}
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
            "extra_usage_enabled": bool((data.get("extra_usage") or {}).get("is_enabled"))}


def claude_frame_line() -> str | None:
    """Fallback: the host's last native rate-limit frame (no Fable). None when the host is unreachable."""
    try:
        from oc_backend import connect, quota_line, quota_snapshot
        return quota_line(quota_snapshot(connect(require_seats=False).call("list")))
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


def chatgpt_usage(fetch: Fetch = http_json, auth_path: Path = CODEX_AUTH, now: float | None = None) -> dict:
    """{"ok": True, plan, windows, models: {name: {available, available_at}}, limit_reached} or {"ok": False, …}."""
    now = time.time() if now is None else now
    try:
        tokens = json.loads(auth_path.read_text())["tokens"]
        token, account = tokens["access_token"], tokens.get("account_id")
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"no Codex login in {auth_path} ({type(e).__name__}); `codex login` creates it"}
    exp = jwt_exp(token)
    if exp is not None and exp <= now:
        return {"ok": False, "expired_at": exp,
                "error": f"the Codex login token in {auth_path} expired at {when(exp)} "
                         "(Dan: `codex login` renews it; this script never refreshes it)"}
    headers = {"Authorization": f"Bearer {token}", "User-Agent": "codex_cli_rs/0.50.0", "originator": "codex_cli_rs",
               "Accept": "application/json"}
    if account:
        headers["ChatGPT-Account-Id"] = account
    try:
        data = fetch(CHATGPT_USAGE_URL, headers)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"usage endpoint: {e}"}
    rl = data.get("rate_limit") or {}
    windows = [w for w in (_window(rl.get("primary_window"), now), _window(rl.get("secondary_window"), now)) if w]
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
            "limit_reached": bool(rl.get("limit_reached")), "token_expires_at": exp}


# ------------------------------------------------------------------------------------ output

def _pct(v: Any) -> str:
    return f"{v:g}%" if isinstance(v, (int, float)) else "?"


def render(claude: dict, chatgpt: dict, frame_line: str | None = None) -> list[str]:
    lines = []
    if claude.get("ok"):
        lines.append(f"🔋 Claude Max ({claude.get('plan') or '?'})")
        for w in claude["windows"]:
            tail = ""
            if w.get("allowance_percent_of_weekly") is not None:
                tail = (f"  (may use up to {_pct(w['allowance_percent_of_weekly'])} of the weekly total; "
                        f"so far {_pct(w.get('used_percent_of_weekly'))} of it)")
            lines.append(f"   {w['label']:<14}{_pct(w['percent']):>5}  resets {when(w['resets_at'])}{tail}")
        if not claude.get("opus_separate"):
            lines.append("   Opus: no separate limit (it draws on the weekly total)")
    else:
        lines.append(f"🔋 Claude Max: unavailable: {claude.get('error')}")
        if frame_line:
            lines.append(f"   last host frame (no Fable limit): {frame_line}")
    if chatgpt.get("ok"):
        exp = chatgpt.get("token_expires_at")
        lines.append(f"🔋 ChatGPT plan ({chatgpt.get('plan') or '?'})"
                     + ("  ⏸️ LIMIT REACHED" if chatgpt.get("limit_reached") else "")
                     + (f"  · Codex login token valid until {when(exp)}" if exp else ""))
        for w in chatgpt["windows"]:
            lines.append(f"   {w['label']:<14}{_pct(w['percent']):>5}  resets {when(w['resets_at'])}")
        if not chatgpt["windows"]:
            lines.append("   no rate-limit window reported")
        for name, m in chatgpt["models"].items():
            state = ("available now" if m.get("available") else
                     f"NOT available until {when(m['available_at'])}" if m.get("available_at") else "NOT available")
            lines.append(f"   {name}: {state} (no separate %, it spends the same pool)")
    else:
        lines.append(f"🔋 ChatGPT plan: unavailable: {chatgpt.get('error')}")
    return lines


# @beacon[
#   id=oc-usage@main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=`oc.sh usage`: read-only remaining room on Claude Max (five-hour, weekly, Fable's own weekly; OAuth usage endpoint, frame fallback) and the ChatGPT plan (weekly, Astra availability; wham/usage with the Codex login). Never refreshes or prints a token; --json for scripts.,
# ]
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh usage", description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", action="store_true", help="print one JSON object instead of lines")
    args = ap.parse_args(argv)
    claude, chatgpt = claude_usage(), chatgpt_usage()
    frame = None if claude.get("ok") else claude_frame_line()
    if args.json:
        print(json.dumps({"claude": claude, "chatgpt": chatgpt, "claude_frame_line": frame}, indent=1))
    else:
        print("\n".join(render(claude, chatgpt, frame)))
    return 0 if claude.get("ok") or chatgpt.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
