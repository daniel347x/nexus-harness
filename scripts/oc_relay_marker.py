"""The lean surfaces' reading of the proxy's relay facts: at most one short marker per session.

The proxy's status keeps every relay end it has not yet seen a native turn end for, so a busy session
carries one per model call of its current turn. The lean surfaces (the boom's running and recent rows,
every `seat wait` return, `seat info` by default) show at most one marker per session, and only when it
says something: the newest reply reached the proxy, nothing is streaming since, and the turn has stayed
open past the threshold for that kind of reply. That is the stall signature; a long tool after a
tool-call reply needs a longer quiet before it counts. The exact list stays one flag away
(`oc.sh seat info SID --relay`) and in the proxy's own `/_proxy/status`.

Display only: nothing here waits, wakes, retries or decides a hang.
"""
from __future__ import annotations

import time

# How long the turn may stay open after the newest reply reached the proxy before the marker shows.
TEXT_REPLY_S = 120      # a final text reply: the turn closes within seconds
UNKNOWN_REPLY_S = 300   # reply kind not parsed yet
TOOL_REPLY_S = 900      # a tool-call reply: the tool may run for minutes (a Conductor's wait runs up to ten)
ABNORMAL_S = 60         # the relay itself ended badly (write or read error)


def now_ms(payload) -> float:
    """The proxy's own clock when it gave one, else this machine's."""
    payload = payload if isinstance(payload, dict) else {}
    if isinstance(payload.get("now"), (int, float)):
        return float(payload["now"]) * 1000
    observation = payload.get("observation")
    if isinstance(observation, dict) and isinstance(observation.get("as_of_ms"), (int, float)):
        return float(observation["as_of_ms"])
    return time.time() * 1000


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
#   comment=The lean surfaces' one relay marker per session: shown only when the newest reply reached the proxy, nothing streams since and the turn stayed open past the threshold for that reply kind (final 2m · unknown 5m · tool call 15m · bad relay end 1m); else None. Display only.,
# ]
def relay_marker(payload, session: str, *, at_ms: float | None = None) -> str | None:
    """One short marker, or None when the facts say nothing.

    Nothing while a model call is streaming or in backoff, nothing once a native turn end follows the newest
    relay end, and nothing before the threshold for the newest reply's kind."""
    rows = _streams(payload, session)
    if any(s.get("relay_end_at_ms") is None and (s.get("retry") or {}).get("phase") != "retried" for s in rows):
        return None
    ended = [s for s in rows if isinstance(s.get("relay_end_at_ms"), (int, float))]
    if not ended:
        return None
    newest = max(ended, key=lambda s: s["relay_end_at_ms"])
    if not newest.get("unresolved"):
        return None
    age = (now_ms(payload) if at_ms is None else at_ms) - newest["relay_end_at_ms"]
    phase = newest.get("relay_phase")
    if phase not in (None, "normal_end"):
        return f"⚠ reply relay ended in {phase} {ago(age)} ago, turn still open" if age >= ABNORMAL_S * 1000 else None
    kind = reply_kind(newest)
    limit = {"final": TEXT_REPLY_S, "tool call": TOOL_REPLY_S}.get(kind, UNKNOWN_REPLY_S)
    if age < limit * 1000:
        return None
    what = {"final": "final reply", "tool call": "tool-call reply"}.get(kind, "reply")
    return f"⚠ {what} reached proxy {ago(age)} ago, turn still open"


def backoff_note(payload, session: str) -> str | None:
    """The short live-backoff note for a lean row (the full wording stays with `seat wait`)."""
    from oc_stream_status import retry_states
    states = [s for s in retry_states(payload, session) if s.get("phase") == "backoff"]
    if not states:
        return None
    s = states[0]
    more = f" (+{len(states) - 1} more)" if len(states) > 1 else ""
    return f"⏸ proxy backoff {s.get('attempt', '?')}/{s.get('max_retries', '?')} · next {s.get('next_in_s', '?')}s{more}"


def observer_note(payload) -> str | None:
    """One line for a whole view when the proxy observer is not observing, so a missing marker is not read as calm.
    Historical coverage codes (a restart gap, a replaced file) say nothing here; `seat info --relay` lists them."""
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
    """`seat info`'s proxy lines, printed before any native read. Default: live backoffs and retry outcomes of the
    last ten minutes, the one marker and the observer note; full=True (`--relay`): the exact list, every unresolved
    relay end and coverage line (oc_stream_status.status_lines)."""
    from oc_stream_status import retry_lines, status_lines
    if full:
        return status_lines(payload, session)
    lines = retry_lines(payload, session, since=now_ms(payload) / 1000 - 600)
    lines += [text for text in (relay_marker(payload, session), observer_note(payload)) if text]
    return lines


MARKER_KEY = "turn still open"


def relay_footer(lines, payload) -> list[str]:
    """A view's footer, once: the observer note when it is not observing, and the marker's key when one showed."""
    footer = []
    note = observer_note(payload)
    if note:
        footer.append("note: " + note)
    if any(MARKER_KEY in line for line in lines):
        footer.append("⚠ = the newest reply reached the proxy and the turn stayed open (a fact, not a hang verdict); "
                      "exact relay facts: oc.sh seat info SID --relay")
    return footer


def relay_count(payload, session: str) -> int:
    """How many relay ends of this session await a native turn end: the size of the exact list."""
    return sum(1 for s in _streams(payload, session) if s.get("unresolved") and s.get("relay_end_at_ms") is not None)
