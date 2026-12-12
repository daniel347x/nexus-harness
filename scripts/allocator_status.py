"""The read-only pools cockpit: every window, then each running program's burn.

The small ledger query here is deliberately provisional. Stage 2 replaces it
with line B's telemetry, not a second estimator. Point subscriptions show API
dollar proxies explicitly; exact GLM credits, Go list dollars and OpenRouter
charges retain their native units. No schema creation or ledger build is used.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from allocator_providers import load_provider_data, single_account_map
from allocator_windows import build_windows, number
import agent_catalog
from engine.alloc.models import STANDARD_LOOKBACKS, format_lookback

DEFAULT_OUT = Path.home() / ".local/state/opencode-companion/allocator"
DEFAULT_DB = Path.home() / ".local/state/opencode-companion/usage.sqlite"
LOOKBACKS = tuple(STANDARD_LOOKBACKS)


def _lookback_label(lookback):
    """The cockpit's historical ``h1``/``h6``/``h24`` column names for one typed lookback.

    The label is derived from ``duration_seconds`` alone so the burn table keeps the names
    existing cockpit readers and fixtures already use; no text is ever parsed back.
    """
    hours, remainder = divmod(lookback.duration_seconds, 3600)
    return f"h{hours}" if hours and not remainder else format_lookback(lookback)


def _program_key(value):
    text = str(value or "")
    match = re.search(r"\[ap:([A-Za-z0-9]+)\]", text)
    return f"[ap:{match[1].upper()}]" if match else text


def _level(row, agents_dir=None):
    level = row.get("thinking_level")
    if level not in (None, "", "default"):
        return str(level)
    agent = row.get("agent") or ""
    if re.fullmatch(r"[a-z0-9][a-z0-9._-]*", agent):
        if agents_dir is None or Path(agents_dir) == agent_catalog.DEFAULT_PATH:
            spec = agent_catalog.get_agent(agent)
            return spec.effort if spec is not None and spec.effort else "unknown"
        try:
            text = (Path(agents_dir) / f"{agent}.md").read_text(encoding="utf-8")
            front = text.split("\n---", 1)[0] if text.startswith("---") else text
            for line in front.splitlines():
                if line.startswith("model:"):
                    level = line.partition(":")[2].strip().strip("'\"").partition("#")[2]
                    if level:
                        return level
        except OSError:
            pass
    return "unknown"  # do not pretend that OpenCode's default names a thinking level


def _call_pool(row, accounts):
    providers = load_provider_data()["providers"]
    provider, label = row.get("provider"), row.get("billing_account")
    candidates = [
        a["id"] for a in accounts
        if (providers.get(a.get("provider")) or {}).get("call_provider") == provider
        or provider in ((a.get("provider_data") or {}).get("opencode_providers") or [])
    ]
    if label:
        exact = next((aid for aid in candidates if label in (aid, aid.split(":", 1)[-1])), None)
        return exact or f"{provider}:{label}"
    if provider in single_account_map(include_refusal_defaults=True) and len(candidates) == 1:
        return candidates[0]
    return f"{provider or 'unknown'}:unknown"


def _cost(row):
    if row.get("provider") == "zai-coding-plan":
        return number(row.get("glm_credits")), "credits", "measured"
    if row.get("provider") == "openrouter":
        return number(row.get("source_cost_usd")), "usd", "measured"
    if row.get("provider") == "opencode-go":
        return number(row.get("api_proxy_usd")), "usd", "estimate"
    return number(row.get("api_proxy_usd")), "api_proxy_usd", "estimate"


# @beacon[
#   id=allocator-status@read_ledger_burn,
#   slice_labels=opc-allocator,opc-agents-prompts,
#   kind=ast,
#   comment=Reads account-bound program burn by role model and level, filling missing thinking levels from agent_catalog through _level or an explicit legacy fixture, over typed one six and twenty-four hour Lookbacks plus today's cash and outside-program Claude routing; opens the irreplaceable usage ledger mode ro and never builds or migrates it.,
# ]
def read_ledger_burn(path, accounts, programs, *, now, agents_dir=None):
    """One provisional query, with historical account attribution, not live routing.

    Returns program rows, today's cash spend, reserve routing weights and notes.
    Unpriced calls remain counted and unknown, never silently measured as zero.
    """
    rows, cash, weights, notes = {}, {}, {}, []
    grouped = {}
    midnight = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0,
                                                               microsecond=0).timestamp()
    try:
        with closing(sqlite3.connect(Path(path).expanduser().resolve().as_uri() + "?mode=ro",
                                     uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            sql = (
                "SELECT c.timestamp,c.provider,c.billing_account,c.model,c.thinking_level,"
                "c.api_proxy_usd,c.glm_credits,c.source_cost_usd,"
                "s.program_root,s.seat_role,s.agent,p.name AS program_name "
                "FROM calls c LEFT JOIN sessions s ON s.id=c.session_id "
                "LEFT JOIN programs p ON p.id=s.program_root "
                "WHERE c.timestamp>=? AND c.timestamp<? ORDER BY c.timestamp,c.id")
            for record in db.execute(sql, (now - 86400, now)):
                row = dict(record)
                pool = _call_pool(row, accounts)
                amount, unit, basis = _cost(row)
                if row["provider"] == "openrouter" and row["timestamp"] >= midnight:
                    cash.setdefault(pool, 0.0)
                    if amount is None:
                        cash[pool] = None
                    elif cash[pool] is not None:
                        cash[pool] += amount
                program = _program_key(row.get("program_root"))
                if program not in programs:
                    continue
                model = row.get("model") or "unknown"
                level = _level(row, agents_dir)
                role = row.get("seat_role") or "unknown"
                key = (program, pool, role, model, level, unit)
                burn = grouped.setdefault(key, {"pool": pool, "role": role, "model": model, "level": level,
                    "seat": f"{model}@{level}", "unit": unit, "basis": basis,
                    "amounts": {_lookback_label(k): 0.0 for k in LOOKBACKS},
                    "calls": {_lookback_label(k): 0 for k in LOOKBACKS},
                    "unpriced_calls": {_lookback_label(k): 0 for k in LOOKBACKS}})
                for lookback in LOOKBACKS:
                    label = _lookback_label(lookback)
                    if row["timestamp"] >= now - lookback.duration_seconds:
                        burn["calls"][label] += 1
                        if amount is None:
                            burn["unpriced_calls"][label] += 1
                        else:
                            burn["amounts"][label] += amount
                rows.setdefault(program, {"words": row.get("program_name") or program, "burn": []})
            for label, spend in db.execute(
                    "SELECT c.billing_account,SUM(c.api_proxy_usd) FROM calls c "
                    "LEFT JOIN sessions s ON s.id=c.session_id WHERE c.provider='anthropic' "
                    "AND s.program_root IS NULL AND c.timestamp>=? AND c.timestamp<? "
                    "AND c.billing_account IS NOT NULL GROUP BY c.billing_account", (now - 7 * 86400, now)):
                if number(spend) is not None and spend > 0:
                    weights[str(label)] = float(spend)
            for account in accounts:
                if account.get("provider") == "openrouter":
                    cash.setdefault(account["id"], 0.0)
    except (OSError, sqlite3.Error) as error:
        notes.append(f"Usage ledger unread ({type(error).__name__}); program burn and today's cash may be unknown.")
        cash, weights = {}, {}
    for key, burn in sorted(grouped.items()):
        for lookback in LOOKBACKS:
            label = _lookback_label(lookback)
            burn["amounts"][label] = (None if burn["unpriced_calls"][label] else
                                      round(burn["amounts"][label], 6))
        rows[key[0]]["burn"].append(burn)
    return rows, cash, weights, notes


def _lands(window, now):
    # These are attach_pace's projections, not a second forecast. The aim and
    # reserve change available room, not the forecast of unchanged burn.
    projections = (window.get("pace") or {}).get("projected_percent_at_reset") or {}
    values = [float(v) for v in projections.values() if number(v) is not None]
    if (not values and window["kind"] == "cash" and window["period"] == "daily"
            and window["size"] and window["used"] is not None):
        # attach_pace gives balance burn in currency per day, not percent.
        rates = (window.get("pace") or {}).get("burn_per_day") or {}
        values = [(window["used"] + burn["rate"] * max(0, window["reset"] - now) / 86400)
                  / window["size"] * 100 for burn in rates.values()
                  if isinstance(burn, dict) and number(burn.get("rate")) is not None]
    return [min(values), max(values)] if values else None


def _window_state(window):
    if not window["enabled"]:
        return None
    if window["kind"] == "cash" and window["period"] == "lifetime":
        return None if window["remaining"] is None else "tight" if window["remaining"] <= 0 else "free"
    used = window["percent_used"]
    lands = window["lands"]
    if window["would_hold_new_launches"] or (lands and lands[0] > window["aim"] * 100):
        return "tight"
    if lands and lands[0] <= window["aim"] * 100 <= lands[1]:
        return "on line"
    return "free" if used is not None else None


def _binding(windows):
    candidates = [w for w in windows if w["counts_as_room"] and w["size"] and w["used"] is not None]
    # Compare dimensionless tightness, never add unlike currencies or allowances.
    # Lifetime purchased dollars are not a utilization window.
    def key(w):
        if w["kind"] == "cash" and w["period"] == "lifetime":
            return (1 if (w["remaining"] or 0) <= 0 else -1, 0, w["id"])
        return (2 if w["would_hold_new_launches"] else 1 if w["state"] == "tight" else 0,
                (w["used"] + w["reserve"]) / w["size"], w["id"])
    return max(candidates, key=key)["id"] if candidates else None


# @beacon[
#   id=allocator-status@build_status,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Builds the read-only pools cockpit from every window plus provisional program burn with visible unknown stale and estimated values explicit binding windows a once-split Claude reserve and the OpenRouter cash day.,
# ]
def build_status(usage, running, *, now=None, ledger_path=None, ledger_settings=None, agents_dir=None,
                 notes=()):
    """Pure snapshot composition except for the explicitly read-only ledger query."""
    now = time.time() if now is None else now
    data = load_provider_data()
    raw_accounts = (usage.get("subscriptions") or usage).get("accounts") or []
    sessions = (running or {}).get("sessions") or []
    active = {}
    for session in sessions:
        program = _program_key(session.get("program"))
        if program:
            active.setdefault(program, []).append(session)
    burn, cash, reserve_weights, ledger_notes = read_ledger_burn(
        ledger_path or os.environ.get("OC_USAGE_DB") or DEFAULT_DB, raw_accounts, active,
        now=now, agents_dir=agents_dir)
    windows = build_windows(usage, now=now, provider_data=data, ledger_settings=ledger_settings,
                            reserve_weights=reserve_weights,
                            reserve_account=(running or {}).get("claude_default_for_new_work"), cash_spend=cash)
    for window in windows:
        window["lands"] = _lands(window, now)
        window["state"] = _window_state(window)
    accounts = []
    for raw in raw_accounts:
        own = [w for w in windows if w["account"] == raw["id"]]
        binding = _binding(own)
        accounts.append({"id": raw["id"], "provider": raw.get("provider"), "status": raw.get("status"),
                         "active": (raw.get("account") or {}).get("active"),
                         "observed_at": raw.get("observed_at"), "age_seconds": raw.get("age_seconds"),
                         "binding": binding, "windows": own,
                         "state": next((w["state"] for w in own if w["id"] == binding), None)})
    programs = []
    for program, live in sorted(active.items()):
        item = burn.get(program, {"words": program, "burn": []})
        programs.append({"program": program, **item, "sessions": len(live),
                         "live_pools": sorted({str(s.get("pool")) for s in live if s.get("pool")}),
                         "burn_available": bool(item["burn"])})
    notes = list(notes) + list((running or {}).get("notes") or []) + ledger_notes
    if not raw_accounts:
        notes.append("No subscription readings available; room is unknown, not zero.")
    if (running or {}).get("status") not in (None, "ok"):
        notes.append(f"Running sessions are {(running or {}).get('status')}; the observed list may be incomplete.")
    return {"schema": "allocator-status/1", "as_of": now,
            "landing_aim": data["defaults"]["landing_aim"],
            "claude_reserve_points_a_day": data["defaults"]["claude_reserve_points_a_day"],
            "openrouter_dollars_a_day": data["defaults"]["openrouter_dollars_a_day"],
            "accounts": accounts, "windows": windows, "programs": programs,
            "notes": list(dict.fromkeys(notes)), "actions": []}


def _fmt(value):
    if number(value) is None:
        return "?"
    return f"{value:,.2f}".rstrip("0").rstrip(".") if value % 1 else f"{value:,.0f}"


def _when(stamp):
    return datetime.fromtimestamp(stamp).astimezone().strftime("%a %d %b %H:%M %Z") if stamp else "unknown"


def _reset_text(window):
    if window["reset"]:
        return _when(window["reset"])
    if window["opens_at_first_use"]:
        return "opens at first use"
    if window["rolling"] and window["width"]:
        return f"rolling {_fmt(window['width'] / 3600)} h"
    return "never" if window["period"] == "lifetime" else "unknown"


def _window_text(window):
    unit = "points" if window["unit"] == "points" else window["unit"]
    if not window["enabled"]:
        return (f"{window['label']} · off · {_fmt(window['used'])}/{_fmt(window['size'])} {unit}"
                f" · {_fmt(window['remaining'])} left"
                f" · reset {_reset_text(window)} · {window['basis']}")
    if window["kind"] == "cash" and window["period"] == "lifetime":
        return f"balance · {_fmt(window['remaining'])} {unit} left · reset never · {window['basis']} · {window['state'] or 'unknown'}"
    label = ("five-hour" if window["kind"] == "five_hour" else
             f"{window['model']} allowance" if window["kind"] == "model_allowance" else window["label"])
    lands = window["lands"]
    landing = ("?" if not lands else _fmt(lands[0]) + (f"–{_fmt(lands[1])}" if lands[1] != lands[0] else "") + "%")
    text = (f"{label} · {_fmt(window['used'])}/{_fmt(window['size'])} {unit}"
            f" [{_fmt(window['line'])}] · {landing}"
            f" · {_reset_text(window)} · {window['basis']} · {window['state'] or 'unknown'}")
    if window["kind"] == "five_hour":
        text += " · limit only"
    if window["kind"] == "model_allowance" and window["conversion"]:
        text += f" · 1/{_fmt(window['conversion']['ratio'])} of the weekly"
    if window["would_hold_new_launches"]:
        text += " · would hold new launches"
    if window.get("subscription_ceiling") is not None:
        text += f" · ceiling {_fmt(window['subscription_ceiling'])}%"
    return text


# @beacon[
#   id=allocator-status@render_status,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Renders all windows and binding markers in Dan's words plus each running program's typed one six and twenty-four hour burn; exposes missing readings wallets off and expiring room without inventing ladder permissions.,
# ]
def render_status(report):
    lines = [f"ALLOCATOR · {_when(report['as_of'])} · {len(report['programs'])} running programs · read-only",
             f"POOLS · used / size [{_fmt(report['landing_aim'] * 100)}% line] · lands if nothing changes"
             " · reset · basis · state · * = binding window",
             f"Claude: your {_fmt(report['claude_reserve_points_a_day'])} points a day held back across all logins; "
             f"OpenRouter: ${_fmt(report['openrouter_dollars_a_day'])} a day; wallets off."]
    for account in report["accounts"]:
        if not account["windows"]:
            lines.append(f"{account['id']} · {account['status'] or 'unavailable'} · room unknown")
        for window in account["windows"]:
            marker = "*" if window["id"] == account["binding"] else " "
            text = f"{account['id']}{marker} · {_window_text(window)}"
            peak = window.get("peak")
            if marker == "*" and peak:
                edge = peak.get("next_end") if peak.get("now") else peak.get("next_start")
                text += f" · peak ×{_fmt(peak['multiplier'])} {'until' if peak.get('now') else 'next'} {_when(edge)}"
            lines.append(text)
    expiring = []
    for w in report["windows"]:
        if (w["enabled"] and w["kind"] not in {"five_hour", "cash"} and w["reset"]
                and 0 < w["reset"] - report["as_of"] <= 86400 and w["lands"] and w["size"]):
            amount = w["size"] * max(0, w["aim"] - w["lands"][1] / 100)
            if amount:
                expiring.append(f"{w['account']} · {_fmt(amount)} {w['unit']} expire {_when(w['reset'])}: "
                                "at current burn; permissions not read")
    lines.extend(expiring)
    lines.append("PROGRAM BURN · totals over 1 / 6 / 24 h · role × model@level")
    for program in report["programs"]:
        lines.append(f"{program['words']} {program['program']} · {program['sessions']} active seats")
        if not program["burn_available"]:
            lines.append("  Burn unknown: no ledger rows for these running programs yet.")
        for burn in program["burn"]:
            values = " / ".join(_fmt(burn["amounts"][_lookback_label(k)]) for k in LOOKBACKS)
            unit = "USD API proxy, not subscription points" if burn["unit"] == "api_proxy_usd" else burn["unit"]
            lines.append(f"  {burn['pool']} · {burn['role']} · {burn['seat']} · {values} {unit} · {burn['basis']}")
    if not report["programs"]:
        lines.append("No running programs observed.")
    for note in report["notes"]:
        lines.append(f"Note: {note}")
    return "\n".join(lines) + "\n"


def write_status(report, directory=DEFAULT_OUT):
    """Write only this command's two output files; no confirmation and no timer."""
    directory = Path(directory).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in (("cockpit.txt", render_status(report)),
                       ("status.json", json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(text)
            temporary.replace(directory / name)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()


async def publish_status(handle, text, *, client_factory=None):
    """Only an explicit named-node request reaches Workflowy; tests inject a fake."""
    if client_factory is None:
        from oc_common import Workflowy
        client_factory = Workflowy
    async with client_factory(lightweight=True) as client:
        await client.call("node", "read", {"node_handle": handle})
        await client.call("node", "edit", {"node_handle": handle, "note": text})


def _read_status_inputs(args):
    """Reuse the launcher's owners, but do not require the old solver's rate table."""
    from oc_allocator import InputError, READ_TIMEOUT, _launch, _load_json
    jobs = {"usage": (args.usage, ["usage", "--json"]), "running": (args.running, ["view", "--running", "--json"])}
    result, notes = {}, []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {key: pool.submit(_load_json, path, f"--{key}") if path else pool.submit(_launch, command, READ_TIMEOUT)
                   for key, (path, command) in jobs.items()}
        for key, future in futures.items():
            try:
                result[key] = future.result()
            except InputError as error:
                result[key] = {}
                notes.append(f"{key} unread: {error}; available meters are still shown.")
    return result, notes


# @beacon[
#   id=allocator-status@status_command,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Runs allocator status with concurrent read-only meter and running snapshots writes the local cockpit and JSON on every run and publishes only to an explicitly named Workflowy node; sends no program action.,
# ]
def status_command(args):
    from oc_allocator import _ledger_settings
    inputs, notes = _read_status_inputs(args)
    report = build_status(inputs["usage"], inputs["running"], now=args.now, ledger_settings=_ledger_settings(),
                          agents_dir=args.agents_dir, notes=notes)
    write_status(report, args.out)
    if args.workflowy:
        try:
            asyncio.run(publish_status(args.workflowy, render_status(report)))
        except Exception as error:  # local outputs remain available if publishing fails
            print(f"Workflowy publish failed ({type(error).__name__}); local cockpit written.", file=sys.stderr)
            return 2
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
                     if args.json else render_status(report))
    return 0


def add_verb(verbs, read_options):
    parser = verbs.add_parser("status", help="show every pool window and running program's burn; act on nothing")
    read_options(parser)
    parser.add_argument("--json", action="store_true", help="print the structured cockpit")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="directory for cockpit.txt and status.json")
    parser.add_argument("--workflowy", metavar="HANDLE", help="also replace this named node's note with the render")
    parser.add_argument("--now", type=float, default=None, help="snapshot time as epoch seconds (fixtures)")
    parser.set_defaults(handler=status_command)
