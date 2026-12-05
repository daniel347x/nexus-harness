"""Local Neon estimate on the subscription-reader seam; no native command or network read.

Read only the transcript references recorded by our host's hooks, corroborated by
its immutable invocation rows. The native transcript format is undocumented:
unrecognized data is unknown, never zero. Cached files contain token scalars only.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import quote

import oc_usage_api as api

HOST_DB = Path.home() / ".local/state/opencode-companion/claude-headless/host.sqlite3"
SOURCE = "estimated · native transcripts referenced by the host, corroborated by host invocation rows"
# Provisional Ultra $200 calibration, not a provider allowance: [ap:XFNFQR], [ap:5SXHJJ].
WINDOWS = (("5h", "rolling_5h", 18000, 330.0), ("weekly", "weekly", 604800, 1139.0))
PRICES = (3.0, 0.15, 15.0)  # USD per million fresh input, cache read, output (thinking included).
NOTES = [
    "Estimate, not Google's quota meter: Ultra $200 provisional API-value allowances are $330 per 5 hours "
    "and $1,139 weekly; fresh / cache read / output prices are $3 / $0.15 / $15 per million tokens.",
    "First-use anchors are reconstructed from our own retained completed calls; reset times are assumed.",
    "Account identity is unknown. Use outside our host is not counted, so this can read low. Manual account "
    "switches pool both accounts in these records, so this can read high. Dan switches accounts by hand.",
    "Only completed native model invocations count; an in-flight call and an unfinished trailing line are pending.",
    "Native compaction records are not planner invocations and are excluded; their quota debit is not calibrated.",
]
MODELS = {"gemini-4-neon", "gemini-4-neon-xhigh"}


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


def _call(row, native):
    """Extract only invocation identity, time and disjoint counts; never retain content."""
    if row.get("type") != "PLANNER_RESPONSE" or row.get("source") != "MODEL":
        return None
    if row.get("status") == "RUNNING":
        return None
    if any(row.get(key) is True for key in ("partial", "truncated", "content_truncated", "is_truncated")):
        raise api.ProviderError("Neon invocation explicitly reports incomplete data")
    if row.get("status") != "DONE" or row.get("model") not in MODELS:
        raise api.ProviderError("Neon invocation has an unknown completion or model")
    step, stamp = row.get("step_index"), _moment(row.get("created_at"))
    counts = [row.get(key) for key in ("input_tokens", "cache_read_tokens", "output_tokens")]
    if (not isinstance(native, str) or not native or type(step) is not int or step < 0 or stamp is None
            or any(type(n) is not int or n < 0 for n in counts)):
        raise api.ProviderError("Neon invocation has missing or invalid identity, timestamp or token counts")
    return {"native": native, "step": step, "at": stamp, "tokens": counts, "model": row["model"]}


def _merge(calls, row):
    key = row["native"], row["step"]
    if key in calls and calls[key] != row:
        raise api.ProviderError("Neon invocation observations disagree; estimate is unknown")
    calls[key] = row


def _transcript(path, native, cached):
    """Read an exact hook-recorded file, reusing unchanged scalar-only parses."""
    path = Path(path)
    stat = path.stat()
    signature = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
    old = cached.get(str(path)) or {}
    if old.get("signature") == signature and old.get("native") == native:
        return old, True
    calls = {}
    with path.open("rb") as stream:
        # Snapshot the current byte extent; a later append belongs to the next read.
        raw = stream.read(stat.st_size)
        current = os.fstat(stream.fileno())
    if (current.st_dev, current.st_ino) != (stat.st_dev, stat.st_ino) or len(raw) < stat.st_size:
        raise api.ProviderError("Neon transcript changed identity or shrank during the read")
    for line in raw.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break  # A native writer has not committed this last record yet.
        row = json.loads(line)
        if (not isinstance(row, dict) or row.get("type") not in
                {"USER_INPUT", "SYSTEM_MESSAGE", "GENERIC", "CHECKPOINT", "PLANNER_RESPONSE"}
                or not isinstance(row.get("source"), str)
                or (row["type"] == "PLANNER_RESPONSE" and row["source"] != "MODEL")):
            raise api.ProviderError("Neon transcript format is unknown")
        if row["type"] not in {"PLANNER_RESPONSE", "CHECKPOINT"} and any(
                row.get(key) not in (None, 0) for key in ("input_tokens", "cache_read_tokens", "output_tokens")):
            raise api.ProviderError("Neon transcript contains an unrecognized usage-bearing record")
        call = _call(row, native)
        if call is not None:
            _merge(calls, call)
    return {"signature": signature, "native": native, "calls": list(calls.values())}, False


# @beacon[
#   id=oc-usage-neon@read_calls,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read hook-recorded Neon transcript paths and token scalars with native-session and step deduplication; strict meter reads reject missing or conflicting evidence while ledger recovery retains known calls with explicit source errors and optional launch metadata, never transcript content.,
# ]
def read_calls(path, cache, *, partial=False, include_executions=False):
    """Read one host snapshot; partial ledger recovery never turns incomplete history into a quota reading."""
    calls, stored, sources, executions, possible, errors, rejected = {}, {}, [], {}, set(), [], set()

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
        for (host,) in db.execute(
                "SELECT DISTINCT host_uuid FROM agy_records WHERE kind='receipt' "
                "AND json_extract(body,'$.write_intent')=1 "
                "AND json_extract(body,'$.status') IS NOT 'not admitted'"):
            possible.add(host)
        for host, encoded in db.execute(
                "SELECT host_uuid, json_extract(body, '$.native_session_id', '$.path') "
                "FROM agy_records WHERE kind='source'"):
            native, source = json.loads(encoded)
            try:
                if not native or not source:
                    raise api.ProviderError("A host-observed Neon transcript reference is missing")
                if not isinstance(source, str) or not Path(source).is_absolute():
                    raise api.ProviderError("A host-observed Neon transcript reference is not an absolute path")
                if host not in executions or executions[host]["native"] != native:
                    raise api.ProviderError("Neon transcript and execution identities disagree")
            except api.ProviderError as error:
                issue(host, error)
                continue
            sources.append((host, native, source))
        for host, encoded in db.execute(
                "SELECT host_uuid, json_extract(body, '$.native_session_id', '$.normalized.step_index', "
                "'$.normalized.model', '$.status', '$.created_at', '$.input_tokens', "
                "'$.cache_read_tokens', '$.output_tokens') FROM agy_records WHERE kind='native' "
                "AND json_extract(body,'$.normalized.type')='PLANNER_RESPONSE' "
                "AND json_extract(body,'$.normalized.source')='MODEL'"):
            native, step, model, status, created, fresh, cached, output = json.loads(encoded)
            try:
                if host not in executions or native != executions[host]["native"]:
                    raise api.ProviderError("Neon invocation and execution identities disagree")
                call = _call({"type": "PLANNER_RESPONSE", "source": "MODEL", "step_index": step,
                              "model": model, "status": status, "created_at": created,
                              "input_tokens": fresh, "cache_read_tokens": cached, "output_tokens": output}, native)
                if call is not None:
                    possible.add(host)
                    _merge(stored, call)
            except api.ProviderError as error:
                if native and type(step) is int and (native, step) in stored:
                    rejected.add((native, step))
                issue(host, error)
    for host in possible - {host for host, _, _ in sources}:
        issue(host, api.ProviderError("A possibly submitted Neon execution has no recorded transcript; usage is unknown"))
    files, hits = {}, 0
    for host, native, source in sources:
        try:
            parsed, hit = _transcript(source, native, cache)
            files[source] = parsed
            hits += int(hit)
            for call in parsed["calls"]:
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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Share the scalar-only native file cache between the strict Neon estimate and token-ledger recovery; every read rechecks the host inventory and file identities, and incomplete recovery is returned with explicit errors rather than a fresh quota value.,
# ]
def read_history(*, path=None, cache_dir=api._CACHE_DEFAULT, force=False, partial=False, include_executions=False):
    """Read token history and optional launch metadata without any native command or source write."""
    directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
    cache_path = directory / "neon-native-scalars.json"
    with api._locked(cache_path):
        try:
            cache = json.loads(cache_path.read_text())
            cache = cache.get("files", {}) if cache.get("schema") == 1 and not force else {}
        except (OSError, ValueError, AttributeError):
            cache = {}
        calls, evidence = read_calls(path or HOST_DB, cache, partial=partial, include_executions=include_executions)
        try:
            api._save(cache_path, {"schema": 1, "files": evidence["files"]})
        except OSError:
            evidence["cache_error"] = "The local scalar cache could not be saved; this read is not cached."
        return calls, evidence


def parse_neon(calls, now):
    """Price native counts once and reconstruct explicitly assumed first-use windows."""
    priced = []
    for call in calls:
        if call["at"] > now:
            raise api.ProviderError("Neon invocation timestamp is in the future")
        usd = sum(n * rate for n, rate in zip(call["tokens"], PRICES)) / 1_000_000
        if usd > 0:
            priced.append((call["at"], usd, call["tokens"]))
    windows, rates, totals = [], {}, {}
    for identifier, kind, seconds, allowance in WINDOWS:
        start = None
        for stamp, _, _ in priced:
            if start is None or stamp >= start + seconds:
                start = stamp
        if start is None or now >= start + seconds:
            raise api.ProviderError(f"No completed Neon calls in the current {identifier} window; room is unknown")
        members = [(stamp, usd, tokens) for stamp, usd, tokens in priced if stamp >= start]
        used = sum(usd for _, usd, _ in members)
        percent = used / allowance * 100
        windows.append({
            "id": identifier, "label": f"{identifier} (estimated)", "kind": kind, "seconds": seconds,
            "unit": "usd", "used": used, "limit": allowance, "remaining": max(0, allowance - used),
            "percent_used": min(percent, 100), "resets_at": start + seconds,
            "reset_semantics": "timestamp", "scope": "account", "model": None,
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
    return {"windows": windows, "balances": [], "plan": "Ultra $200 (assumed)",
            "notes": list(NOTES), "provider_data": {
                "estimated": True, "account_identity": "unknown", "assumed_resets": True,
                "burn_per_hour": rates, "totals": totals, "calibration_source": "[ap:XFNFQR]",
            }}


def _read_neon(*, now=None, cache_dir=api._CACHE_DEFAULT, path=None, force=False, **_):
    current = time.time() if now is None else now
    spec = api.PROVIDERS["neon"]
    account = api._account(label="host", active=None, binding="Account identity unknown; this host's Neon calls")
    try:
        calls, evidence = read_history(path=path, cache_dir=cache_dir, force=force)
        parsed = parse_neon(calls, current)
        parsed["provider_data"].update({key: value for key, value in evidence.items() if key != "files"})
        reading = api._success(spec, account, parsed, current)
        reading["estimated"] = True
        if evidence.get("cache_error"):
            reading["notes"].append(evidence["cache_error"])
        return reading
    except Exception as error:  # one failed local source never becomes fresh room or an old estimate
        reading = api._base_reading(spec, account, f"Neon estimate unknown: {api._safe_error(error)}")
        reading["estimated"], reading["notes"] = True, list(NOTES)
        return reading


def render_neon(reading):
    lines = ["Neon · estimated · account identity unknown", *api.source_lines(reading)]
    if not reading.get("ok"):
        return lines + [str(reading.get("error") or "Usage is unknown")]
    from oc_usage import when
    for window in reading["windows"]:
        lines.append(f"   {window['label']}: {api.fmt_percent(window['percent_used'])} used "
                     f"· ${window['used']:.2f} / ${window['limit']:g} API value "
                     f"· assumed reset {when(window['resets_at'])}")
    return lines


# @beacon[
#   id=oc-usage-neon@neon_usage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read a basic local Neon quota estimate through the existing subscription seam using recorded native transcript references and provisional Ultra allowances; failures and empty windows are unknown, with no credential read native quota poll backend request or host mutation.,
# ]
def neon_usage(**kwargs):
    return api.read_provider("neon", **kwargs)


api.register_provider({
    "id": "neon", "registry_only": True,  # Explicit posture reader; ordinary usage enrolment is not part of this job.
    "read": _read_neon, "render": render_neon, "source": SOURCE,
    "capabilities": {
        "quota_kind": "windows", "read_usage": True, "renew": "none", "switch_modes": [],
        "running_account_semantics": "unknown", "switch_spends_quota": None, "at_limit": "unknown",
        "concurrency_limit": None, "model_families": ["antigravity/"],
    },
})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = neon_usage()
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else "\n".join(render_neon(result)))
