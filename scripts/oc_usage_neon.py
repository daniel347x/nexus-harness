"""Neon account observations and pooled history on the existing subscription-reader seam.

One durable hourly owner invokes the official current-login quota command. Its
observations retain public attribution and original clocks, never credentials.
The separate pooled diagnostic reads exact host-recorded transcript references
and immutable invocation rows. Unrecognized history is unknown, never zero.
Direct script execution shares this provider's module identity with later imports.
"""
from __future__ import annotations

import argparse
import copy
from contextlib import closing
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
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
NATIVE_INTERVAL = 3600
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
MODELS = {"gemini-4-neon", "gemini-4-neon-xhigh"}


def native_state(cache_dir=api._CACHE_DEFAULT):
    """Read saved quota observations only; account discovery never invokes the CLI."""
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


def _native_command():
    """Use the native host's canonical executable, independent of the caller's PATH, for quota only."""
    from claude_headless.antigravity import CLI
    env = {key: value for key, value in os.environ.items() if key not in {
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_ACCESS_TOKEN", "GEMINI_BASE_URL", "GOOGLE_GEMINI_BASE_URL"}}
    result = subprocess.run([CLI, "usage", "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, timeout=30, env=env)
    if result.returncode:
        raise api.ProviderError(f"The native quota command exited {result.returncode}; no diagnostic body was retained")
    return _quota_projection(json.loads(result.stdout))


def _quota_projection(value):
    """Keep quota containers and public scalar fields, never arbitrary native output."""
    scalar_fields = {"status", "name", "label", "title", "id", "type", "window", "email", "plan_tier",
                     "remaining_fraction", "remaining_amount", "reset_time", "reset_in_seconds", "disabled"}
    if isinstance(value, list):
        return [_quota_projection(row) for row in value if isinstance(row, (dict, list))]
    if not isinstance(value, dict):
        return None
    return {key: _quota_projection(item) if isinstance(item, (dict, list)) else item
            for key, item in value.items()
            if key.lower() not in {"token", "access_token", "refresh_token", "credentials", "authorization",
                                   "password", "secret", "path", "content"}
            and (isinstance(item, (dict, list)) or key in scalar_fields)}


# @beacon[
#   id=oc-usage-neon@parse_native_quota,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Project the official active-login usage response into Gemini quota windows and public account identity only; no native credentials or arbitrary response body are retained.,
# ]
def parse_native_quota(payload, observed_at):
    """Decode only the native Gemini bucket; preserve unknown identity and reset absence."""
    command = payload.get("command") if isinstance(payload, dict) else None
    data = command.get("data") if isinstance(command, dict) else None
    if not isinstance(data, dict):
        raise api.ProviderError("The native quota response has an unknown envelope")
    identity = data.get("email")
    for key in ("account", "user"):
        row = data.get(key)
        if not identity and isinstance(row, dict):
            identity = row.get("email")
    identity = identity.strip().lower() if isinstance(identity, str) and "@" in identity else None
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
        windows.append({"id": identifier, "label": identifier, "kind": kind, "seconds": seconds,
                        "unit": "percent", "used": (1 - fraction) * 100, "limit": 100,
                        "remaining": fraction * 100, "percent_used": (1 - fraction) * 100,
                        "resets_at": reset, "reset_semantics": "timestamp" if reset else "unknown",
                        "scope": "account", "model": None})
    return {"identity": identity, "observed_at": observed_at, "windows": windows,
            "plan": data.get("plan_tier") if isinstance(data.get("plan_tier"), str) else None}


# @beacon[
#   id=oc-usage-neon@refresh_native_quota,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Reserve the next provider-wide attempt in persistent state, then run the active-login quota command while holding the state lock; failed attempts retain prior observations and consume the same hour rather than creating a background poller.,
# ]
def refresh_native_quota(*, now=None, cache_dir=api._CACHE_DEFAULT, run=None):
    """Reserve every attempt for an hour; name a missing executable and retain prior observations on failure."""
    target = NATIVE_STATE if cache_dir is api._CACHE_DEFAULT else Path(cache_dir) / NATIVE_STATE.name
    with api._locked(target):
        state = native_state(cache_dir)
        clock = time.time() if now is None else now
        if state.get("error") == "The saved native quota state is unreadable":
            return state
        def publish(raw, observed_at):
            observed = parse_native_quota(raw, observed_at)
            declaration = state.get("response_declaration")
            if observed["identity"]:
                attribution = {"kind": "native_verified"}
            elif declaration:
                attribution = declaration
            else:
                attribution = {"kind": "unknown"}
            observed["attribution"] = attribution
            key = (observed["identity"] or (declaration.get("identity") or "declared:" + declaration["label"]
                                           if declaration else "unattributed"))
            state.setdefault("accounts", {})[key] = observed
            state.update(last_success_at=observed_at, last_observed_account=observed["identity"], error=None)
        if state.get("next_read_at", 0) > clock:
            # A corrected decoder can recover the already-read quota projection without another invocation.
            if state.get("response_observed_at", 0) > state.get("last_success_at", 0):
                try:
                    publish(state["response"], state["response_observed_at"])
                    api._save(target, state)
                except (KeyError, TypeError, ValueError, api.ProviderError):
                    pass
            return state
        state.update(last_attempt_at=clock, next_read_at=clock + NATIVE_INTERVAL, error=None)
        from oc_subscriptions import neon_declaration
        declaration = neon_declaration()
        api._save(target, state)  # A crash after this reservation still consumes the hour.
        try:
            raw = _quota_projection((run or _native_command)())
            observed_at = time.time() if now is None else now
            state.update(response=raw, response_observed_at=observed_at,
                         response_declaration=declaration if declaration == neon_declaration() else None)
            publish(raw, observed_at)
        except FileNotFoundError as error:
            state["error"] = (f"Native quota read failed (FileNotFoundError): executable {error.filename!r} "
                              "was not found; previous observations are retained")
        except Exception as error:
            state["error"] = f"Native quota read failed ({type(error).__name__}); previous observations are retained"
        api._save(target, state)
        return state


# @beacon[
#   id=oc-usage-neon@project_neon_reading,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Project cached native manual or pooled evidence at the viewing clock without advancing observation time; retain original windows and clear current figures only after recorded resets.,
# ]
def project_neon_reading(reading, now):
    """One freshness projection for CLI, normalized accounts and cached App readback."""
    result = copy.deepcopy(reading)
    data = result.setdefault("provider_data", {})
    measurement = data.get("measurement")
    if measurement not in ("native", "manual", "pooled_estimate"):
        return result
    observed = result.get("observed_at")
    if not isinstance(observed, (int, float)):
        return result
    age = max(0, now - observed)
    if measurement == "pooled_estimate":
        stale = bool(result.get("stale"))
    else:
        stale = age > (NATIVE_INTERVAL if measurement == "native" else MANUAL_STALE_AFTER)
    result.update(age_seconds=age, stale=stale or bool(result.get("error")),
                  status="stale" if stale or result.get("error") else "ok",
                  ok=not stale and not result.get("error"))
    data.update(observation_state=("pooled" if measurement == "pooled_estimate" else
                                   "historical" if result["stale"] else "current"), expired_windows=[])
    if not data.get("observed_windows"):
        data["observed_windows"] = copy.deepcopy(result.get("windows") or [])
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
#   comment=Reuse scalar parses for unchanged transcript identities; otherwise read and decode the complete recorded byte extent, leave an unfinished trailing row for later and retain deduplicated planner or optional checkpoint counts.,
# ]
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
#   comment=Scan retained host execution, receipt, source and native records, then reconcile transcript token scalars by conversation and step; strict estimates require complete evidence while ledger recovery can retain checkpoints, launch metadata and explicit source errors.,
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
#   comment=Recheck retained host rows and file identities on each read, reusing scalar parses for unchanged transcripts and rewriting the complete scalar cache; strict estimates and partial ledger recovery preserve distinct source-error semantics.,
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
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Read one persisted native or hand account observation through the existing provider seam, or the separate pooled host estimate; preserve source clocks and unknown identities without invoking quota or switching accounts.,
# ]
def _read_neon(*, now=None, cache_dir=api._CACHE_DEFAULT, path=None, force=False,
               account="host", identity=None, **_):
    """Read one account's cached evidence; only refresh_native_quota owns native invocations."""
    account = account or "host"
    identity = identity or _.get("credential_id")
    spec = api.PROVIDERS["neon"]
    stamp = api._account(label=account, identity=identity, active=None,
                         binding="Pooled host history; not a known login" if account == "host" else
                         "Native public identity" if identity else "Operator label; native identity unknown")
    try:
        current = time.time() if now is None else now
        directory = api.STATE_DIR if cache_dir is api._CACHE_DEFAULT else Path(cache_dir)
        state = native_state(cache_dir)
        if account != "host":
            candidates = [(state.get("accounts") or {}).get(identity or account),
                          (state.get("accounts") or {}).get("declared:" + account)]
            saved = max((row for row in candidates if row), key=lambda row: row["observed_at"], default=None)
            manual = _calibration(directory, identity or account)
            if manual and (not saved or manual["observed_at"] > saved["observed_at"]):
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
                                                account_identity="known" if identity else "operator_label",
                                                next_read_at=state.get("next_read_at"))
                return reading
            parsed = {"windows": saved["windows"], "plan": saved.get("plan"),
                      "provider_data": {"measurement": measurement, "estimated": False,
                                        "account_identity": ("operator_label" if measurement == "manual" else
                                                             (saved.get("attribution") or {}).get("kind", "unknown")),
                                        "attribution": saved.get("attribution") or {"kind": "operator_label"},
                                        "next_read_at": state.get("next_read_at"),
                                        "last_attempt_at": state.get("last_attempt_at"),
                                        "last_read_error": state.get("error"),
                                        "manual_reading": manual if measurement == "manual" else None},
                      "notes": ["Last observed quota only; Dan switches accounts through the native sign-in flow.",
                                "No non-active account selector is exposed by agy usage; no account rotation occurs."]}
            stamp["binding"] = ("Operator-declared attribution; native identity is not verified"
                                if (saved.get("attribution") or {}).get("kind") == "operator_declared" else
                                "Native quota observation; account identity unknown" if not identity else stamp["binding"])
            reading = api._success(spec, stamp, parsed, saved["observed_at"])
            reading["source"] = "native agy usage · cached account observation" if measurement == "native" else "manual · hand-imported account observation"
            return project_neon_reading(reading, current)
        calls, evidence = read_history(path=path, cache_dir=cache_dir, force=force)
        current = time.time() if now is None else now
        parsed = parse_neon(calls, current, _calibration(directory))
        parsed["provider_data"].update(next_read_at=state.get("next_read_at"), last_read_error=state.get("error"))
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


# @beacon[
#   id=oc-usage-neon@render_neon,
#   slice_labels=opc-neon-usage,
#   kind=ast,
#   comment=Render named native or hand observations with original clocks and room left, separately from pooled estimated equivalent room and unknown account evidence.,
# ]
def render_neon(reading):
    data = reading.get("provider_data") or {}
    kind = data.get("measurement", "unknown")
    label = (reading.get("account") or {}).get("label") or "host"
    lines = [f"Neon · {label} · " + ("pooled estimate · account identity unknown" if kind == "pooled_estimate" else
             f"{kind} · {data.get('observation_state', 'missing')}"), *api.source_lines(reading)]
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


api.register_provider({
    "id": "neon",
    "read": _read_neon, "render": render_neon, "source": SOURCE,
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
