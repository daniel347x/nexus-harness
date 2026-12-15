"""Read-only proxy observation transport and the shared seat/boom phase formatter.

No log parsing, native-history inference, work control or silence classifier.
The proxy's exact stream collection is the sole observation authority.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone


# @beacon[
#   id=opc-stream@read_status,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Authoritative proxy status read at http://127.0.0.1:4097/_proxy/status (no environment override, no timeout deadline) with explicit unavailable coverage; shared formatting attributes failed local and draining observers by epoch type location and clock.,
# ]
def read_status(session=None, *, base_url: str = "http://127.0.0.1:4097"):
    """One request against the fixed local proxy status endpoint; unavailable is not an empty/healthy inventory."""
    url = base_url.rstrip("/") + "/_proxy/status"
    if session is not None:
        url += "?" + urllib.parse.urlencode({"session": session})
    try:
        with urllib.request.urlopen(url) as response:
            payload = json.loads(response.read())
        if not isinstance(payload, dict):
            raise ValueError("status shape")
        return payload
    except Exception:
        return {"schema": 2, "streams": [], "sessions": {},
                "observation": {"worker_state": "unavailable", "coverage": ["proxy_unavailable"]}}


def clock_text(ms):
    try:
        return datetime.fromtimestamp(float(ms) / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return "unknown"


def format_retry(state):
    """Retain the established retry wording; exact exchange/attempt references are additive."""
    what = f"upstream {state.get('last_status') or 'connection error'} on {state.get('route')} {state.get('model') or ''}".rstrip()
    if state.get("phase") == "backoff":
        text = (f"⏸️  busy, proxy backoff: {what}, retry {state.get('attempt')}/{state.get('max_retries')}, next in "
                f"{state.get('next_in_s', '?')}s (not hung; keep waiting)")
    elif state.get("phase") == "recovered":
        text = f"↪️  proxy backoff over: recovered after {state.get('attempt')} attempts ({what})"
    elif state.get("phase") == "gave_up":
        text = f"❌ proxy gave up after {state.get('attempt')} attempts: {what}; the error went to OpenCode"
    else:
        text = f"proxy: {state.get('phase')} ({what})"
    if state.get("exchange_id"):
        text += f" · exchange {state['exchange_id']} / upstream attempt {state.get('proxy_attempt', '?')}"
    return text


def retry_states(payload, session):
    """Current attempt of every exchange, with a marked compatibility path for old proxy responses."""
    payload = payload or {}
    if isinstance(payload.get("streams"), list):
        current = {}
        for stream in payload["streams"]:
            if stream.get("session_id") != session:
                continue
            state = stream.get("retry")
            if not isinstance(state, dict):
                continue
            eid = stream.get("exchange_id")
            if eid not in current or stream.get("proxy_attempt", 0) > current[eid][0]:
                current[eid] = (stream.get("proxy_attempt", 0), state)
        now = payload.get("now")
        states = []
        for _, value in current.values():
            state = dict(value)
            if isinstance(now, (int, float)) and state.get("next_try_at"):
                state["next_in_s"] = max(0, round(state["next_try_at"] - now))
            states.append(state)
        return states
    if "phase" in payload:  # old in-process callers/tests, not a second live observation path
        return [payload]
    states = payload.get("sessions", payload)
    state = states.get(session) if isinstance(states, dict) else None
    return [state] if isinstance(state, dict) else []


def retry_lines(payload, session, *, since=None, only_backoff=False):
    result = []
    for state in retry_states(payload, session):
        if state.get("phase") in ("retried", "retrying"):
            continue
        if only_backoff and state.get("phase") != "backoff":
            continue
        if since is not None and state.get("phase") != "backoff" and state.get("updated", 0) < since:
            continue
        result.append(format_retry(state))
    return result


def format_stream(stream):
    """Separate physical/provider/tool/step facts, never a successful finish or a hang verdict."""
    identity = (f"call {stream['call_id']} / " if stream.get("call_id") else "")
    identity += f"exchange {stream.get('exchange_id', '?')} / upstream attempt {stream.get('proxy_attempt', '?')}"
    phase = stream.get("relay_phase")
    parts = ["relay ended" + (f" ({phase})" if phase not in (None, "normal_end") else ""), identity]
    step, attempt = stream.get("native_step"), stream.get("native_attempt")
    if step and attempt:
        parts += [f"native {step.get('assistant_message_id', '?')}@{attempt.get('start_event_id', '?')}",
                  f"provider phase {stream.get('provider_phase', 'unknown')}"]
        tools = stream.get("tools") or {}
        if tools.get("phase") == "unknown":
            parts.append("tools unknown")
        else:
            parts.append(f"tools {tools.get('streaming', 0)} streaming / {tools.get('running', 0)} running / "
                         f"{tools.get('completed', 0) + tools.get('error', 0)} settled")
        parts += [f"step {stream.get('step_phase', 'unknown')}", "native as of " + clock_text(stream.get("native_as_of_ms"))]
    else:
        parts.append("native step binding unavailable")
    if (stream.get("semantic") or {}).get("coverage") == "pending":
        parts.append("response parsing pending")
    parts += ["relay end " + clock_text(stream.get("relay_end_at_ms")), "as of " + clock_text(stream.get("as_of_ms"))]
    observer = stream.get("observer") or {}
    if observer.get("worker_state") == "failed" or observer.get("coverage"):
        parts.append(f"source epoch {observer.get('proxy_epoch', '?')} / pid {observer.get('proxy_pid', '?')} / observer {observer.get('worker_state', 'unknown')}")
    progress = observer.get("progress") or {}
    if progress.get("queued_jobs"):
        parts.append(f"source queued {progress['queued_jobs']} jobs / {progress.get('queued_bytes', 0)} bytes"
                     + f" · oldest pending {progress.get('oldest_pending_age_ms', 0)} ms")
    coverage = stream.get("coverage") or []
    parts += ["coverage " + (", ".join(coverage) if coverage else "observed"), "observation only"]
    return " · ".join(parts)


def observation_lines(payload, session):
    """Unresolved endings and safe error/progress qualification, never routine success or work control."""
    payload = payload or {}
    result = [format_stream(s) for s in payload.get("streams", []) if isinstance(s, dict) and
              s.get("session_id") == session and s.get("unresolved") and s.get("relay_end_at_ms") is not None]
    coverage = payload.get("observation")
    if not isinstance(coverage, dict) or not isinstance(payload.get("streams"), list):
        result.append("proxy observation unavailable · coverage legacy_or_missing_proxy_status · observation only")
    elif coverage.get("worker_state") not in ("observing", "starting") or coverage.get("coverage"):
        codes = coverage.get("coverage") or ["observer_" + str(coverage.get("worker_state") or "unavailable")]
        result.append("proxy observation unavailable/incomplete · coverage " + ", ".join(codes)
                       + " · as of " + clock_text(coverage.get("as_of_ms")) + " · observation only")
        failure = coverage.get("worker_failure")
        if isinstance(failure, dict):
            result[-1] += (" · cause " + str(failure.get("exception_type", "unknown")) + " at " + str(failure.get("location", "unknown"))
                           + " · failed " + clock_text(failure.get("failed_at_ms")))
    if isinstance(coverage, dict):
        failure = coverage.get("job_failure")
        if isinstance(failure, dict):
            result.append("proxy observation job error · cause " + str(failure.get("exception_type", "unknown"))
                + " at " + str(failure.get("location", "unknown")) + " · count " + str(failure.get("count", 0))
                + " · failed " + clock_text(failure.get("failed_at_ms")) + " · observation only")
        progress = coverage.get("progress") or {}
        if result and progress and (progress.get("queued_jobs") or coverage.get("recovering_needs") or failure):
            result.append(f"proxy observation progress · queued {progress.get('queued_jobs', 0)} jobs / {progress.get('queued_bytes', 0)} bytes"
                + f" · oldest pending {progress.get('oldest_pending_age_ms', 0)} ms · last consumed "
                + clock_text(progress.get("last_consumed_at_ms"))
                + f" · recovering needs {coverage.get('recovering_needs', 0)} · observation only")
        for source in coverage.get("sources", []):
            if source.get("session_ids") and session not in source["session_ids"]:
                continue
            if source.get("worker_state") != "failed" and not source.get("coverage"):
                continue
            result.append(f"proxy observer source epoch {source.get('proxy_epoch', '?')} / pid {source.get('proxy_pid', '?')}"
                          + " unavailable/incomplete · coverage " + ", ".join(source.get("coverage") or ["observer_failed"])
                          + " · as of " + clock_text(source.get("as_of_ms")) + " · observation only")
            failure = source.get("worker_failure")
            if isinstance(failure, dict):
                result[-1] += (" · cause " + str(failure.get("exception_type", "unknown")) + " at " + str(failure.get("location", "unknown"))
                                + " · failed " + clock_text(failure.get("failed_at_ms")))
            failure = source.get("job_failure")
            if isinstance(failure, dict):
                result[-1] += (" · job cause " + str(failure.get("exception_type", "unknown")) + " at " + str(failure.get("location", "unknown"))
                    + " · count " + str(failure.get("count", 0)) + " · failed " + clock_text(failure.get("failed_at_ms")))
    return result


def status_lines(payload, session):
    return retry_lines(payload, session) + observation_lines(payload, session)
