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
CALIBRATION_FILE = "neon-manual-calibration.json"
MANUAL_STALE_AFTER = 15 * 60
MAX_FUTURE_SKEW = 300  # seconds; covers posture's preamble before neon_usage(now=now)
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


def _transcript(path, native, cached, *, include_checkpoints=False):
    """Read an exact hook-recorded file, reusing unchanged scalar-only parses."""
    path = Path(path)
    stat = path.stat()
    signature = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
    old = cached.get(str(path)) or {}
    if (old.get("signature") == signature and old.get("native") == native
            and (not include_checkpoints or "checkpoints" in old)):
        return old, True
    calls, checkpoints = {}, {}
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
    return {"signature": signature, "native": native, "calls": list(calls.values()),
            **({"checkpoints": list(checkpoints.values())} if include_checkpoints else {})}, False


# @beacon[
#   id=oc-usage-neon@read_calls,
#   slice_labels=opc-basic,opc-neon-usage,
#   kind=ast,
#   comment=Read hook-recorded native token scalars with conversation and step deduplication; strict meter reads include DONE and ERROR planners on known Neon models and admit tokenless ERROR_MESSAGE/SYSTEM rows while ledger recovery also retains separately typed checkpoints with unknown model, launch metadata and explicit partial-source errors, never transcript content.,
# ]
def read_calls(path, cache, *, partial=False, include_executions=False, include_checkpoints=False):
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
                "'$.cache_read_tokens', '$.output_tokens', '$.normalized.type', '$.normalized.source') "
                "FROM agy_records WHERE kind='native' AND "
                "((json_extract(body,'$.normalized.type')='PLANNER_RESPONSE' "
                "AND json_extract(body,'$.normalized.source')='MODEL')" +
                (" OR (json_extract(body,'$.normalized.type')='CHECKPOINT' "
                 "AND json_extract(body,'$.normalized.source')='SYSTEM')" if include_checkpoints else "") + ")"):
            native, step, model, status, created, fresh, cached, output, kind, origin = json.loads(encoded)
            try:
                if host not in executions or native != executions[host]["native"]:
                    raise api.ProviderError("Neon invocation and execution identities disagree")
                call = _call({"type": kind, "source": origin, "step_index": step,
                              "model": model, "status": status, "created_at": created,
                              "input_tokens": fresh, "cache_read_tokens": cached, "output_tokens": output}, native,
                             include_checkpoints=include_checkpoints)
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
#   comment=Share the scalar-only native file cache between the strict Neon estimate and token-ledger recovery; every read rechecks the host inventory and file identities, and incomplete recovery is returned with explicit errors rather than a fresh quota value.,
# ]
def read_history(*, path=None, cache_dir=api._CACHE_DEFAULT, force=False, partial=False,
                 include_executions=False, include_checkpoints=False):
    """Read token history and optional launch metadata without any native command or source write."""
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
        try:
            api._save(cache_path, {"schema": 1, "files": evidence["files"]})
        except OSError:
            evidence["cache_error"] = "The local scalar cache could not be saved; this read is not cached."
        return calls, evidence


def calibrate_reading(payload, calls):
    """Fit allowances from one hand-recorded Gemini bucket; never invoke its native reader."""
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
        if (type(remaining) not in (int, float) or not math.isfinite(remaining) or not 0 <= remaining < 1
                or reset is None or not reset - seconds <= observed < reset):
            raise api.ProviderError(f"The manual {identifier} fraction or reset cannot calibrate an allowance")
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


def _calibration(directory):
    path = directory / CALIBRATION_FILE
    try:
        result = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise api.ProviderError("The saved manual Neon calibration is unreadable") from None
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
#   comment=Import a hand-recorded Gemini Models fraction reset time and taker, fit n=1 allowances from known native calls in the exact reported windows, and save only the calibration; never run agy usage or schedule a quota read.,
# ]
def import_manual_reading(payload, *, cache_dir=api._CACHE_DEFAULT, path=None):
    """A deliberate local input, not an automated native quota command."""
    calls, _ = read_history(path=path, cache_dir=cache_dir)
    result = calibrate_reading(payload, calls)
    directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
    target = directory / CALIBRATION_FILE
    with api._locked(target):
        api._save(target, result)
    return result


# @beacon[
#   id=oc-usage-neon@parse_neon,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Price the host's pooled native calls into provisional or hand-calibrated five-hour and weekly estimates with explicit account uncertainty and reset provenance.,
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
        reset_sources[identifier] = basis
    notes = list(NOTES)
    data = {"estimated": True, "account_identity": "unknown",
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
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Read local token history and the saved hand calibration through the existing provider seam; failures yield unknown rather than fresh cached room.,
# ]
def _read_neon(*, now=None, cache_dir=api._CACHE_DEFAULT, path=None, force=False, **_):
    spec = api.PROVIDERS["neon"]
    account = api._account(label="host", active=None, binding="Account identity unknown; this host's Neon calls")
    try:
        calls, evidence = read_history(path=path, cache_dir=cache_dir, force=force)
        current = time.time() if now is None else now
        directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
        parsed = parse_neon(calls, current, _calibration(directory))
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


# @beacon[
#   id=oc-usage-neon@render_neon,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Render the pooled account-unknown estimate with its allowance and reset assumptions; no provider read or account action occurs.,
# ]
def render_neon(reading):
    lines = ["Neon · estimated · account identity unknown", *api.source_lines(reading)]
    if not reading.get("ok"):
        return lines + [str(reading.get("error") or "Usage is unknown")]
    from oc_usage import when
    for window in reading["windows"]:
        basis = ((reading.get("provider_data") or {}).get("reset_sources") or {}).get(window["id"])
        reset_label = "recorded reset" if basis == "Google hand reading" else "inferred reset"
        lines.append(f"   {window['label']}: {api.fmt_percent(window['percent_used'])} used "
                     f"· ${window['used']:.2f} / ${window['limit']:g} API value "
                     f"· {reset_label} {when(window['resets_at'])}")
    return lines


# @beacon[
#   id=oc-usage-neon@neon_usage,
#   slice_labels=opc-basic,opc-neon-usage,
#   kind=ast,
#   comment=Read the local Neon estimate on the existing subscription seam with provisional or hand-calibrated n=1 allowances and qualified recorded or inferred resets; count errored known-model planner debits, admit tokenless ERROR_MESSAGE/SYSTEM rows, exclude bounded post-clock calls as pending, preserve the manual reading's true age, fail unknown on bad or far-future sources, and never run a native quota command or alter a host.,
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
    parser.add_argument("--import-reading", type=Path,
                        help="import a hand-recorded Gemini Models reading; never invokes the native quota command")
    args = parser.parse_args()
    if args.import_reading:
        import_manual_reading(json.loads(args.import_reading.read_text()))
    result = neon_usage()
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else "\n".join(render_neon(result)))
