"""Pure formatter for the proxy's own reported relay facts: at most one short factual marker per session.

Display only: nothing here waits, wakes, retries, applies duration thresholds, or decides a hang.
Every displayed field comes directly from the proxy payload's own reported values.
"""
from __future__ import annotations


def now_ms(payload) -> float | None:
    """The proxy's own clock in milliseconds when the payload reported one, else None."""
    payload = payload if isinstance(payload, dict) else {}
    now_val = payload.get("now")
    if isinstance(now_val, (int, float)) and not isinstance(now_val, bool):
        return float(now_val) * 1000
    observation = payload.get("observation")
    if isinstance(observation, dict):
        as_of = observation.get("as_of_ms")
        if isinstance(as_of, (int, float)) and not isinstance(as_of, bool):
            return float(as_of)
    return None


def ago(ms: float) -> str:
    """A short age: 45s, 12m, 2h05m."""
    seconds = max(0, int(ms // 1000))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"


def _streams(payload, session):
    payload = payload if isinstance(payload, dict) else {}
    streams = payload.get("streams")
    return [s for s in streams if isinstance(s, dict) and s.get("session_id") == session] if isinstance(streams, list) else []


def reply_kind(stream: dict) -> str:
    """'tool call', 'final' (text only) or 'unknown', from the proxy's own parse of the reply."""
    semantic = stream.get("semantic") or {}
    if not isinstance(semantic, dict) or not semantic.get("terminal_type"):
        return "unknown"
    return "tool call" if semantic.get("provider_call_ids") else "final"


# @beacon[
#   id=oc-relay@relay_marker,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Pure formatter of the proxy's own reported relay fields for the newest ended unresolved stream with zero duration thresholds, clock fallback, or hang inference.,
# ]
def relay_marker(payload, session: str, *, at_ms: float | None = None) -> str | None:
    """One short factual marker from the proxy's own reported fields, or None when nothing is unresolved.

    Emits raw proxy-phase/reply facts with zero duration thresholds or local-clock fallbacks.
    Returns None while a stream is actively in flight or when no ended stream is unresolved.
    """
    rows = _streams(payload, session)
    if any(s.get("relay_end_at_ms") is None and (s.get("retry") or {}).get("phase") != "retried" for s in rows):
        return None
    ended = [
        s for s in rows
        if isinstance(s.get("relay_end_at_ms"), (int, float)) and not isinstance(s.get("relay_end_at_ms"), bool)
    ]
    if not ended:
        return None
    newest = max(ended, key=lambda s: s["relay_end_at_ms"])
    if not (newest.get("unresolved") or newest.get("step_unresolved")):
        return None
    clock = at_ms if at_ms is not None else now_ms(payload)
    age_part = f" {ago(clock - newest['relay_end_at_ms'])} ago" if clock is not None else ""
    phase = newest.get("relay_phase")
    if phase not in (None, "normal_end"):
        return f"⚠ proxy relay_phase={phase}{age_part}"
    kind = reply_kind(newest)
    what = {"final": "final reply", "tool call": "tool-call reply"}.get(kind, "reply")
    status = "step_unresolved" if newest.get("step_unresolved") else "unresolved"
    return f"⚠ proxy {what} ended{age_part} ({status})"


def backoff_note(payload, session: str) -> str | None:
    """The short live-backoff note from the proxy's own retry state."""
    from oc_stream_status import retry_states
    states = [s for s in retry_states(payload, session) if s.get("phase") == "backoff"]
    if not states:
        return None
    s = states[0]
    more = f" (+{len(states) - 1} more)" if len(states) > 1 else ""
    return f"⏸ proxy backoff {s.get('attempt', '?')}/{s.get('max_retries', '?')} · next {s.get('next_in_s', '?')}s{more}"


def observer_note(payload) -> str | None:
    """One line when the proxy observer reports it is not observing."""
    if not isinstance(payload, dict):
        return None
    observation = payload.get("observation")
    if not isinstance(observation, dict) or not isinstance(payload.get("streams"), list):
        return "proxy observation unavailable (no stream status): relay markers cannot show"
    state = observation.get("worker_state")
    if state in ("observing", "starting"):
        return None
    codes = ", ".join(observation.get("coverage") or []) or f"observer_{state or 'unavailable'}"
    return f"proxy observation unavailable ({codes}): relay markers cannot show"


def info_lines(payload, session: str, *, full: bool = False) -> list[str]:
    """Library proxy formatter: retry lines, marker and observer note; full=True returns status_lines.

    This helper is not wired into the Room-backed seat info command.
    """
    from oc_stream_status import retry_lines, status_lines
    if full:
        return status_lines(payload, session)
    lines = retry_lines(payload, session)
    lines += [text for text in (relay_marker(payload, session), observer_note(payload)) if text]
    return lines


def relay_footer(lines, payload) -> list[str]:
    """A view's footer, once: the observer note when not observing, and the factual marker legend when shown."""
    footer = []
    note = observer_note(payload)
    if note:
        footer.append("note: " + note)
    if any("⚠ proxy " in line for line in lines):
        footer.append("⚠ = proxy reported an ended reply with unresolved status (raw proxy fact); "
                      "exact proxy facts: /_proxy/status?session=SID on the configured proxy")
    return footer


def relay_count(payload, session: str) -> int:
    """How many ended streams of this session carry unresolved or step_unresolved proxy flags."""
    return sum(
        1 for s in _streams(payload, session)
        if (s.get("unresolved") or s.get("step_unresolved"))
        and isinstance(s.get("relay_end_at_ms"), (int, float))
        and not isinstance(s.get("relay_end_at_ms"), bool)
    )
