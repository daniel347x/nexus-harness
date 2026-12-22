#!/usr/bin/env python3
"""oc_optimizer.py — the wall-clock optimizer on first-class engine facts (F4 §3.14.5).

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh optimizer start "[ap:ROOT]" [--mode clock|tower|veto] [--socket "[ap:PARENT]"] [--hot-list "[ap:H]"] [--note-file F] [--author-session SID] [--agent A] [--dry-run]
    bash …/oc.sh optimizer resume "[ap:ROOT]" --session ID --mode tower|veto [--socket "[ap:PARENT]"] [--note-file F] [--dry-run]
    bash …/oc.sh optimizer done "[ap:ROOT]" --hot-list "[ap:H]" --next 3h|none [--why-file F]
    bash …/oc.sh optimizer skip "[ap:ROOT]" --until 2026-12-05T03:00Z|4h|done --why-file F   ·   --clear
    bash …/oc.sh optimizer release "[ap:ROOT]" --session ID --why-file F
    bash …/oc.sh optimizer status ["[ap:ROOT]"] [--all] [--json]
    bash …/oc.sh optimizer once-over [--dry-run]
    bash …/oc.sh optimizer digest "[ap:ROOT]" [--since 2026-12-03T16:45Z] [--until 2026-12-04T13:40Z] [--json] [--out DIR]
    bash …/oc.sh optimizer install [--dry-run]

--socket is required for start and resume when Room.program has no recorded notes_ap;
otherwise the recorded pointer supplies the capture parent. It is not the new pass socket.
Veto starts and resumes also require non-empty --note-file input naming the draft or
remediation revision being judged.

Every declaration (`done`, `skip`, `skip_clear`, `release`) writes one row through
`engine.optimizer.store.record_pass_event`. Every read uses `Room` (`program`, `programs`,
`session`, `running_sessions`, `optimizer_passes`, `optimizer_program_summary`, `seat`,
`allocator`) and I-3 (`sessions.check_caller`, `sessions.holds`). A clock pass is identified
strictly by `sessions.row == "ANALYST.wallclock"` on an open session minus direct `release`
rows; Towers (`ANALYST.tower`) and vetoes (`ANALYST.veto`) never occupy the clock-pass slot.
Declarations (`next_at`, `skip`) are display-only and drive no doorbell or schedule.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import oc_tripwire  # noqa: E402 — after the path line above
from published_source import latest_published_root, stable_entry  # noqa: E402 — after the path line above

DIGEST_DIR = Path.home() / ".local/state/opencode-companion/optimizer"
LAUNCHER = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
KEEP_DIGESTS = 6                      # per program; older digest folders are pruned at each build
GAP_MS = 10 * 60 * 1000               # a primary-idle interval shorter than this is ordinary turn-taking
REPEAT_SESSIONS = 3                   # read or run by at least this many sessions = worth preparing once
PRIMARY_RULE = (
    "Primary/support split reads only recorded facts (typed assignment_purpose when supplied, "
    "recorded codebook row via allocator_providers.declared_rows() where IMPL.* is primary and other declared rows are support, "
    "then recorded role); parentage never classifies a session, and sessions with no recorded classification fact are counted `not known`. "
    "No socket title or Workflowy cache is consulted."
)
WF_READ_VERBS = {
    "read", "scry", "search", "point.read", "dock.peek", "dock.render", "dock.get_description",
    "estate", "run", "render", "sift", "render_tags", "render_search", "render_symbols", "render_nodes",
    "snippet", "ancestors",
}
WF_WRITE_VERBS = frozenset({
    "edit", "etch", "move", "complete", "uncomplete", "delete", "append_note", "prepend_note",
    "point.capture", "point.extract", "point.promote", "point.assign_id", "point.remove_id",
    "dock.create", "dock.update", "dock.promote", "dock.demote",
    "add", "remove", "rename", "batch", "purge.apply",
    "freeze", "unfreeze", "pin", "unpin",
})
WF_SEARCH_VERBS = frozenset({"search", "sift", "render_search"})
WF_READ_TRUNC_VERBS = frozenset({
    "read", "point.read", "dock.render", "dock.get_description", "estate", "run", "scry", "snippet",
})
FILE_READ_TOOLS = frozenset({"read_file", "read", "Read", "view", "view_file"})
PATH_CONSUME_TOOLS = frozenset({"read_file", "read", "Read", "view", "view_file", "run_command", "bash", "shell", "Bash"})
CLEANLINESS_PAGE_MIN_BYTES = 40 * 1024
CLEANLINESS_OWED_NOTE_BYTES = 10 * 1024
CLEANLINESS_ERROR_BURST_MIN = 3
CLEANLINESS_AT_OVERDUE_S = 600
FLEET_CLEANLINESS_WINDOW_S = 6 * 3600
_AGY_HEADER_RX = re.compile(r"^(?:(?:Created|Completed) At:[^\n]*\n)+")
_AGY_TRUNC_RX = re.compile(
    r"^The tool's output was truncated due to being too long\.\s+"
    r"You can find the full output in a file at file://(/[^\s'\"]+?/\.system_generated/steps/\d+/output\.txt)"
)
_MCP_UNKNOWN_RX = re.compile(r"""unknown tool:\s*["']mcp_workflowy""", re.IGNORECASE)
_INTERRUPTED_RX = re.compile(
    r"\[Tool call interrupted|Step was canceled|Command interrupted by the user|ERROR:\s*HANDOFF|\bexit(?: code)?\s+137\b",
    re.IGNORECASE,
)
_ECONN_RX = re.compile(r"ECONNRESET|socket hang up|Connection lost while reading", re.IGNORECASE)
_SHELL_GREP_RX = re.compile(r"(?:^|[;&|]\s*)(?:rg|grep|egrep|fgrep|diff|git\s+diff)\b")
_SHELL_EXIT1_RX = re.compile(r"^(?:Exit code 1\b|Command exited with code 1\b)", re.IGNORECASE)
NORMALIZE = (
    (re.compile(r"\bses_[0-9A-Za-z]{10,40}|\bcc-[0-9a-f-]{20,40}|\bagy-[0-9a-f-]{20,40}"), "‹session›"),
    (re.compile(r"\[ap:[0-9A-Za-z]{6}\]"), "‹ap›"),
    (re.compile(r"\b[0-9a-f]{7,40}\b"), "‹hash›"),
    (re.compile(r"\d+(?![A-Za-z\d])"), "N"),
    (re.compile(r"\s+"), " "),
)
SKIP_CMD_RX = re.compile(
    r"oc\.sh\s+(?:steer|ask|handoff|timer)\b|oc_seat\.sh\s+(?:wait|quick|resume|info)\b|"
    r"context_status|^\s*(?:cd\s+\S+\s*&&\s*)?(?:pwd|ls|git\s+(?:status|log|diff|rev-parse))\b"
)

ROW = "ANALYST.wallclock"             # clock pass birth row (F1 sessions.row)
TOWER_ROW = "ANALYST.tower"           # Tower birth row: never occupies the clock-pass slot
VETO_ROW = "ANALYST.veto"             # side-channel veto birth row: never occupies the clock-pass slot
LADDER = "wallclock_optimizers"       # seat ladders entry for clock passes, Towers, and once-over
MODES = ("clock", "tower", "veto")
MANUAL = "[ap:3XGMY1]"
CLEANLINESS_CLAUSE = "[ap:DP9V2W]"
VETO_LADDER = "side_channel_veto"
VETO_PAGE = "[ap:QBVKQP]"
NEXT_RANGE_S = (3600, 12 * 3600)      # `done --next` accepts 1h-12h, or none
ONCE_OVER_JOB = "job:oc-optimizer"    # listed timer-job actor in config/field_ownership.toml
ONCE_OVER_CUTOFF_S = 3600             # Dan [ap:MGS0KW]: once-over session 1-hour wall-clock cutoff
ONCE_OVER_MIN_PROGRAMS = 2            # once-over runs only when at least two programs are open
FLEET_KIND = "fleet-optimizer"
FLEET_DOCTRINE = HERE.parent / "agents" / "memory" / f"{FLEET_KIND}.md"
_DEFAULT_FLEET_DOCTRINE = FLEET_DOCTRINE
SEAT_SCRIPT = stable_entry("scripts/oc_seat.sh", origin=__file__)
AP_IN = re.compile(r"\[ap:([A-Z0-9]{6})\]")
SID = re.compile(
    r"\b(ses_[0-9A-Za-z]{10,40}|(?:cc|agy)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b"
)

SUPPORT_PURPOSES = frozenset({
    "support", "audit", "spec", "conductor", "manager", "helper", "housekeeping", "experiment",
})
PRIMARY_ROLES = frozenset({"worker", "implementer", "primary", "lead"})
SUPPORT_ROLES = frozenset({
    "conductor", "conductor_fork", "manager", "manager_fork", "helper", "inbox", "desk", "allocator",
    "wall-clock optimizer", "side-channel veto", "prompt author", "spec author", "auditor", "recon", "support",
})


# --------------------------------------------------------------------------------------------- formatting helpers


def _min(ms: float | int | None) -> float:
    return round((ms or 0) / 60000, 1)


def _at(ms: float | int | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ms / 1000)) if ms else "—"


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(ts)) if ts else None


def _span(seconds: float) -> str:
    minutes = int(abs(seconds) // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes} min"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _handle(text: str) -> str:
    cleaned = str(text or "").strip()
    if re.fullmatch(r"\[ap:[0-9A-Za-z]{6}\]", cleaned):
        return f"[ap:{cleaned[4:-1].upper()}]"
    return f"[ap:{cleaned.upper()}]" if re.fullmatch(r"[0-9A-Za-z]{6}", cleaned) else cleaned


def _core(program: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", str(program or "").replace("[ap:", "")) or "program"


def _title(name: str) -> str:
    text = AP_IN.sub("", name or "")
    text = re.sub(r"(?:\s+#[\w-]+)+\s*$", "", text)
    return re.sub(r"^\s*(?:⚡\s*QUICK PROGRAM|PROGRAM)\s*·\s*", "", text).strip()


def _read_text(path: str | None) -> str | None:
    if not path:
        return None
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


def parse_duration(text: Any) -> int | None:
    """`3h`, `90m`, `2h30m`, `3.5h` -> seconds, or None."""
    t = str(text or "").strip().lower().replace(" ", "")
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+)m(?:in)?)?", t)
    if not t or not m or not (m[1] or m[2]):
        return None
    return int(float(m[1] or 0) * 3600 + int(m[2] or 0) * 60)


def parse_time(text: Any, now: float) -> float | None:
    """A duration from now (`4h`), or a UTC ISO timestamp (`2026-12-05T03:00Z`) -> epoch seconds."""
    seconds = parse_duration(text)
    if seconds is not None:
        return now + seconds
    from datetime import datetime, timezone
    try:
        when = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def _iso_to_ms(text: str) -> int:
    """Parse an ISO-8601 timestamp into UTC epoch milliseconds (raises ValueError on invalid text)."""
    from datetime import datetime, timezone

    raw = str(text or "").strip()
    if not raw:
        raise ValueError("empty ISO timestamp")
    when = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("z", "+00:00"))
    return int((when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp() * 1000)


# --------------------------------------------------------------------------------------------- store & Room helpers


def _open_store_and_room(*, store: Any = None, room: Any = None, read_only: bool = False) -> tuple[Any, Any, bool]:
    from engine.room import Room
    from engine.store import Store

    if room is not None:
        return room.store, room, False
    if store is not None:
        return store, Room.over(store), False
    if read_only:
        opened_room = Room.open()
        return opened_room.store, opened_room, True
    opened = Store.open()
    return opened, Room.over(opened), True


def _close_if_owned(store: Any, owned: bool) -> None:
    if owned and store is not None:
        store.close()


def _room_error(answer: Mapping[str, Any], default: str) -> str:
    err = answer.get("error")
    if isinstance(err, Mapping):
        code = err.get("code") or answer.get("code") or "room_error"
        msg = err.get("message") or answer.get("message") or default
        return f"{code}: {msg}"
    code = answer.get("code")
    msg = answer.get("message")
    if code or msg:
        return f"{code or 'room_error'}: {msg or default}"
    return default


def _require_holder(
    store: Any,
    program: str,
    *,
    caller: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """I-3 read-snapshot preflight: delegate to core sessions.check_program_authority_snapshot (admitting program:<P>, role:primary, or active open desk-run; standing role:desk excluded)."""
    from engine.state import sessions

    return sessions.check_program_authority_snapshot(
        store,
        program,
        caller=caller,
        env=env,
        allow_desk_run=True,
        allow_role_desk=False,
    )


def _read_program(room: Any, program: str) -> dict[str, Any]:
    answer = room.program(program, live=False)
    if not isinstance(answer, Mapping) or answer.get("ok") is not True or not isinstance(answer.get("data"), dict):
        raise RuntimeError(_room_error(answer if isinstance(answer, Mapping) else {}, f"program {program} unreadable"))
    return answer["data"]


def _expand_program_exclusions(exclusions: Any) -> set[str]:
    if not exclusions:
        return set()
    rules: Mapping[str, Any] = {}
    if any(isinstance(entry, str) and entry.startswith("rule:") for entry in exclusions):
        import allocator_providers

        data = allocator_providers.load_provider_data()
        raw_rules = data.get("rules") if isinstance(data, Mapping) else None
        if not isinstance(raw_rules, Mapping):
            raise RuntimeError("not_proved: provider catalog lacks rules table to expand program exclusions")
        rules = raw_rules
    expanded: set[str] = set()
    for entry in exclusions:
        if not isinstance(entry, str) or not entry.strip():
            continue
        item = entry.strip()
        if item.startswith("rule:"):
            rule_name = item[len("rule:"):]
            members = rules.get(rule_name)
            if not isinstance(members, list):
                raise RuntimeError(f"not_proved: exclusion rule {item!r} is not declared in provider catalog")
            for fam in members:
                if fam:
                    expanded.add(str(fam))
        else:
            expanded.add(item)
    return expanded


def _read_allocator(room: Any, program: str, prog_row: Mapping[str, Any]) -> tuple[dict[str, Any] | None, set[str]]:
    """Read Room.allocator(P) and combine with programs.excluded_families; fail loudly on unreadable store."""
    exclusions = _expand_program_exclusions(prog_row.get("excluded_families"))
    answer = room.allocator(program)
    if not isinstance(answer, Mapping):
        raise RuntimeError(f"allocator policy unreadable for {program}")
    if answer.get("ok") is True and isinstance(answer.get("data"), dict):
        data = answer["data"]
        closed = {str(f) for f in (data.get("closed_families") or ()) if f} | exclusions
        return data, closed
    code = answer.get("code") or ((answer.get("error") or {}).get("code") if isinstance(answer.get("error"), Mapping) else None)
    if code == "not_found":
        return None, exclusions
    raise RuntimeError(_room_error(answer, f"allocator policy unreadable for {program}"))


def _allocator_line(allocator: dict[str, Any] | None, closed: set[str] | Any) -> str:
    data = allocator if isinstance(allocator, dict) else {}
    bits = [f"state {data.get('state') or 'unknown'}"]
    if _number(data.get("lines_cap")) is not None:
        bits.append(f"lines cap {data['lines_cap']}")
    if data.get("line_summary"):
        bits.append(" ".join(str(data["line_summary"]).split())[:300])
    if data.get("updated_by"):
        bits.append(f"set by {data['updated_by']}")
    bits.append("closed: " + (", ".join(sorted(closed)) or "none"))
    return " · ".join(bits)


# --------------------------------------------------------------------------------------------- digest (recorded facts only)


def _union(spans: list[list[int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for a, b in sorted(s for s in spans if s[0] is not None and s[1] is not None and s[1] >= s[0]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def is_pass_session(session: Mapping[str, Any] | None, target: Mapping[str, Any] | None = None) -> bool:
    """True strictly when a session's recorded `row` is one of the optimizer's rows."""
    for source in (session, target):
        if isinstance(source, Mapping) and source.get("row") in (ROW, TOWER_ROW, VETO_ROW):
            return True
    return False


# @beacon[
#   id=oc-optimizer@classify_session,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Classify a digest session strictly from recorded facts: explicit assignment_purpose when supplied, then recorded codebook row via allocator_providers.declared_rows() (IMPL.* primary, any other declared row support, undeclared not known), then recorded role; parentage never classifies a session.,
# ]
def classify_session(session: Mapping[str, Any], parent: str | None = None) -> tuple[str, str]:
    """Classify a digest session strictly from recorded facts -> ('primary'|'support'|'not known', why)."""
    import allocator_providers

    _ = parent  # parentage records launcher lineage, never helper/support status ([ap:IHRJ71])
    purpose = session.get("assignment_purpose")
    if isinstance(purpose, str) and purpose.strip():
        p = purpose.strip().lower()
        if p == "implementation":
            return "primary", "assignment_purpose implementation"
        if p in SUPPORT_PURPOSES:
            return "support", f"assignment_purpose {p}"
        return "not known", f"assignment_purpose {p}"
    row = session.get("row")
    if isinstance(row, str) and row.strip():
        r = row.strip()
        if r.startswith("IMPL."):
            return "primary", f"row {r}"
        if r in allocator_providers.declared_rows():
            return "support", f"row {r}"
        return "not known", f"row {r}"
    role = session.get("role")
    if isinstance(role, str) and role.strip() and role.strip().upper() != "UNKNOWN":
        norm = role.strip().lower()
        if norm in PRIMARY_ROLES:
            return "primary", f"role {role.strip()}"
        if norm in SUPPORT_ROLES:
            return "support", f"role {role.strip()}"
    return "not known", "not known (no recorded role or row)"


def is_primary(session: Mapping[str, Any], parent: str | None) -> bool:
    """True iff recorded facts classify `session` as a primary worker."""
    return classify_session(session, parent)[0] == "primary"


def _steps(session: Mapping[str, Any]) -> list[list[int]]:
    return [[r["start"], r["end"]] for r in session.get("step_details") or [] if r.get("wall_ms") is not None]


def critical_path(
    sessions_list: list[dict[str, Any]],
    parents: Mapping[str, str | None],
    since: int | None,
    until: int | None,
) -> dict[str, Any]:
    """Primary-idle intervals >= GAP_MS and what else ran during them, from recorded session facts."""
    primary = [s for s in sessions_list if is_primary(s, parents.get(s["sid"]))]
    not_known = [s["sid"] for s in sessions_list if classify_session(s, parents.get(s["sid"]))[0] == "not known"]
    busy = _union([x for s in primary for x in _steps(s)])
    all_steps = [x for s in sessions_list for x in _steps(s)]
    start = since or min((a for a, _b in all_steps), default=None)
    end = until or max((b for _a, b in all_steps), default=None)
    if start is None or end is None:
        return {
            "primary_sessions": [s["sid"] for s in primary],
            "not_known_sessions": not_known,
            "elapsed_ms": 0,
            "gaps": [],
            "idle_ms": 0,
        }
    cuts: list[list[int]] = []
    cursor = start
    for a, b in busy + [[end, end]]:
        a, b = max(a, start), min(b, end)
        if a - cursor >= GAP_MS:
            cuts.append([cursor, a])
        cursor = max(cursor, b)
    gaps = []
    for a, b in cuts:
        others: dict[str, int] = defaultdict(int)
        for s in sessions_list:
            for x, y in _steps(s):
                lo, hi = max(a, x), min(b, y)
                if hi > lo:
                    label = s.get("role") if s.get("role") not in (None, "", "UNKNOWN") else s.get("row")
                    others[str(label or "not known")] += hi - lo
        gaps.append({
            "start": a,
            "end": b,
            "ms": b - a,
            "others": {k: v for k, v in sorted(others.items(), key=lambda kv: -kv[1])},
        })
    busy_ms = sum(min(b, end) - max(a, start) for a, b in busy if min(b, end) > max(a, start))
    return {
        "primary_sessions": [s["sid"] for s in primary],
        "not_known_sessions": not_known,
        "start": start,
        "end": end,
        "elapsed_ms": end - start,
        "primary_busy_ms": busy_ms,
        "idle_ms": sum(g["ms"] for g in gaps),
        "gaps": gaps,
    }


def transitions(sessions_list: list[dict[str, Any]], parents: Mapping[str, str | None]) -> list[dict[str, Any]]:
    """Primary worker to primary worker transitions when no earlier primary remained running."""
    spans = sorted(
        (min(a for a, _b in st), max(b for _a, b in st), s["sid"])
        for s in sessions_list
        if is_primary(s, parents.get(s["sid"])) and (st := _steps(s))
    )
    out = []
    for n, (start, _end, sid) in enumerate(spans):
        before = spans[:n]
        if before and all(b < start for _a, b, _s in before):
            prev = max(before, key=lambda p: p[1])
            out.append({"from": prev[2], "to": sid, "start": prev[1], "end": start, "ms": start - prev[1]})
    return out


def repetition(sessions_list: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Reads and commands repeated across sessions."""
    reads: dict[str, dict[str, Any]] = defaultdict(lambda: {"sessions": set(), "count": 0})
    cmds: dict[str, dict[str, Any]] = defaultdict(lambda: {"sessions": set(), "count": 0})
    for s in sessions_list:
        for calls in s.get("step_calls") or []:
            for c in calls:
                tool = c.get("tool") or ""
                key = None
                if tool.startswith("wf.") and c.get("verb") in WF_READ_VERBS and c.get("h"):
                    key = "workflowy " + " ".join(sorted(set(c["h"].values())))
                elif tool in ("read", "view") and c.get("path"):
                    key = "file " + c["path"]
                if key:
                    reads[key]["sessions"].add(s["sid"])
                    reads[key]["count"] += 1
                if tool in ("shell", "bash") and c.get("cmd") and not SKIP_CMD_RX.search(c["cmd"]):
                    text = c["cmd"].strip().splitlines()[0][:400]
                    for rx, sub in NORMALIZE:
                        text = rx.sub(sub, text)
                    entry = cmds[text.strip()[:160]]
                    entry["sessions"].add(s["sid"])
                    entry["count"] += 1
                    entry["tests"] = entry.get("tests") or bool(c.get("test_work"))

    def top(table: dict[str, dict[str, Any]], minimum_sessions: int) -> list[dict[str, Any]]:
        rows = [
            {"what": k, "sessions": len(v["sessions"]), "count": v["count"], **({"tests": True} if v.get("tests") else {})}
            for k, v in table.items()
            if len(v["sessions"]) >= minimum_sessions or v["count"] >= 2 * minimum_sessions
        ]
        return sorted(rows, key=lambda r: (-r["sessions"], -r["count"]))[:25]

    return {"reads": top(reads, REPEAT_SESSIONS), "commands": top(cmds, REPEAT_SESSIONS)}


def session_rows(sessions_list: list[dict[str, Any]], parents: Mapping[str, str | None]) -> list[dict[str, Any]]:
    rows = []
    for s in sessions_list:
        side = s.get("test_side") or {}
        calls = s.get("step_calls") or []
        tooled = [c for c in calls if c]
        classification, why = classify_session(s, parents.get(s["sid"]))
        rows.append({
            "sid": s["sid"],
            "role": s.get("role"),
            "row": s.get("row"),
            "backend": s.get("backend"),
            "classification": classification,
            "primary": classification == "primary",
            "primary_by": why,
            "title": (s.get("title") or "")[:90],
            "wall_min": _min(s.get("wall_ms")),
            "active_min": _min(s.get("active_ms")),
            "test_min": _min(side.get("test_ms")),
            "mixed_min": _min(side.get("mixed_ms")),
            "product_min": _min(side.get("product_ms")),
            "steps": s.get("steps"),
            "single_tool_share": round(sum(len(c) == 1 for c in tooled) / len(tooled), 2) if tooled else None,
            "test_tools_min": _min((s.get("tool_execution") or {}).get("tests")),
            "background_tests": {
                k: (s.get("background_tests") or {}).get(k) for k in ("matched", "unmatched")
            } | {"elapsed_min": _min((s.get("background_tests") or {}).get("elapsed_ms"))},
        })
    return sorted(rows, key=lambda r: (not r["primary"], r["classification"] == "not known", -r["active_min"]))


def _meta_now(program: str, *, room: Any = None) -> str:
    """Live program summary read strictly from Room (no oc_meta subprocess, no deadlines)."""
    store, active_room, owned = _open_store_and_room(room=room, read_only=True)
    try:
        prog_ans = active_room.program(program, live=False)
        if not isinstance(prog_ans, Mapping) or prog_ans.get("ok") is not True:
            return f"(unreadable: {_room_error(prog_ans if isinstance(prog_ans, Mapping) else {}, 'program unreadable')})"
        p = prog_ans["data"]
        lines = [
            f"{p.get('id')} · {p.get('kind') or 'not recorded'} · lifecycle={p.get('lifecycle') or 'not recorded'} · "
            f"lead={p.get('lead') or 'none'} · title={_title(p.get('title') or '') or '—'}",
        ]
        try:
            import oc_telemetry as T

            open_items = T._unwrap_room_items(
                active_room.running_sessions(program=program, live=False),
                f"Room.running_sessions(program={program})",
            )
            lines.append(f"Running sessions: {len(open_items)}")
            for s in open_items[:40]:
                lines.append(
                    f"  - {s['id']} · role={s.get('role') or 'not known'} · row={s.get('row') or 'none'} · "
                    f"engine={s.get('engine') or '?'}"
                )
        except Exception as exc:  # noqa: BLE001 — display-only section names the read failure plainly
            lines.append(f"Running sessions: not known: {exc}")
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001 — display-only section names the read failure plainly
        return f"(unreadable: {type(exc).__name__}: {exc})"
    finally:
        _close_if_owned(store, owned)


# --------------------------------------------------------------------------------------------- cleanliness checks (Room + snapshot + transcript evidence)


def _fmt_kib(nbytes: int | None) -> str:
    if nbytes is None:
        return "not known"
    if nbytes >= 1024 * 1024:
        return f"{nbytes / (1024 * 1024):.2f} MiB"
    if nbytes >= 1024:
        return f"{nbytes / 1024:.1f} KiB"
    return f"{nbytes} B"


def _is_wf_tool(name: str) -> bool:
    low = (name or "").lower()
    return low.startswith(("wf.", "workflowy_", "mcp_workflowy_", "mcp__workflowy__"))


def _wf_verb_and_params(inp: Any) -> tuple[str | None, dict[str, Any]]:
    if not isinstance(inp, Mapping):
        return None, {}
    verb = inp.get("verb") if isinstance(inp.get("verb"), str) and inp.get("verb").strip() else None
    params = inp.get("params") if isinstance(inp.get("params"), Mapping) else inp
    return verb, dict(params)


def _wf_target_handle(params: Mapping[str, Any]) -> str | None:
    for key in ("node_handle", "dock_handle", "root_handle", "parent_handle", "source_handle", "handle", "target"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _tool_target_label(name: str, inp: Any) -> str:
    if _is_wf_tool(name):
        verb, params = _wf_verb_and_params(inp)
        tgt = _wf_target_handle(params)
        bits = [b for b in (verb, tgt) if b]
        return " ".join(bits) if bits else name
    if isinstance(inp, Mapping):
        for key in ("Path", "path", "file_path", "CommandLine", "command", "cmd", "query"):
            val = inp.get(key)
            if isinstance(val, str) and val.strip():
                return " ".join(val.strip().split())[:80]
    return ""


def _snapshot_wfsize(room: Any) -> dict[str, Any]:
    """Read the manifest-named disk snapshot once via oc_archive.measure_cache + oc_wfsize.measure_records."""
    try:
        import oc_archive
        import oc_wfsize

        runtime = oc_archive.runtime_path()
        cache = oc_archive.measure_cache(runtime, include_nodes=True, room=room)
        if cache.get("status") in ("missing", "changed_during_read") and (cache.get("source") or {}).get("snapshot"):
            cache = oc_archive.measure_cache(runtime, include_nodes=True, room=room)
        if "node_records" not in cache:
            return {"error": f"snapshot {cache.get('status')}: {cache.get('detail') or 'unavailable'}"}
        nodes = cache.pop("node_records")
        wf = oc_wfsize.measure_records(nodes, room=room)
        return {
            "error": None,
            "snapshot_timestamp": cache.get("snapshot_timestamp"),
            "nodes": {row["id"]: row for row in nodes},
            "wf": wf,
        }
    except Exception as exc:  # noqa: BLE001 — degrade visibly to not known
        return {"error": f"{type(exc).__name__}: {exc}"}


def _node_frozen_in_program(node_id: str, prog_nodes_by_id: Mapping[str, Mapping[str, Any]], cache: dict[str, bool]) -> bool:
    """Display-only snapshot tag check via nexus_vocab.trailing_tags along program ancestors (not freeze-register authority)."""
    if node_id in cache:
        return cache[node_id]
    import nexus_vocab

    chain: list[str] = []
    seen: set[str] = set()
    cur: str | None = node_id
    frozen = False
    while cur and cur in prog_nodes_by_id and cur not in seen:
        if cur in cache:
            frozen = cache[cur]
            break
        seen.add(cur)
        chain.append(cur)
        tags = {t.casefold() for t in nexus_vocab.trailing_tags(prog_nodes_by_id[cur].get("name"))}
        if "frozen" in tags:
            frozen = True
            break
        cur = prog_nodes_by_id[cur].get("parent_id")
    for cid in chain:
        cache[cid] = frozen
    return frozen


def _unwrap_room_data(
    resp: Any,
    op: str,
    *,
    allow_not_found: bool = False,
) -> Mapping[str, Any] | None:
    """Unwrap one Room data envelope via oc_telemetry._room_error; only explicit not_found returns None when allowed."""
    import oc_telemetry as T

    if isinstance(resp, Mapping) and resp.get("ok") is True and isinstance(resp.get("data"), Mapping):
        return resp["data"]
    if allow_not_found and isinstance(resp, Mapping) and resp.get("ok") is False:
        err = resp.get("error")
        if isinstance(err, Mapping) and err.get("code") == "not_found":
            return None
    raise T._room_error(resp, op)


def _program_arrival_cleanliness(
    program: str,
    room: Any,
    *,
    snap: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Check 1: arrival-body, ConductorState (_state_record), Card, open Owed, and large non-#frozen pages."""
    import oc_telemetry as T
    import oc_view_story

    out: dict[str, Any] = {
        "program": program,
        "kind": None,
        "seat_number": None,
        "program_error": None,
        "snapshot_timestamp": None,
        "snapshot_error": None,
        "root_in_snapshot": None,
        "root_bytes": None,
        "state_handle": None,
        "state_bytes": None,
        "state_error": None,
        "brief_handle": None,
        "brief_bytes": None,
        "skyview_handle": None,
        "skyview_bytes": None,
        "card_present": None,
        "card_bytes": None,
        "card_error": None,
        "open_owed_count": None,
        "open_owed_bytes": None,
        "max_owed_bytes": None,
        "max_owed_id": None,
        "owed_error": None,
        "large_pages": [],
        "frozen_large_count": 0,
    }
    try:
        prog = _unwrap_room_data(room.program(program, live=False), f"Room.program({program})")
        assert prog is not None
        out["kind"] = prog.get("kind")
        lead_state = prog.get("lead_state") if isinstance(prog.get("lead_state"), Mapping) else {}
        out["seat_number"] = lead_state.get("seat_number")
        out["brief_handle"] = prog.get("brief")
        out["skyview_handle"] = prog.get("skyview")
    except Exception as exc:  # noqa: BLE001 — failed Room reads stay explicitly not known
        out["program_error"] = str(exc)

    try:
        cdata = _unwrap_room_data(room.card(program), f"Room.card({program})", allow_not_found=True)
        if cdata is None:
            out["card_present"] = False
            out["card_bytes"] = 0
        else:
            out["card_present"] = True
            out["card_bytes"] = sum(
                len((cdata.get(k) or "").encode("utf-8"))
                for k in ("purpose_text", "progress_text", "result_text")
                if isinstance(cdata.get(k), str)
            )
    except Exception as exc:  # noqa: BLE001 — failed Room reads stay explicitly not known
        out["card_error"] = str(exc)

    try:
        owed_count = 0
        owed_bytes = 0
        max_owed = 0
        max_owed_id = None
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            items, has_more, next_cursor = T._unwrap_room_page(
                room.owed(program=program, state="open", limit=100, cursor=cursor),
                f"Room.owed(program={program})",
            )
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                b = len(str(item.get("text") or "").encode("utf-8"))
                owed_count += 1
                owed_bytes += b
                if b > max_owed:
                    max_owed = b
                    max_owed_id = item.get("owed_id")
            if not has_more:
                break
            if not next_cursor or next_cursor in seen_cursors:
                raise RuntimeError(f"Room.owed(program={program}): has_more=True without valid next_cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        out["open_owed_count"] = owed_count
        out["open_owed_bytes"] = owed_bytes
        out["max_owed_bytes"] = max_owed
        out["max_owed_id"] = max_owed_id
    except Exception as exc:  # noqa: BLE001 — partial or failed paged reads never become 0 or complete
        out["owed_error"] = str(exc)

    if snap is None:
        snap = _snapshot_wfsize(room)
    if snap.get("error"):
        out["snapshot_error"] = str(snap["error"])
        return out

    out["snapshot_timestamp"] = snap.get("snapshot_timestamp")
    wf = snap["wf"]
    nodes_by_id = snap["nodes"]
    root_id = None
    for nid, pinfo in (wf.get("programs") or {}).items():
        if pinfo.get("handle") == program:
            root_id = nid
            break
    if root_id is None:
        out["root_in_snapshot"] = False
        return out

    out["root_in_snapshot"] = True
    out["root_bytes"] = wf["nodes"].get(root_id)
    root_rec = nodes_by_id[root_id]
    prog_nodes = [
        nodes_by_id[nid]
        for nid, ident in (wf.get("identities") or {}).items()
        if ident.get("program") == program and nid in nodes_by_id
    ]
    prog_by_id = {n["id"]: n for n in prog_nodes}
    by_handle = {
        wf["identities"][nid]["handle"]: wf["nodes"].get(nid)
        for nid in prog_by_id
        if nid in wf.get("identities", {})
    }
    if out["brief_handle"] and out["brief_handle"] in by_handle:
        out["brief_bytes"] = by_handle[out["brief_handle"]]
    if out["skyview_handle"] and out["skyview_handle"] in by_handle:
        out["skyview_bytes"] = by_handle[out["skyview_handle"]]

    state_rec = oc_view_story._state_record(root_rec, prog_nodes)
    st_node = state_rec.get("node")
    if isinstance(st_node, Mapping) and st_node.get("id") in wf.get("nodes", {}):
        st_id = st_node["id"]
        out["state_handle"] = wf["identities"][st_id]["handle"]
        out["state_bytes"] = wf["nodes"][st_id]
    if state_rec.get("error"):
        out["state_error"] = str(state_rec["error"])

    frozen_cache: dict[str, bool] = {}
    large_unfrozen: list[dict[str, Any]] = []
    frozen_large = 0
    for node in prog_nodes:
        nid = node["id"]
        sz = wf["nodes"].get(nid, 0)
        if sz < CLEANLINESS_PAGE_MIN_BYTES:
            continue
        if _node_frozen_in_program(nid, prog_by_id, frozen_cache):
            frozen_large += 1
            continue
        ident = wf["identities"][nid]
        large_unfrozen.append({
            "handle": ident["handle"],
            "bytes": sz,
            "title": ident["title"][:80],
        })
    large_unfrozen.sort(key=lambda r: -r["bytes"])
    out["large_pages"] = large_unfrozen[:5]
    out["frozen_large_count"] = frozen_large
    return out


def _clean_error_head(text: str) -> str:
    body = _AGY_HEADER_RX.sub("", text or "").strip()
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if not lines:
        return "error"
    if len(lines) > 1 and _SHELL_EXIT1_RX.match(lines[0]):
        return lines[1][:100]
    return lines[0][:100]


def _scan_session_cleanliness(
    sid: str,
    room_row: Mapping[str, Any],
    *,
    room: Any,
    since_ms: int | None = None,
    until_ms: int | None = None,
) -> dict[str, Any]:
    """Checks 2–5 on one session via oc_claude_view.conversation + oc_client.msg_tools (evidence only, never state).

    When since_ms/until_ms is set, only events whose native message timestamp (oc_client.msg_created) falls in
    [since_ms, until_ms) emit candidates/counts; the full transcript remains visible for later recovery detection.
    Tool-bearing assistant messages lacking a native timestamp under an active window are reported explicitly in
    `untimed` (coverage gap — not known), never guessed from prose.
    """
    import oc_claude_view
    import oc_client

    engine = str(room_row.get("engine") or room_row.get("backend") or "unknown")
    windowed = since_ms is not None or until_ms is not None
    result: dict[str, Any] = {
        "sid": sid,
        "engine": engine,
        "unread": None,
        "untimed": None,
        "mcp_missing": [],
        "read_truncations": [],
        "shell_truncation_count": 0,
        "truncations": [],
        "unpaged_searches": [],
        "error_buckets": [],
        "unverified_write_resets": [],
    }
    try:
        conv = oc_claude_view.conversation(sid, include_tool_bodies=True, room=room)
    except Exception as exc:  # noqa: BLE001 — unreadable transcripts stay explicitly not known
        result["unread"] = {"sid": sid, "engine": engine, "reason": f"{type(exc).__name__}: {str(exc)[:160]}"}
        return result

    msgs = conv.get("messages") or []
    previews: list[dict[str, Any]] = []
    consumed_inputs: list[tuple[int, str]] = []
    paginated_searches: list[dict[str, Any]] = []
    offset_search_indices: list[int] = []
    write_resets: list[dict[str, Any]] = []
    wf_reads_by_handle: dict[str, list[int]] = defaultdict(list)
    err_counts: dict[tuple[str, str], dict[str, Any]] = {}
    untimed_tool_messages = 0

    for idx, m in enumerate(msgs):
        if not isinstance(m, Mapping) or m.get("type") != "assistant":
            continue
        tools = oc_client.msg_tools(m)
        if not tools:
            continue
        if windowed:
            msg_ts = oc_client.msg_created(m)
            if msg_ts <= 0:
                untimed_tool_messages += 1
                in_window = False
            else:
                in_window = (since_ms is None or msg_ts >= since_ms) and (until_ms is None or msg_ts < until_ms)
        else:
            in_window = True

        for tc in tools:
            tname = str(tc.get("name") or "?")
            status = str(tc.get("status") or "")
            out = str(tc.get("output") or "")
            err = str(tc.get("error") or "")
            inp = tc.get("input")
            meta = tc.get("metadata") if isinstance(tc.get("metadata"), Mapping) else {}
            is_wf = _is_wf_tool(tname)
            wf_verb, wf_params = _wf_verb_and_params(inp) if is_wf else (None, {})
            wf_handle = _wf_target_handle(wf_params) if is_wf else None

            # Full-transcript recovery signals (later reads / offset pages / readbacks recognize recovery).
            if tname in PATH_CONSUME_TOOLS:
                inp_text = json.dumps(inp, ensure_ascii=False) if not isinstance(inp, str) else inp
                consumed_inputs.append((idx, inp_text))

            if is_wf and status != "error" and not err and wf_verb in WF_READ_VERBS and wf_handle:
                wf_reads_by_handle[wf_handle].append(idx)

            if is_wf and wf_verb in WF_SEARCH_VERBS:
                off = wf_params.get("offset")
                if isinstance(off, int) and not isinstance(off, bool) and off > 0:
                    offset_search_indices.append(idx)

            if not in_window:
                continue

            # Check 3: typed metadata (Claude persistedOutputPath + OpenCode tool-output-stub) or Neon native prefix.
            preview_path: str | None = None
            total_bytes: int | None = None
            if meta.get("truncated") is True and isinstance(meta.get("outputPath"), str) and meta["outputPath"].strip():
                preview_path = meta["outputPath"].strip()
                if isinstance(meta.get("stubTotalBytes"), int):
                    total_bytes = meta["stubTotalBytes"]
            elif engine == "antigravity" and out:
                stripped = _AGY_HEADER_RX.sub("", out).lstrip()
                m_agy = _AGY_TRUNC_RX.match(stripped)
                if m_agy:
                    preview_path = m_agy.group(1)
            if preview_path:
                is_read = (tname in FILE_READ_TOOLS) or (is_wf and wf_verb in WF_READ_TRUNC_VERBS)
                previews.append({
                    "sid": sid,
                    "msg_idx": idx,
                    "tool": tname,
                    "target": _tool_target_label(tname, inp),
                    "path": preview_path,
                    "bytes": total_bytes,
                    "is_read": is_read,
                })

            # Check 4: unconsumed PAGINATION ACTIVE / has_more on actual Workflowy search/sift verbs (never describe).
            if is_wf and wf_verb in WF_SEARCH_VERBS:
                max_m = wf_params.get("max_matches")
                small_cap = isinstance(max_m, int) and not isinstance(max_m, bool) and max_m <= 10
                if not small_cap and ("PAGINATION ACTIVE" in out or '"has_more": true' in out or '"has_more":true' in out):
                    paginated_searches.append({
                        "sid": sid,
                        "msg_idx": idx,
                        "tool": tname,
                        "verb": wf_verb,
                        "target": wf_handle or str(wf_params.get("query") or "")[:60],
                    })

            # Checks 2 & 5: typed tool errors only (never prose grep).
            if status == "error" or err:
                combined = err or out
                if _MCP_UNKNOWN_RX.search(combined):
                    result["mcp_missing"].append({"sid": sid, "msg_idx": idx, "tool": tname})
                    continue
                if _INTERRUPTED_RX.search(combined):
                    continue
                head = _clean_error_head(combined)
                if tname in ("Bash", "bash", "shell", "run_command") and _SHELL_EXIT1_RX.match(head):
                    continue
                if is_wf and _ECONN_RX.search(combined):
                    if wf_verb in WF_WRITE_VERBS or wf_verb is None:
                        write_resets.append({
                            "sid": sid,
                            "msg_idx": idx,
                            "tool": tname,
                            "verb": wf_verb or "unknown",
                            "handle": wf_handle,
                        })
                key = (tname, head)
                bucket = err_counts.setdefault(key, {"tool": tname, "error": head, "count": 0, "sample_idx": idx})
                bucket["count"] += 1

    if untimed_tool_messages:
        result["untimed"] = {
            "sid": sid,
            "engine": engine,
            "messages": untimed_tool_messages,
            "reason": "missing native message timestamp (time.created)",
        }

    for p in previews:
        p_idx = p["msg_idx"]
        p_path = p["path"]
        if any(c_idx > p_idx and p_path in c_inp for c_idx, c_inp in consumed_inputs):
            continue
        result["truncations"].append(p)
        if p["is_read"]:
            result["read_truncations"].append(p)
        else:
            result["shell_truncation_count"] += 1

    for srch in paginated_searches:
        if not any(oi > srch["msg_idx"] for oi in offset_search_indices):
            result["unpaged_searches"].append(srch)

    for wr in write_resets:
        h = wr.get("handle")
        if h and any(ri > wr["msg_idx"] for ri in wf_reads_by_handle.get(h, ())):
            continue
        result["unverified_write_resets"].append(wr)

    result["error_buckets"] = list(err_counts.values())
    return result


def _parse_at_wake(raw: str) -> float | None:
    text = raw.strip()
    if not text:
        return None
    try:
        val = float(text)
        return val if math.isfinite(val) else None
    except ValueError:
        return parse_time(text, 0.0)


def _check_room_waits(
    room: Any,
    running_rows: Sequence[Mapping[str, Any]],
    now: float,
) -> dict[str, Any]:
    """Check 6: stale/orphaned Room waits and refused messages, honoring active ManagerAway Hold on role:primary."""
    errors: list[str] = []
    hold_mode: str | None = None
    hold_known = False
    try:
        away_data = _unwrap_room_data(room.manager_away(), "Room.manager_away()")
        assert away_data is not None
        hold_mode = away_data.get("mode")
        hold_known = True
    except Exception as exc:  # noqa: BLE001 — failed Hold read stays not known, never assumed not_holding
        errors.append(str(exc))
    primary_held = hold_known and hold_mode in ("holding", "catching_up")

    stale_rings: list[dict[str, Any]] = []
    refused_messages: list[dict[str, Any]] = []
    sess_cache: dict[str, tuple[bool, Mapping[str, Any] | None, str | None]] = {}

    def _get_sess(target_sid: str) -> tuple[bool, Mapping[str, Any] | None, str | None]:
        if target_sid not in sess_cache:
            try:
                data = _unwrap_room_data(
                    room.session(target_sid, live=False),
                    f"Room.session({target_sid})",
                    allow_not_found=True,
                )
                sess_cache[target_sid] = (True, data, None)
            except Exception as exc:  # noqa: BLE001 — only Room not_found means not found
                sess_cache[target_sid] = (False, None, str(exc))
        return sess_cache[target_sid]

    for s in running_rows:
        sid = str(s.get("id") or "")
        if not sid:
            continue
        ref = s.get("oldest_refused")
        if isinstance(ref, Mapping) and ref.get("id") is not None:
            refused_messages.append({
                "sid": sid,
                "program": s.get("program"),
                "role": s.get("role"),
                "message_id": ref.get("id"),
                "why": ref.get("refused_why") or "refused",
            })

        is_primary = bool(s.get("holds_seat")) and s.get("seat") == "role:primary"
        skip_primary_due = is_primary and (primary_held or not hold_known)
        for ring in s.get("waiting_rings") or ():
            if not isinstance(ring, Mapping):
                continue
            rid = ring.get("id")
            wake = str(ring.get("wake") or "").strip()
            if wake.startswith("gone:"):
                target_sid = wake[5:].strip()
                if not target_sid:
                    continue
                ok, target, err = _get_sess(target_sid)
                if not ok:
                    errors.append(f"{sid} ring M-{rid} ({wake}): {err}")
                    continue
                if target is None or target.get("live_state") == "stopped":
                    stale_rings.append({
                        "sid": sid,
                        "program": s.get("program"),
                        "ring_id": rid,
                        "wake": wake,
                        "reason": "target not found" if target is None else "target stopped",
                    })
            elif wake.startswith("covered:"):
                raw_mid = wake[8:].strip()
                if raw_mid.startswith("M-"):
                    raw_mid = raw_mid[2:]
                if not raw_mid.isdigit():
                    continue
                mid = int(raw_mid)
                try:
                    msg = _unwrap_room_data(room.message(mid), f"Room.message(M-{mid})", allow_not_found=True)
                except Exception as exc:  # noqa: BLE001 — only Room not_found means not found
                    errors.append(f"{sid} ring M-{rid} ({wake}): {exc}")
                    continue
                if msg is None:
                    stale_rings.append({
                        "sid": sid,
                        "program": s.get("program"),
                        "ring_id": rid,
                        "wake": wake,
                        "reason": f"M-{mid} not found",
                    })
                    continue
                if msg.get("state") == "returned":
                    stale_rings.append({
                        "sid": sid,
                        "program": s.get("program"),
                        "ring_id": rid,
                        "wake": wake,
                        "reason": f"M-{mid} returned",
                    })
                    continue
                passed_to = msg.get("passed_to")
                to_val = msg.get("to")
                rec_sid = (
                    str(passed_to)
                    if isinstance(passed_to, str) and passed_to.strip()
                    else (str(to_val) if isinstance(to_val, str) and SID.fullmatch(to_val.strip()) else None)
                )
                if rec_sid is None:
                    continue
                ok, rec, err = _get_sess(rec_sid)
                if not ok:
                    errors.append(f"{sid} ring M-{rid} ({wake}): {err}")
                    continue
                if rec is None or rec.get("live_state") == "stopped":
                    stale_rings.append({
                        "sid": sid,
                        "program": s.get("program"),
                        "ring_id": rid,
                        "wake": wake,
                        "reason": (
                            f"recipient {rec_sid} not found"
                            if rec is None
                            else f"recipient {rec_sid} stopped"
                        ),
                    })
                elif not skip_primary_due:
                    passed_seq = msg.get("passed_seq")
                    cov_seq = rec.get("covered_seq")
                    if (
                        msg.get("state") == "passed"
                        and passed_to is not None
                        and isinstance(passed_seq, int)
                        and isinstance(cov_seq, int)
                        and cov_seq >= passed_seq
                        and rec.get("stop_kind") != "waiting"
                    ):
                        stale_rings.append({
                            "sid": sid,
                            "program": s.get("program"),
                            "ring_id": rid,
                            "wake": wake,
                            "reason": f"M-{mid} already covered (seq {cov_seq} >= {passed_seq}, stop_kind={rec.get('stop_kind')})",
                        })
            elif wake.startswith("at:"):
                if skip_primary_due:
                    continue
                due_at = _parse_at_wake(wake[3:])
                if due_at is not None and due_at < now - CLEANLINESS_AT_OVERDUE_S:
                    stale_rings.append({
                        "sid": sid,
                        "program": s.get("program"),
                        "ring_id": rid,
                        "wake": wake,
                        "reason": f"overdue by {_span(now - due_at)}",
                    })

    return {
        "hold_mode": hold_mode,
        "errors": errors,
        "stale_rings": stale_rings,
        "refused_messages": refused_messages,
    }


def _aggregate_session_scans(
    session_rows_list: Sequence[Mapping[str, Any]],
    *,
    room: Any,
    since_ms: int | None = None,
    until_ms: int | None = None,
) -> dict[str, Any]:
    engines: dict[str, int] = defaultdict(int)
    failed_stops: list[dict[str, Any]] = []
    mcp_missing: list[dict[str, Any]] = []
    read_truncations: list[dict[str, Any]] = []
    shell_truncations_by_sid: dict[str, int] = {}
    all_truncations: list[dict[str, Any]] = []
    unpaged_searches: list[dict[str, Any]] = []
    unverified_write_resets: list[dict[str, Any]] = []
    unread: list[dict[str, Any]] = []
    untimed: list[dict[str, Any]] = []
    grouped_errors: dict[tuple[str, str], dict[str, Any]] = {}

    for row in session_rows_list:
        sid = str(row.get("id") or row.get("sid") or "")
        if not sid:
            continue
        eng = str(row.get("engine") or row.get("backend") or "unknown")
        engines[eng] += 1
        if row.get("stop_kind") == "failed":
            failed_stops.append({
                "sid": sid,
                "engine": eng,
                "program": row.get("program"),
                "stop_note": str(row.get("stop_note") or "")[:160],
            })
        scan = _scan_session_cleanliness(sid, row, room=room, since_ms=since_ms, until_ms=until_ms)
        if scan["unread"]:
            unread.append(scan["unread"])
            continue
        if scan["untimed"]:
            untimed.append(scan["untimed"])
        mcp_missing.extend(scan["mcp_missing"])
        read_truncations.extend(scan["read_truncations"])
        if scan["shell_truncation_count"]:
            shell_truncations_by_sid[sid] = scan["shell_truncation_count"]
        all_truncations.extend(scan["truncations"])
        unpaged_searches.extend(scan["unpaged_searches"])
        unverified_write_resets.extend(scan["unverified_write_resets"])
        for bucket in scan["error_buckets"]:
            key = (bucket["tool"], bucket["error"])
            entry = grouped_errors.setdefault(
                key,
                {
                    "tool": bucket["tool"],
                    "error": bucket["error"],
                    "count": 0,
                    "sessions": [],
                    "sample": {"sid": sid, "msg_idx": bucket["sample_idx"]},
                },
            )
            entry["count"] += bucket["count"]
            if sid not in entry["sessions"]:
                entry["sessions"].append(sid)

    error_bursts = sorted(
        (e for e in grouped_errors.values() if e["count"] >= CLEANLINESS_ERROR_BURST_MIN),
        key=lambda e: (-e["count"], e["tool"], e["error"]),
    )
    return {
        "sessions_scanned": len(session_rows_list),
        "engines": dict(sorted(engines.items())),
        "failed_stops": failed_stops,
        "mcp_missing": mcp_missing,
        "read_truncations": read_truncations,
        "shell_truncations_by_sid": shell_truncations_by_sid,
        "truncations": all_truncations,
        "unpaged_searches": unpaged_searches,
        "error_bursts": error_bursts,
        "unverified_write_resets": unverified_write_resets,
        "unread": unread,
        "untimed": untimed,
    }


# @beacon[
#   id=oc-optimizer@build_program_cleanliness,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Build all six program-cleanliness signals strictly from Room (unwrapped via oc_telemetry error envelopes, surfacing failures as not known and never quiet), manifest snapshot (oc_archive/oc_wfsize + oc_view_story._state_record), and native-timestamp-windowed three-engine transcript evidence with full-transcript recovery detection.,
# ]
def build_program_cleanliness(
    program: str,
    room: Any,
    session_rows_list: Sequence[Mapping[str, Any]],
    *,
    now: float | None = None,
    snap: Mapping[str, Any] | None = None,
    since_ms: int | None = None,
    until_ms: int | None = None,
) -> dict[str, Any]:
    """Assemble Checks 1–6 for one program over its windowed Room sessions."""
    import oc_telemetry as T

    ts = _now() if now is None else float(now)
    arrival = _program_arrival_cleanliness(program, room, snap=snap)
    scanned = _aggregate_session_scans(session_rows_list, room=room, since_ms=since_ms, until_ms=until_ms)
    try:
        running_rows = T._unwrap_room_items(
            room.running_sessions(program=program, live=False),
            f"Room.running_sessions(program={program})",
        )
        waits = _check_room_waits(room, running_rows, ts)
    except Exception as exc:  # noqa: BLE001 — failed Room reads stay explicitly not known
        waits = {
            "hold_mode": None,
            "errors": [str(exc)],
            "stale_rings": [],
            "refused_messages": [],
        }

    arrival_unmeasured = bool(
        arrival.get("program_error")
        or arrival.get("card_error")
        or arrival.get("owed_error")
        or arrival.get("snapshot_error")
        or arrival.get("root_in_snapshot") is False
    )
    arrival_noisy = bool(
        arrival_unmeasured
        or arrival.get("state_error")
        or arrival.get("large_pages")
        or (arrival.get("max_owed_bytes") or 0) >= CLEANLINESS_OWED_NOTE_BYTES
    )
    quiet = not (
        arrival_noisy
        or scanned["failed_stops"]
        or scanned["mcp_missing"]
        or scanned["read_truncations"]
        or scanned["unpaged_searches"]
        or scanned["error_bursts"]
        or scanned["unverified_write_resets"]
        or scanned["unread"]
        or scanned["untimed"]
        or waits.get("errors")
        or waits["stale_rings"]
        or waits["refused_messages"]
    )
    return {
        "quiet": quiet,
        "arrival": arrival,
        "waits": waits,
        **scanned,
    }


def _build_fleet_cleanliness(
    room: Any,
    open_progs: Sequence[Mapping[str, Any]],
    *,
    now: float,
) -> dict[str, Any]:
    """Build the 6-hour fleet cleanliness rollup for once_over_brief using one shared snapshot load."""
    import oc_telemetry as T

    since = now - FLEET_CLEANLINESS_WINDOW_S
    since_ms = int(since * 1000)
    until_ms = int(now * 1000)
    open_ids = {str(p["id"]) for p in open_progs if isinstance(p, Mapping) and p.get("id")}
    snap = _snapshot_wfsize(room)
    arrivals = [
        _program_arrival_cleanliness(str(p["id"]), room, snap=snap)
        for p in open_progs
        if isinstance(p, Mapping) and p.get("id")
    ]

    sessions_errors: list[str] = []
    running_rows: list[dict[str, Any]] | None = None
    try:
        running_rows = T._unwrap_room_items(room.running_sessions(live=False), "Room.running_sessions()")
    except Exception as exc:  # noqa: BLE001 — failed Room reads stay explicitly not known
        sessions_errors.append(str(exc))
        waits: dict[str, Any] = {
            "hold_mode": None,
            "errors": [str(exc)],
            "stale_rings": [],
            "refused_messages": [],
        }
    else:
        waits = _check_room_waits(room, running_rows, now)

    overlap_rows: list[Mapping[str, Any]] = []
    overlap_ok = False
    try:
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            items, has_more, next_cursor = T._unwrap_room_page(
                room.sessions_overlapping(since, now, limit=500, cursor=cursor),
                "Room.sessions_overlapping()",
            )
            for item in items:
                if isinstance(item, Mapping) and item.get("id"):
                    prog_id = item.get("program")
                    if prog_id is None or prog_id in open_ids:
                        overlap_rows.append(item)
            if not has_more:
                break
            if not next_cursor or next_cursor in seen_cursors:
                raise RuntimeError("Room.sessions_overlapping(): has_more=True without valid next_cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        overlap_ok = True
    except Exception as exc:  # noqa: BLE001 — partial or failed paged reads never become 0 or complete
        sessions_errors.append(str(exc))

    if running_rows is not None and overlap_ok:
        by_sid: dict[str, Mapping[str, Any]] = {}
        for item in overlap_rows:
            by_sid[str(item["id"])] = item
        for s in running_rows:
            if isinstance(s, Mapping) and s.get("id"):
                prog_id = s.get("program")
                if prog_id is None or prog_id in open_ids:
                    by_sid[str(s["id"])] = s
        scanned = _aggregate_session_scans(list(by_sid.values()), room=room, since_ms=since_ms, until_ms=until_ms)
    else:
        scanned = {
            "sessions_scanned": None,
            "engines": {},
            "failed_stops": [],
            "mcp_missing": [],
            "read_truncations": [],
            "shell_truncations_by_sid": {},
            "truncations": [],
            "unpaged_searches": [],
            "error_bursts": [],
            "unverified_write_resets": [],
            "unread": [],
            "untimed": [],
        }

    return {
        "window_hours": int(FLEET_CLEANLINESS_WINDOW_S // 3600),
        "snapshot_timestamp": snap.get("snapshot_timestamp"),
        "snapshot_error": snap.get("error"),
        "arrivals": arrivals,
        "sessions_errors": sessions_errors,
        "waits": waits,
        **scanned,
    }


def _render_cleanliness(clean: Mapping[str, Any]) -> list[str]:
    arr = clean.get("arrival") or {}
    engs = clean.get("engines") or {}
    eng_desc = ", ".join(f"{k}:{v}" for k, v in engs.items()) or "none"
    lines = ["", "## Program cleanliness & handoff signals"]

    # Check 1 summary line
    bits: list[str] = []
    if arr.get("program_error"):
        bits.append(f"program not known: {arr['program_error']}")
    else:
        bits.append(f"kind={arr.get('kind') or 'not recorded'}")
        bits.append(f"seat={arr.get('seat_number') if arr.get('seat_number') is not None else '—'}")
    if arr.get("snapshot_error"):
        bits.append(f"snapshot unavailable (not known: {arr['snapshot_error']})")
    elif arr.get("root_in_snapshot") is False:
        bits.append(f"root not in snapshot ({arr.get('snapshot_timestamp') or 'unknown'})")
    else:
        bits.append(f"root {_fmt_kib(arr.get('root_bytes'))}")
        if arr.get("state_handle"):
            bits.append(f"ConductorState {arr['state_handle']} {_fmt_kib(arr.get('state_bytes'))}")
        elif arr.get("state_error"):
            bits.append(f"ConductorState error: {arr['state_error']}")
        if arr.get("brief_bytes") is not None:
            bits.append(f"brief {_fmt_kib(arr['brief_bytes'])}")
        if arr.get("skyview_bytes") is not None:
            bits.append(f"skyview {_fmt_kib(arr['skyview_bytes'])}")
    if arr.get("card_error"):
        bits.append(f"Card not known: {arr['card_error']}")
    elif arr.get("card_present") is False:
        bits.append("Card none")
    else:
        bits.append(f"Card {_fmt_kib(arr.get('card_bytes'))}")
    if arr.get("owed_error"):
        bits.append(f"open Owed not known: {arr['owed_error']}")
    else:
        bits.append(
            f"open Owed {arr.get('open_owed_count', 0)} ({_fmt_kib(arr.get('open_owed_bytes', 0))}, "
            f"max {_fmt_kib(arr.get('max_owed_bytes', 0))})"
        )
    if arr.get("snapshot_timestamp") and arr.get("root_in_snapshot") is not False:
        bits.append(f"snapshot {arr['snapshot_timestamp']}")
    lines.append("Arrival & state: " + " · ".join(bits))

    if clean.get("quiet"):
        lines.append(
            f"Cleanliness signals: quiet ({clean.get('sessions_scanned', 0)} sessions scanned: {eng_desc})"
        )
        return lines

    large = arr.get("large_pages") or []
    frozen_n = arr.get("frozen_large_count") or 0
    if large or frozen_n:
        if large:
            lines.append(f"- **Large non-#frozen pages ≥ 40 KiB** (snapshot tag display; #frozen ≥ 40 KiB: {frozen_n}):")
            for p in large:
                lines.append(f"  - {p['handle']} · {_fmt_kib(p['bytes'])} · {p['title']}")
        else:
            lines.append(f"- Large non-#frozen pages ≥ 40 KiB: none (#frozen ≥ 40 KiB: {frozen_n})")

    if clean.get("failed_stops"):
        lines.append(f"- **Failed session stops (Room, {len(clean['failed_stops'])}):**")
        for f in clean["failed_stops"][:10]:
            lines.append(f"  - {f['sid']} ({f['engine']}) · {f.get('stop_note') or 'no stop_note'}")

    if clean.get("mcp_missing"):
        lines.append(f"- **Confirmed zero-MCP tool errors ({len(clean['mcp_missing'])}):**")
        for m in clean["mcp_missing"][:10]:
            lines.append(f"  - {m['sid']} msg #{m['msg_idx']} · {m['tool']}")

    read_tr = clean.get("read_truncations") or []
    shell_tr = clean.get("shell_truncations_by_sid") or {}
    if read_tr or shell_tr:
        lines.append(
            f"- **Unread truncation candidates (frontier-judged — read tools: {len(read_tr)}, "
            f"shell/search: {sum(shell_tr.values())}):**"
        )
        per_sid: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for item in read_tr:
            per_sid[item["sid"]].append(item)
        shown = 0
        for rsid, items in per_sid.items():
            for item in items[:5]:
                if shown >= 15:
                    break
                sz = f" · {_fmt_kib(item['bytes'])}" if item.get("bytes") is not None else ""
                lines.append(f"  - {rsid} msg #{item['msg_idx']} · {item['tool']} {item['target']}{sz}")
                shown += 1
        if len(read_tr) > shown:
            lines.append(f"  - +{len(read_tr) - shown} more read-truncation candidates in digest.json")
        if shell_tr:
            sh_desc = ", ".join(f"{k}:{v}" for k, v in list(shell_tr.items())[:8])
            lines.append(f"  - shell/search unreferenced previews by session: {sh_desc}")

    unpaged = clean.get("unpaged_searches") or []
    if unpaged:
        lines.append(f"- **Unconsumed paginated searches ({len(unpaged)}):**")
        for u in unpaged[:10]:
            lines.append(f"  - {u['sid']} msg #{u['msg_idx']} · {u['tool']} {u['verb']} {u['target']}")
        if len(unpaged) > 10:
            lines.append(f"  - +{len(unpaged) - 10} more in digest.json")

    bursts = clean.get("error_bursts") or []
    if bursts:
        lines.append(f"- **Grouped tool-error bursts (≥ {CLEANLINESS_ERROR_BURST_MIN}):**")
        for b in bursts[:10]:
            lines.append(
                f"  - {b['count']}× {b['tool']} ({len(b['sessions'])} session(s), e.g. "
                f"{b['sample']['sid']} #{b['sample']['msg_idx']}) · {b['error']}"
            )

    resets = clean.get("unverified_write_resets") or []
    if resets:
        lines.append(f"- **Unverified write/unknown-verb transport resets ({len(resets)}):**")
        for r in resets[:10]:
            lines.append(
                f"  - {r['sid']} msg #{r['msg_idx']} · {r['tool']} verb={r['verb']} handle={r.get('handle') or 'unknown'}"
            )

    waits = clean.get("waits") or {}
    wait_errors = waits.get("errors") or []
    stale = waits.get("stale_rings") or []
    refused = waits.get("refused_messages") or []
    if wait_errors or stale or refused:
        hold_note = f" (ManagerAway mode={waits['hold_mode']})" if waits.get("hold_mode") in ("holding", "catching_up") else ""
        suffix = " — incomplete (not known)" if wait_errors else ""
        lines.append(f"- **Stale Room waits / refused messages{hold_note}{suffix}:**")
        for err in wait_errors[:10]:
            lines.append(f"  - not known: {err}")
        for r in stale[:10]:
            lines.append(f"  - {r['sid']} · ring M-{r['ring_id']} ({r['wake']}) · {r['reason']}")
        for m in refused[:10]:
            lines.append(f"  - {m['sid']} · refused M-{m['message_id']} · {m['why']}")

    unread = clean.get("unread") or []
    if unread:
        lines.append(f"- **Unreadable transcripts (coverage gap — `not known`, {len(unread)}):**")
        for u in unread[:10]:
            lines.append(f"  - {u['sid']} ({u['engine']}) · {u['reason']}")
        if len(unread) > 10:
            lines.append(f"  - +{len(unread) - 10} more in digest.json")

    untimed = clean.get("untimed") or []
    if untimed:
        lines.append(f"- **Untimed transcripts (window coverage gap — `not known`, {len(untimed)}):**")
        for u in untimed[:10]:
            lines.append(f"  - {u['sid']} ({u['engine']}) · {u['messages']} tool message(s) missing native timestamp")
        if len(untimed) > 10:
            lines.append(f"  - +{len(untimed) - 10} more in digest.json")

    lines.append(f"Scanned {clean.get('sessions_scanned', 0)} sessions ({eng_desc}).")
    return lines


def _render_fleet_cleanliness(clean: Mapping[str, Any]) -> list[str]:
    engs = clean.get("engines") or {}
    eng_desc = ", ".join(f"{k}:{v}" for k, v in engs.items()) or "none"
    lines = ["", f"## Fleet cleanliness rollup (last {clean.get('window_hours', 6)}h)"]
    flagged_arr: list[str] = []
    all_measured = not clean.get("snapshot_error")
    for arr in clean.get("arrivals") or ():
        large = arr.get("large_pages") or []
        big_owed = (arr.get("max_owed_bytes") or 0) >= CLEANLINESS_OWED_NOTE_BYTES
        st_err = arr.get("state_error")
        missing_root = arr.get("root_in_snapshot") is False
        arr_errors = [
            e
            for e in (arr.get("program_error"), arr.get("card_error"), arr.get("owed_error"))
            if e
        ]
        if missing_root or arr_errors or arr.get("root_in_snapshot") is not True:
            all_measured = False
        if missing_root or arr_errors or large or big_owed or st_err:
            parts = []
            if missing_root:
                parts.append("root not in snapshot (not known)")
            for e in arr_errors:
                parts.append(f"not known: {e}")
            if arr.get("state_handle") and arr.get("state_bytes"):
                parts.append(f"State {arr['state_handle']} {_fmt_kib(arr['state_bytes'])}")
            if st_err:
                parts.append(f"State error: {st_err}")
            if large:
                top = large[0]
                parts.append(f"top non-#frozen {top['handle']} {_fmt_kib(top['bytes'])} ({len(large)} ≥40 KiB)")
            if big_owed:
                parts.append(f"max open Owed {_fmt_kib(arr['max_owed_bytes'])}")
            flagged_arr.append(f"- {arr['program']}: " + " · ".join(parts))
    if clean.get("snapshot_error"):
        lines.append(f"- Open-program page/state sizes: not known: {clean['snapshot_error']}")
        lines.extend(flagged_arr)
    elif flagged_arr:
        lines.append("Open-program page/state sizes (≥ 40 KiB non-#frozen, ≥ 10 KiB open Owed, or not known):")
        lines.extend(flagged_arr)
    elif all_measured:
        lines.append("- Open-program page/state sizes: all open programs quiet")
    else:
        lines.append("- Open-program page/state sizes: not known")

    waits = clean.get("waits") or {}
    wait_errors = waits.get("errors") or []
    stale = waits.get("stale_rings") or []
    refused = waits.get("refused_messages") or []
    sessions_errors = clean.get("sessions_errors") or []
    untimed = clean.get("untimed") or []
    read_tr = clean.get("read_truncations") or []
    shell_tr = clean.get("shell_truncations_by_sid") or {}
    has_sig = bool(
        sessions_errors
        or wait_errors
        or clean.get("failed_stops")
        or clean.get("mcp_missing")
        or read_tr
        or clean.get("error_bursts")
        or clean.get("unverified_write_resets")
        or clean.get("unpaged_searches")
        or clean.get("unread")
        or untimed
        or stale
        or refused
    )
    if not has_sig:
        lines.append(f"- Session & Room signals: quiet ({clean.get('sessions_scanned', 0)} sessions scanned: {eng_desc})")
        return lines

    if sessions_errors:
        lines.append("- Session scan: not known:")
        for err in sessions_errors[:8]:
            lines.append(f"  - not known: {err}")
    else:
        lines.append(f"- Scanned {clean.get('sessions_scanned', 0)} sessions ({eng_desc}):")
    if clean.get("failed_stops"):
        sids = ", ".join(f"{f['sid']}({f.get('program') or 'fleet'})" for f in clean["failed_stops"][:8])
        lines.append(f"  - failed stops ({len(clean['failed_stops'])}): {sids}")
    if clean.get("mcp_missing"):
        sids = ", ".join(sorted({m["sid"] for m in clean["mcp_missing"]})[:8])
        lines.append(f"  - confirmed zero-MCP tool errors ({len(clean['mcp_missing'])}): {sids}")
    if read_tr:
        sh_note = f", shell/search: {sum(shell_tr.values())}" if shell_tr else ""
        lines.append(f"  - unread read-truncation candidates (frontier-judged — read tools: {len(read_tr)}{sh_note}):")
        per_sid: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for item in read_tr:
            per_sid[item["sid"]].append(item)
        shown = 0
        for rsid, items in per_sid.items():
            for item in items[:3]:
                if shown >= 10:
                    break
                sz = f" · {_fmt_kib(item['bytes'])}" if item.get("bytes") is not None else ""
                lines.append(f"    - {rsid} msg #{item['msg_idx']} · {item['tool']} {item['target']}{sz}")
                shown += 1
            if shown >= 10:
                break
        if len(read_tr) > shown:
            lines.append(f"    - +{len(read_tr) - shown} more read-truncation candidates across {len(per_sid)} session(s)")
    for b in (clean.get("error_bursts") or [])[:8]:
        lines.append(f"  - error burst {b['count']}× {b['tool']} ({len(b['sessions'])} sess) · {b['error']}")
    if clean.get("unverified_write_resets"):
        for r in clean["unverified_write_resets"][:6]:
            lines.append(f"  - unverified write reset: {r['sid']} #{r['msg_idx']} {r['tool']} verb={r['verb']} {r.get('handle') or ''}")
    if clean.get("unpaged_searches"):
        lines.append(f"  - unconsumed paginated searches: {len(clean['unpaged_searches'])}")
    if wait_errors or stale or refused:
        hold_note = f" (Hold mode={waits['hold_mode']})" if waits.get("hold_mode") in ("holding", "catching_up") else ""
        suffix = " — incomplete (not known)" if wait_errors else ""
        lines.append(f"  - stale Room waits ({len(stale)}) / refused ({len(refused)}){hold_note}{suffix}:")
        for err in wait_errors[:8]:
            lines.append(f"    - not known: {err}")
        for r in stale[:8]:
            lines.append(f"    - {r['sid']} · ring M-{r['ring_id']} ({r['wake']}) · {r['reason']}")
        for m in refused[:6]:
            lines.append(f"    - {m['sid']} · refused M-{m['message_id']} · {m['why']}")
    if clean.get("unread"):
        lines.append(f"  - unreadable transcripts (`not known`): {len(clean['unread'])}")
    if untimed:
        lines.append(f"  - untimed transcripts (window coverage gap — `not known`): {len(untimed)}")
    return lines


# @beacon[
#   id=oc-optimizer@build_digest,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Builds the wallclock-digest/2 payload from telemetry, recorded session facts (assignment_purpose, codebook row via allocator_providers.declared_rows(), role; parentage never classifies), Room's live program summary, and optional cleanliness signals.,
# ]
def build_digest(
    res: dict[str, Any],
    program: str,
    since: int | None,
    until: int | None,
    parents: Mapping[str, str | None],
    meta_text: str = "",
    *,
    cleanliness: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    sessions_list = res.get("sessions") or []
    path = critical_path(sessions_list, parents, since, until)
    primary = [s for s in sessions_list if is_primary(s, parents.get(s["sid"]))]
    side: dict[str, int] = defaultdict(int)
    for s in primary:
        for k, v in (s.get("test_side") or {}).items():
            side[k] += v
    total = res.get("total") or {}
    out: dict[str, Any] = {
        "schema": "wallclock-digest/2",
        "program": program,
        "generated_at": int(time.time() * 1000),
        "window": {"since": path.get("start"), "until": path.get("end")},
        "critical_path": path,
        "transitions": transitions(sessions_list, parents),
        "primary_test_side": dict(side),
        "total_test_side": total.get("test_side") or {},
        "tests": {
            "foreground_tool_min": _min((total.get("tool_execution") or {}).get("tests")),
            "background": total.get("background_tests") and (
                {k: total["background_tests"].get(k) for k in ("matched", "unmatched")}
                | {"elapsed_min": _min(total["background_tests"].get("elapsed_ms"))}
            ),
        },
        "sessions": session_rows(sessions_list, parents),
        "repetition": repetition(sessions_list),
        "program_core_now": meta_text,
        "problems": res.get("problems") or [],
        "unsupported": res.get("unsupported") or [],
    }
    if cleanliness is not None:
        out["cleanliness"] = dict(cleanliness)
    return out


def render(d: dict[str, Any]) -> str:
    cp, side = d["critical_path"], d["primary_test_side"]
    nk = len(cp.get("not_known_sessions") or [])
    lines = [
        f"# Wall-clock digest · {d['program']}",
        f"Window {_at(d['window']['since'])} → {_at(d['window']['until'])} · built {_at(d['generated_at'])} · "
        f"schema {d['schema']}",
        "Every figure is a proxy from tool inputs and clocks (oc_telemetry --phases): correct it from the records "
        "where they disagree, and say where you did.",
        "",
        "## The critical path",
        f"Elapsed {_min(cp.get('elapsed_ms'))} min · a primary worker had a step running for "
        f"{_min(cp.get('primary_busy_ms'))} min · **primary idle (gaps ≥ {GAP_MS // 60000} min): "
        f"{_min(cp.get('idle_ms'))} min** in {len(cp.get('gaps') or [])} gaps · "
        f"primary sessions: {len(cp.get('primary_sessions') or [])} · not known: {nk}",
    ]
    for g in cp.get("gaps") or []:
        others = ", ".join(f"{k} {_min(v)}" for k, v in g["others"].items()) or "nothing else ran"
        lines.append(f"- {_at(g['start'])} → {_at(g['end'])} · {_min(g['ms'])} min idle · meanwhile: {others}")
    lines += ["", "## Transitions between primary workers"]
    lines += [
        f"- {t['from']} → {t['to']} · {_min(t['ms'])} min ({_at(t['start'])} → {_at(t['end'])})"
        for t in d["transitions"]
    ] or ["- none"]
    lines += [
        "",
        "## Test and fixture work (model steps by the paths their tools touched)",
        f"Primary workers: **test-side {_min(side.get('test_ms'))} min** in {side.get('test_steps', 0)} steps · "
        f"**mixed product+test {_min(side.get('mixed_ms'))} min** in {side.get('mixed_steps', 0)} · "
        f"product only {_min(side.get('product_ms'))} min in {side.get('product_steps', 0)}",
        f"All sessions: test-side {_min(d['total_test_side'].get('test_ms'))} min · mixed "
        f"{_min(d['total_test_side'].get('mixed_ms'))} min · product {_min(d['total_test_side'].get('product_ms'))} min",
        f"Test runs: foreground runner tool time {d['tests']['foreground_tool_min']} min · background "
        f"{json.dumps(d['tests']['background'], ensure_ascii=False) if d['tests']['background'] else 'none matched'}",
        "",
        "## Sessions (primary first)",
        PRIMARY_RULE,
        "| session | role · row | classification (why) | wall | active | test-side | mixed | product | single-tool steps | title |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in d["sessions"]:
        single = "" if r["single_tool_share"] is None else f"{int(100 * r['single_tool_share'])}%"
        why = str(r.get("primary_by") or "").replace("|", "/")
        cls = r.get("classification") or ("primary" if r.get("primary") else "not known")
        mark = f"yes · {why}" if cls == "primary" else (f"not known · {why}" if cls == "not known" else why)
        title = r["title"].replace("|", "/")
        role = f"{r['role']} · {r['row']}" if r.get("row") else str(r["role"])
        lines.append(
            f"| {r['sid']} | {role} | {mark} | {r['wall_min']} | {r['active_min']} | "
            f"{r['test_min']} | {r['mixed_min']} | {r['product_min']} | {single} | {title} |"
        )
    rep = d["repetition"]
    lines += ["", f"## Read by {REPEAT_SESSIONS} or more sessions (prepare once, pass to all)"]
    lines += [f"- {r['sessions']} sessions, {r['count']} reads · {r['what']}" for r in rep["reads"]] or ["- none"]
    lines += ["", "## Commands run again (set-ups, builds, test selections)"]
    lines += [
        f"- {r['sessions']} sessions, {r['count']} runs{' · tests' if r.get('tests') else ''} · `{r['what']}`"
        for r in rep["commands"]
    ] or ["- none"]
    lines += ["", "## Program Core now (Room)", "```", d["program_core_now"] or "(not read)", "```"]
    if isinstance(d.get("cleanliness"), Mapping):
        lines += _render_cleanliness(d["cleanliness"])
    if d["problems"] or d["unsupported"]:
        lines += ["", "## Unread (lower bounds above)"]
        lines += [f"- {r['sid']} · {r.get('error') or r.get('reason')}" for r in d["problems"] + d["unsupported"]]
    return "\n".join(lines) + "\n"


def _prune(folder: Path) -> None:
    for old in sorted((p for p in folder.parent.glob("2*") if p.is_dir() and p != folder), reverse=True)[KEEP_DIGESTS - 1:]:
        for f in old.iterdir():
            f.unlink()
        old.rmdir()


def _telemetry_phase_run(
    program: str,
    since: int | None,
    until: int | None,
    use_cache: bool,
    *,
    room: Any = None,
) -> tuple[dict[str, str | None], dict[str, Any]]:
    import oc_telemetry as T

    inv = T.Inventory(room=room)
    try:
        targets = T.phase_program_targets(inv, program, since=since, until=until)
        parents = {t["sid"]: t.get("parent") for t in targets}
        res = T.phase_run(inv, targets, use_cache, since, until, calls=True)
    finally:
        if room is None:
            inv.close()
    by_sid = {t["sid"]: t for t in targets}
    for s in res.get("sessions") or []:
        if s.get("role") in (None, "UNKNOWN") and is_pass_session(s, by_sid.get(s["sid"])):
            s["role"] = "WALL-CLOCK OPTIMIZER"
    res["_targets"] = targets
    return parents, res


# @beacon[
#   id=oc-optimizer@digest,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer digest "[ap:ROOT]" [--since/--until ISO] [--out DIR] [--json]: runs windowed oc_telemetry over Room sessions.program targets, classifies primary/support/not-known strictly from recorded facts (codebook row via allocator_providers.declared_rows(), role; never parentage), builds all six native-timestamp-windowed program-cleanliness signals across Claude/OpenCode/Antigravity (surfacing Room or snapshot failures as not known, never quiet), and writes wallclock-digest/2 digest.md + digest.json.,
# ]
def digest(
    program: str,
    since: int | None = None,
    until: int | None = None,
    out: Path | None = None,
    use_cache: bool = True,
    *,
    room: Any = None,
) -> tuple[Path, dict[str, Any]]:
    if room is None:
        parents, res = _telemetry_phase_run(program, since, until, use_cache)
    else:
        parents, res = _telemetry_phase_run(program, since, until, use_cache, room=room)
    targets = res.pop("_targets", None)
    meta_text = _meta_now(program) if room is None else _meta_now(program, room=room)
    cleanliness: dict[str, Any] | None = None
    if targets is not None or room is not None:
        active_store, active_room, owned = _open_store_and_room(room=room, read_only=True)
        try:
            scan_rows = targets or []
            cleanliness = build_program_cleanliness(
                program,
                active_room,
                scan_rows,
                now=(until / 1000.0) if until is not None else None,
                since_ms=since,
                until_ms=until,
            )
        finally:
            _close_if_owned(active_store, owned)
    d = build_digest(res, program, since, until, parents, meta_text, cleanliness=cleanliness)
    folder = out or DIGEST_DIR / _core(program) / time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "digest.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "digest.md").write_text(render(d), encoding="utf-8")
    if out is None:
        _prune(folder)
    return folder / "digest.md", d


def _since_default(program: str, *, room: Any = None) -> int | None:
    """Default digest --since: newest `done` row's `at` from Room.optimizer_program_summary, else None."""
    store, active_room, owned = _open_store_and_room(room=room, read_only=True)
    try:
        ans = active_room.optimizer_program_summary(program)
        if isinstance(ans, Mapping) and ans.get("ok") is True:
            last_done = (ans.get("data") or {}).get("last_done")
            at = _number(last_done.get("at")) if isinstance(last_done, Mapping) else None
            return int(at * 1000) if at else None
        return None
    finally:
        _close_if_owned(store, owned)


# --------------------------------------------------------------------------------------------- seat choice


def _format_passed_over(passed_over: Sequence[Mapping[str, Any]]) -> list[str]:
    out: list[str] = []
    for entry in passed_over:
        label = entry.get("rung") or entry.get("agent") or "rung"
        reason = entry.get("reason") or "skipped"
        detail = entry.get("detail")
        out.append(f"{label} ({reason}: {detail})" if detail else f"{label} ({reason})")
    return out


# --------------------------------------------------------------------------------------------- prompts & sockets


def socket_title(since: float, agent: str, *, mode: str = "clock") -> str:
    """The seat's socket title for clock, Tower, or side-channel veto mode."""
    stamp = time.strftime("%H:%M", time.gmtime(since))
    if mode == "tower":
        return f"⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · {stamp} UTC · {agent}"
    if mode == "veto":
        return f"⚡ QUICK · SIDE-CHANNEL VETO · {stamp} UTC · {agent}"
    return f"⚡ QUICK · WALL-CLOCK OPTIMIZER · since {stamp} UTC · {agent}"


def _skyview_line(records: Mapping[str, Any], plan: str | None, *, read: str, ask: str) -> str:
    """The `SkyView:` line strictly from Room.program(P), never guessed."""
    skyview = records.get("skyview")
    if skyview:
        return f"{skyview} (the program's engine record): {read}"
    if records.get("skyview_known") is False:
        return f"unknown: the engine's program record could not be read; ask the Conductor for it {ask}"
    if records.get("quick") and plan:
        return f"none recorded; this quick program's job {plan} stands in: read it in full {ask}"
    return f"none recorded in the engine: ask the Conductor for it {ask}"


def _program_prompt_context(
    prog: Mapping[str, Any],
    *,
    parent: str,
    hot_list: str | None = None,
) -> dict[str, Any]:
    """Build prompt metadata strictly from Room.program(P) and explicit CLI flags (zero Workflowy scan)."""
    pm = prog.get("project_map")
    return {
        "name": str(prog.get("title") or ""),
        "quick": prog.get("kind") == "quick",
        "kind": prog.get("kind"),
        "plan": prog.get("brief"),
        "maps": [str(pm)] if pm else [],
        "skyview": prog.get("skyview"),
        "skyview_known": True,
        "notes_ap": parent,
        "hot_list": {"handle": hot_list} if hot_list else None,
    }


# @beacon[
#   id=oc-optimizer@compose_prompt,
#   slice_labels=opc-optimizer-clock,opc-basic,opc-addressing,
#   kind=ast,
#   comment=Composes clock, Tower and veto prompts from Room facts and explicit flags. Clock cites CLEANLINESS_CLAUSE [ap:DP9V2W], keeps Manager notices and optimizer done followed by the closing covering stop. Tower and veto retain the SkyView and three architecture rules, finish with a covering done stop carrying the verdict note, and keep the one launch ring armed across intermediate waiting; they never call optimizer done.,
# ]
def compose_prompt(
    *,
    program: str,
    records: Mapping[str, Any],
    since: float | None = None,
    until: float | None = None,
    digest_path: str | None = None,
    previous: Mapping[str, Any] | None = None,
    allocator: dict[str, Any] | None = None,
    closed: Any,
    note: str | None,
    mode: str = "clock",
) -> str:
    """Compose mode-specific prompts; reviewer outcomes ride the existing launch ring."""
    plan = records.get("plan")
    plan_line = (f"the job {plan}" if records.get("quick") else f"brief {plan}") if plan else "none recorded"
    maps = ", ".join(records.get("maps") or []) or "none recorded"
    alloc = _allocator_line(allocator, closed)
    title = _title(str(records.get("name") or ""))
    note_text = note.strip() if note and note.strip() else "nothing"
    oc_path = stable_entry("scripts/oc.sh", origin=__file__)
    kind_word = "quick" if records.get("quick") else (records.get("kind") or "full")

    if mode == "veto":
        skyview_line = _skyview_line(records, plan, read="read it in full before you rule", ask="before you rule")
        return "\n".join([
            "session_role: SIDE_CHANNEL_VETO",
            (
                f"You are this program's side-channel veto seat. Read your page first, in full: {VETO_PAGE}. "
                "Hold Dan's taut rope with both ends equally strong: no core-data-model side channels on one end "
                "and no top-heavy edge-case over-design on the other, while keeping ordinary used features. "
                "Your one job is to rule `pass` or `fail` on the draft named below under Dan's three permanent "
                "architecture rules, in priority order: "
                "(1) Overriding everything — no top-heavy edge-case over-design: do not fail a draft or demand "
                "top-heavy over-design for unnecessary, irrelevant edge cases Dan would not care about (never "
                "happened in the records, tiny, or only he could cause by hand) simply to take \"never removing a "
                "feature\" literally, and actively `fail` top-heavy machinery, speculative guards, or transition "
                "perfectionism added for such unimportant edge cases — route: "
                "`delete: keep simple behavior (at most one Tolerated line)` (Dan: \"Veto the vetoes. If they're "
                "addressing unnecessary, irrelevant edge cases that I don't care a whit about, just say no.\"). "
                "(2) Second — do not remove features for the sake of a clean architecture or of avoiding side channels: "
                "a draft that cuts an ordinary used feature instead of supporting it on first-class facts fails like "
                "a side channel, and a side channel kept to save a feature fails too. "
                "(3) Third — no side channels: one domain model, one writer and one read API — fail any side channel, "
                "inferred or guessed state, or brittle, made-up algorithm that does not use the ground truth at the core "
                "of the data model; this targets the core data model on ordinary paths, not harmless tiny edge-case "
                "imperfections. "
                "Never rule on correctness or fit. You edit nothing but this socket."
            ),
            "",
            f"Program: {program} · {kind_word} · {title}",
            f"SkyView: {skyview_line}",
            f"From the Conductor: {note_text}",
            "",
            f"Run every oc_* command as bash {oc_path} ‹name›.",
            "End with `pass` or `fail` in `## Result` of this socket; each `fail` names the mechanism and where it "
            "sits, the feature or edge case it touches, and the route — either the first-class route that keeps the "
            "feature, `delete: keep simple behavior (at most one Tolerated line)`, or `no clean fit` — nothing else.",
            (
                f'After writing `## Result`, cover your newest handled input with `bash {oc_path} '
                'card --done --covers M-‹n› --note "[ap:SOCK]: <pass|fail>"`, using this socket and your verdict '
                "(without `--close` while kept open). That done stop fires the program's launch ring once with "
                "the verdict. While waiting on the Desk, pause with `oc.sh card --waiting --covers M-‹n›`; "
                "intermediate waiting keeps the launch ring armed until you rule."
            ),
        ]) + "\n"

    if mode == "tower":
        skyview_line = _skyview_line(
            records,
            plan,
            read="read it in full before your first round, reread it before you rule",
            ask="before your first round",
        )
        return "\n".join([
            "session_role: WALLCLOCK_OPTIMIZER",
            (
                f"You are this program's wall-clock optimizer in **Tower mode** (one combined flight by default, or "
                f"optional takeoff and landing when chosen by the caller — never your choice to split). Read your manual "
                f"first: {MANUAL} (§6). You sit outside the program as a control tower: not an audit, no code or "
                "specification edits, and no design proposals of your own. Grill the specification author in `grill-me` "
                "frontier rounds using `CODEBASE-DESIGN.md` vocabulary (checking committed ground truth first and pressing "
                "the deletion test on the Architecture delta), and write your clearance ruling (`cleared` or `not cleared`, "
                "with unanswered questions and any curation pass ordered or started) in `## Result` of this socket."
            ),
            "",
            (
                "**🏛️ Your primary purpose is correct architecture: your absolute first priority, with no exceptions** "
                "(permanently, for every program, every flight, and both halves of a dual Tower). Enforce Dan's three "
                "permanent architecture rules in priority order: "
                "(1) Overriding everything — never hold clearance for an edge case Dan would not care about (never "
                "happened in the records, tiny, or only he could cause by hand), and do not demand top-heavy "
                "over-design simply to take \"never removing a feature\" literally: the simple behavior stands with "
                "at most one line under Tolerated (Dan: \"Veto the vetoes. If they're addressing unnecessary, "
                "irrelevant edge cases that I don't care a whit about, just say no.\"; manual §6). Equally, top-heavy "
                "machinery, speculative guards, or transition perfectionism added for unimportant edge cases or "
                "transitions also blocks clearance (`not cleared`, route: "
                "`delete: keep simple behavior (at most one Tolerated line)`). "
                "(2) Second — do not remove features for the sake of a clean architecture or of avoiding side channels: "
                "never clear a delta that cuts a feature instead of supporting it on first-class facts "
                "(\"Don't remove features. Instead, ask whether or not the feature can be supported or not.\"; Dan; "
                "manual §6). "
                "(3) Third — no side channels, one domain model, one writer and one read API: never rule `cleared` on "
                "a weak or brittle architecture unless the human has specifically approved it (a recorded ruling, cited "
                "by handle): no side channel or second path to a fact, no inferred, guessed or pieced-together state, "
                "no brittle heuristics (timeouts, scans, leftovers, events that must arrive), no unnecessary "
                "non-first-class rows or data types. "
                "The program's SkyView (the `SkyView:` line below), "
                "read in full first, says what correct architecture means for this program."
            ),
            "",
            f"Program: {program} · {kind_word} · {title}",
            f"SkyView: {skyview_line}",
            f"Plan: {plan_line}",
            f"Project Maps: {maps}",
            f"Allocator line: {alloc}",
            f"From the Conductor: {note_text}",
            "",
            f"Run every oc_* command as bash {oc_path} ‹name›.",
            "End with your clearance ruling (`cleared` or `not cleared`) in `## Result` of this socket, opening with "
            "one line confirming in writing that you read the SkyView in full and held architecturally correct design "
            "above every other decision; never overwrite the clock-mode `🏎️ Wall-clock hot list` and never call "
            "`oc.sh optimizer done`.",
            (
                f'After writing `## Result`, cover your newest handled input with `bash {oc_path} '
                'card --done --covers M-‹n› --note "[ap:SOCK] <stage>: <cleared|not cleared>"`, using this socket, '
                "stage and verdict (without `--close` while kept open). That done stop fires the program's "
                "launch ring once with the verdict. While waiting on an author answer, pause with "
                "`oc.sh card --waiting --covers M-‹n›`; intermediate waiting keeps the launch ring armed until you rule."
            ),
        ]) + "\n"

    hot = records.get("hot_list")
    parent_ref = records.get("notes_ap") or program
    hot_handle = hot["handle"] if isinstance(hot, Mapping) and hot.get("handle") else None
    if hot_handle:
        hot_line = f"{hot_handle} (rewrite it in place)"
    else:
        hot_line = f"none yet (create `🏎️ Wall-clock hot list` beneath {parent_ref})"
    if previous:
        prev_sid = previous.get("session") or previous.get("by") or "—"
        prev_at = _iso(_number(previous.get("at"))) or "—"
        prev = f"{prev_sid}, done {prev_at}"
    else:
        prev = "none"
    return "\n".join([
        "session_role: WALLCLOCK_OPTIMIZER",
        (
            f"You are this program's wall-clock optimizer (clock mode). Read your manual first: {MANUAL}. "
            "Press its specific doubts against Dan's L1/L2 words in the memory, weigh every non-L1/L2 rule by level "
            "(ordering ruled-out records deleted from Workflowy), and propose program-shape cuts viciously: Dan's shape "
            "words are often casual guesses, so make clear reward-to-risk cuts as Act-now rulings and send real "
            "quality/risk trade-offs on his shape words to the Desk through the inbox "
            "(`oc.sh steer --manager --notice --file F`; encouraged, never required; best effort). "
            "Substantive product and safety words stay protected."
        ),
        "",
        f"Program: {program} · {kind_word} · {title}",
        f"Window: since {_iso(since) or 'the first worker'} until {_iso(until)}",
        f"Digest: {digest_path} (JSON beside it). Read it first.",
        f"Cleanliness & handoff clause: {CLEANLINESS_CLAUSE} (judge `## Program cleanliness & handoff signals` in the digest; write `Cleanliness: quiet` or ≤ 3 binding Fix-Now items in `## Cleanliness & handoff` on the hot list).",
        f"Hot list: {hot_line}",
        f"Previous done: {prev}",
        f"Plan: {plan_line}",
        f"Project Maps (the test must-read is there; their standing rules, like every rule an agent set, are yours to question: manual §0): {maps}",
        f"Allocator line: {alloc}",
        f"From the Conductor: {note_text}",
        "",
        f"Run every oc_* command as bash {oc_path} ‹name›.",
        "End with two acts in order:",
        f'1. oc.sh optimizer done "{program}" --hot-list "{hot_handle or "[ap:H]"}" --next ‹duration|none›',
        "2. oc.sh card --done --covers M-‹n› --close (where M-‹n› is the newest input you handled)",
    ]) + "\n"


async def _capture(parent: str, name: str, content: str, tags: tuple[str, ...] = ("prog-recon",)) -> str:
    from oc_common import WorkflowyHTTP, note_json

    async with WorkflowyHTTP() as wf:
        reply = await wf.call(
            "anchor",
            "point.capture",
            {
                "parent_handle": parent,
                "name": name,
                "content": content,
                "ap_id": "auto",
                "tags": list(tags),
            },
        )
    j = note_json(reply) or {}
    ap = (j.get("detail") or {}).get("ap_id") or j.get("ap_id")
    if j.get("success") is False or not re.fullmatch(r"\[ap:[A-Z0-9]+\]", str(ap or "")):
        raise RuntimeError(f"the capture returned no AP-ID: {str(reply)[:200]}")
    return ap


def write_socket(parent: str, name: str, content: str, tags: tuple[str, ...] = ("prog-recon",)) -> str:
    """Capture one socket page via anchor.point.capture (no deadline wrapper, no forbidden fields)."""
    return asyncio.run(_capture(parent, name, content, tags))


def _precheck_neon_gate(active_room: Any) -> list[dict[str, str]]:
    """Check sole engine.neon_gate.require_open before socket capture; return refused entry when closed."""
    from engine import neon_gate as engine_neon_gate
    from engine.state import StateRefused

    try:
        engine_neon_gate.require_open(active_room)
    except StateRefused as exc:
        return [{"pool": "neon", "reason": exc.code, "detail": exc.message}]
    return []


def _precheck_veto_author_family(
    active_room: Any,
    author_session: str,
    *,
    catalog: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Refuse every model in the author session's declared maker family via Room.session + provider catalog."""
    import allocator_providers

    sid = str(author_session or "").strip()
    if not sid:
        raise ValueError("invalid_argument: --author-session requires a non-empty session id")
    ans = active_room.session(sid, live=False)
    if not isinstance(ans, Mapping) or ans.get("ok") is not True or not isinstance(ans.get("data"), Mapping):
        raise ValueError(
            f"author_session_unreadable: {_room_error(ans if isinstance(ans, Mapping) else {}, f'session {sid} not found')}"
        )
    data = ans["data"]
    raw_model = data.get("model") or data.get("requested_model")
    if not isinstance(raw_model, str) or not raw_model.strip():
        raise ValueError(f"author_model_not_recorded: session {sid} has no recorded model or requested_model")
    bare_model = raw_model.strip().split("#", 1)[0]
    provider_data = (
        catalog
        if isinstance(catalog, Mapping) and isinstance(catalog.get("models"), Mapping)
        else allocator_providers.load_provider_data()
    )
    models = provider_data.get("models") if isinstance(provider_data, Mapping) else None
    if not isinstance(models, Mapping):
        raise ValueError("provider_catalog_unreadable: provider catalog lacks models table")
    entry = models.get(bare_model)
    family = entry.get("family") if isinstance(entry, Mapping) else None
    if not isinstance(family, str) or not family.strip():
        raise ValueError(f"author_family_unknown: model {bare_model!r} (from {sid}) has no declared maker family")
    return [
        {
            "model": model_id,
            "reason": "same_family_as_author",
            "detail": f"author session {sid} uses maker family {family}",
        }
        for model_id, row in sorted(models.items())
        if isinstance(row, Mapping) and row.get("family") == family
    ]


# @beacon[
#   id=oc-optimizer@seat_command,
#   slice_labels=opc-optimizer-clock,opc-program-core,
#   kind=ast,
#   comment=Build the U2-P5 oc_seat.sh quick command forwarding optional --ladder (omitting --agent on default ladder starts while preserving optional explicit --agent) with explicit --row (ANALYST.wallclock, ANALYST.tower, or ANALYST.veto), --no-wait, --json, and optional --keep-open strictly for ANALYST.tower and ANALYST.veto (Option 4A; ANALYST.wallclock unconditionally refuses --keep-open).,
# ]
def seat_command(
    agent: str | None,
    socket: str,
    program: str | None,
    *,
    row: str = ROW,
    ladder: str | None = None,
    keep_open: bool = False,
    script: Path | None = None,
) -> list[str]:
    """U2-P5 launch command: oc_seat.sh quick [--ladder L] [--agent A] … --row ‹row› --no-wait --json (plus --keep-open for tower|veto only)."""
    if keep_open and row == ROW:
        raise ValueError("ANALYST.wallclock must never pass --keep-open")
    has_agent = isinstance(agent, str) and bool(agent.strip())
    has_ladder = isinstance(ladder, str) and bool(ladder.strip())
    if not has_agent and not has_ladder:
        raise ValueError("seat_command requires a non-empty agent or ladder")
    cmd = [
        "bash",
        str(script or SEAT_SCRIPT),
        "quick",
        *(["--ladder", ladder] if has_ladder else []),
        *(["--agent", agent] if has_agent else []),
        "--socket",
        socket,
        *(["--program", program] if program else []),
        "--row",
        row,
        "--no-wait",
        "--json",
    ]
    if keep_open and row in (TOWER_ROW, VETO_ROW):
        cmd.append("--keep-open")
    return cmd


def start_seat(
    agent: str | None,
    socket: str,
    program: str | None,
    *,
    row: str = ROW,
    ladder: str | None = None,
    keep_open: bool = False,
) -> dict[str, Any]:
    """Run oc_seat.sh quick [--ladder L] [--agent A] … --row ‹row› --no-wait --json [--keep-open] --receipt-file F -> typed dict with session, message_id, ring_id, ring_to, output, returncode."""
    from oc_receipt import read_receipt_file

    with tempfile.TemporaryDirectory() as temporary:
        receipt_path = Path(temporary) / "receipt.json"
        done = subprocess.run(
            [
                *seat_command(agent, socket, program, row=row, ladder=ladder, keep_open=keep_open, script=HERE / "oc_seat.sh"),
                "--receipt-file",
                str(receipt_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        out = (done.stdout or "") + (done.stderr or "")
        try:
            receipt = read_receipt_file(receipt_path)
        except ValueError:
            receipt = None
    session = receipt.get("session") if isinstance(receipt, dict) else None
    message_id = receipt.get("message_id") if isinstance(receipt, dict) else None
    ring_id = receipt.get("ring_id") if isinstance(receipt, dict) else None
    ring_to = receipt.get("ring_to") if isinstance(receipt, dict) else None
    return {
        "session": session if isinstance(session, str) and session else None,
        "message_id": message_id if type(message_id) is int and message_id >= 1 else None,
        "ring_id": ring_id if type(ring_id) is int and ring_id >= 1 else None,
        "ring_to": ring_to if isinstance(ring_to, str) and ring_to.strip() else None,
        "output": out,
        "returncode": done.returncode,
    }


def resume_seat(
    session: str,
    socket: str,
    *,
    program: str,
    mode: str,
    store: Any = None,
    caller: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Deliver a warm-resume socket and completion ring atomically in ONE Store.write('state') tx after enforcing current core sessions.holds_program_authority(allow_desk_run=True, allow_role_desk=False)."""
    from engine.msg.store import Mail
    from engine.msg.vocab import MailError
    from engine.state import StateRefused, sessions as state_sessions
    import oc_ring

    program = _handle(program)
    active_store, _room, owned = _open_store_and_room(store=store)
    try:
        mail = Mail(active_store)
        with active_store.write("state") as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            if not state_sessions.holds_program_authority(
                tx,
                caller_row,
                program,
                allow_desk_run=True,
                allow_role_desk=False,
            ):
                raise StateRefused(
                    "no_authority",
                    f"caller {caller_row['id']} holds neither program:{program} nor role:primary "
                    "(nor an active open desk-run)",
                )
            waiter = state_sessions.waiter_address_for(caller_row)
            row, _created = mail.send(
                kind="steer",
                to=session,
                delivery="steer",
                key=f"optimizer:resume:{program}:{socket}",
                body=f"Warm resume ({mode}) for {program}: read {socket} and follow it.",
                record=socket,
                env=env,
                tx=tx,
            )
            mid = int(row["id"])
            ring_key = f"ring:{waiter}:{mid}"
            ring_row, ring_created = mail.send(
                kind="ring",
                to=waiter,
                delivery="steer",
                key=ring_key,
                wake=f"covered:{mid}",
                body=f"session {session} wake on M-{mid}",
                record=socket,
                env=env,
                tx=tx,
            )
            if not ring_created:
                oc_ring._verify_ring_parity(
                    ring_row,
                    key=ring_key,
                    expected_to=waiter,
                    expected_wake=f"covered:{mid}",
                    expected_delivery="steer",
                    expected_kind="ring",
                )
        return {
            "ok": True,
            "returncode": 0,
            "message_id": mid,
            "ring_id": int(ring_row["id"]),
            "ring_to": waiter,
            "error": None,
        }
    except StateRefused as exc:
        return {
            "ok": False,
            "returncode": 1,
            "message_id": None,
            "ring_id": None,
            "ring_to": None,
            "error": f"{exc.code}: {exc.message}",
        }
    except MailError as exc:
        return {
            "ok": False,
            "returncode": 1,
            "message_id": None,
            "ring_id": None,
            "ring_to": None,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        _close_if_owned(active_store, owned)


def format_completion_wake(
    sid: str,
    *,
    message_id: int | None,
    ring_id: int | None,
    ring_to: str | None,
) -> str:
    """Format the one outcome ring or its idempotent arming command from typed receipt facts."""
    if message_id is not None and ring_id is not None and ring_to:
        return (
            f"🛎️ Input wake armed for {sid}: ring M-{ring_id} -> {ring_to} "
            f"(single-shot outcome for M-{message_id}; waiting keeps it armed; "
            f"idempotent: oc.sh ring --on M-{message_id})"
        )
    if message_id is not None:
        return (
            f"🛎️ Input wake for {sid}: oc.sh ring --on M-{message_id} "
            f"(single-shot outcome for M-{message_id}; waiting keeps it armed)"
        )
    return (
        f"🛎️ Input wake for {sid}: first-input message_id unavailable in receipt; "
        f"inspect oc.sh room mail --to {sid} --newest before arming oc.sh ring --on M-<id>."
    )


# --------------------------------------------------------------------------------------------- CLI verbs


# @beacon[
#   id=oc-optimizer@cmd_start,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Start a clock pass, Tower or veto after existing authority, policy and slot checks; choose through choose_seat (with optional --author-session maker-family exclusion in veto mode via Room.session + provider catalog), resolve the capture parent and use typed launch receipts. A blocking clock notice only teaches the release reason. Tower/veto keep open and their one outcome ring stays armed across waiting; clock and skip_clear behavior is unchanged.,
# ]
def cmd_start(
    program: str,
    *,
    agent: str | None = None,
    note: str | None = None,
    socket_parent: str | None = None,
    hot_list: str | None = None,
    author_session: str | None = None,
    dry_run: bool = False,
    mode: str = "clock",
    store: Any = None,
    room: Any = None,
    env: Mapping[str, str] | None = None,
    caller: str | None = None,
    now: float | None = None,
    catalog: Mapping[str, Any] | None = None,
) -> int:
    """Start one pass; a blocking clock notice names the release reason operand without releasing it."""
    from engine.optimizer.store import record_pass_event
    from engine.state import StateRefused

    if mode not in MODES:
        print(f"❌ --mode {mode!r}: choose clock, tower or veto")
        return 2
    tower, veto = mode == "tower", mode == "veto"
    if author_session is not None and not veto:
        print("❌ --author-session is only valid with --mode veto. Nothing started.")
        return 2
    if veto and not (note and note.strip()):
        print(
            "❌ --mode veto rules on one specification draft or remediation revision: name it in --note-file "
            "(its handle and rev, its author's session id, and on a remediation round the `fail` it answers). "
            "Nothing started."
        )
        return 2

    program = _handle(program)
    ts = _now() if now is None else float(now)
    row_name = TOWER_ROW if tower else VETO_ROW if veto else ROW
    ladder_name = VETO_LADDER if veto else LADDER

    active_store, active_room, owned = _open_store_and_room(store=store, room=room, read_only=dry_run)
    try:
        try:
            _require_holder(active_store, program, caller=caller, env=env)
        except StateRefused as exc:
            print(f"❌ {exc.code}: {exc.message}")
            return 2

        try:
            prog = _read_program(active_room, program)
        except Exception as exc:  # noqa: BLE001 — loud failure
            print(f"❌ {program}'s program record could not be read ({exc}); nothing started")
            return 1

        parent = _handle(socket_parent) if socket_parent else prog.get("notes_ap")
        if not parent:
            print(
                f"❌ working_notes_not_recorded: {program} has no recorded notes_ap and no --socket parent was given; "
                "nothing started"
            )
            return 2

        summary: dict[str, Any] = {}
        if mode == "clock":
            open_ans = active_room.running_sessions(program=program, live=False)
            if not isinstance(open_ans, Mapping) or open_ans.get("ok") is not True:
                print(f"❌ Running sessions are unreadable for {program} ({_room_error(open_ans, 'running_sessions failed')}); nothing started.")
                return 1
            clock_open = [s["id"] for s in open_ans.get("items") or () if s.get("row") == ROW]
            sum_ans = active_room.optimizer_program_summary(program, open_pass_sessions=clock_open)
            if not isinstance(sum_ans, Mapping) or sum_ans.get("ok") is not True:
                print(
                    f"❌ optimizer summary unreadable for {program} "
                    f"({_room_error(sum_ans, 'optimizer_program_summary failed')}); nothing started"
                )
                return 1
            summary = sum_ans["data"]
            released = set(summary.get("released_open_sessions") or ())
            blocking = [sid for sid in clock_open if sid not in released]
            if blocking:
                print(
                    f"⛔ a wall-clock optimizer pass already runs in {program}: {', '.join(blocking)}. "
                    f"Nothing started; no input was created by this attempt. "
                    f"Inspect with oc.sh optimizer status {program} or release a stale session with "
                    f"oc.sh optimizer release {program} --session {blocking[0]} --why-file F. "
                    "F must contain your actual release reason."
                )
                return 2

        try:
            allocator, closed = _read_allocator(active_room, program, prog)
        except Exception as exc:  # noqa: BLE001 — loud failure
            print(f"❌ {program}'s allocator authority could not be read ({exc}); nothing started")
            return 1

        from oc_seat_posture import SeatChoiceError, choose_seat as posture_choose_seat

        pre_refused = _precheck_neon_gate(active_room)
        if veto and author_session is not None:
            try:
                pre_refused.extend(
                    _precheck_veto_author_family(active_room, author_session, catalog=catalog)
                )
            except ValueError as exc:
                print(f"❌ {exc}; nothing started")
                return 2

        explicit = (agent if agent.startswith("quick-") else f"quick-{agent}") if agent else None
        seat: dict[str, Any] | None = None
        choice_error: str | None = None
        passed: list[str] = []
        try:
            choice = posture_choose_seat(
                ladder_name,
                program,
                explicit,
                None,
                None,
                refused=pre_refused,
                room=active_room,
                catalog=catalog,
                prefer_quick=True,
            )
        except SeatChoiceError as exc:
            choice_error = f"{exc.code}: {exc}"
            passed = _format_passed_over(exc.passed_over)
        else:
            passed = _format_passed_over(choice.passed_over)
            if choice.agent:
                seat = {
                    "agent": choice.agent,
                    "model": choice.model,
                    "pool": choice.pool,
                    "ladder": choice.ladder,
                    "rung": choice.rung,
                }
            else:
                choice_error = f"seat_agent_missing: choice for {ladder_name} resolved no agent name"

        last_done = summary.get("last_done") if isinstance(summary.get("last_done"), dict) else None
        resolved_hot = (
            _handle(hot_list)
            if hot_list
            else (last_done.get("hot_list") if last_done and last_done.get("hot_list") else None)
        )
        records = _program_prompt_context(prog, parent=parent, hot_list=resolved_hot)
        kind_word = "quick" if records["quick"] else (records.get("kind") or "full")
        prog_title = _title(records["name"])[:90]
        if tower:
            print(f"🗼 The Tower · wall-clock optimizer · {program} · {kind_word} · {prog_title}")
        elif veto:
            print(f"🛑 The side-channel veto seat · {program} · {kind_word} · {prog_title}")
        else:
            print(f"🏎️ Wall-clock optimizer · {program} · {kind_word} · {prog_title}")
            if last_done:
                print(f"   last done: {last_done.get('session') or last_done.get('by')} at {_iso(last_done.get('at'))}")
            else:
                print("   last done: none")

        print(f"   ladder {ladder_name} · allocator {_allocator_line(allocator, closed)}")
        if not seat:
            detail = choice_error or "; ".join(passed) or "the ladder is empty"
            print(
                f"⏳ no rung of {ladder_name} is open ({detail}). Nothing below "
                f"frontier runs{'' if veto else ' this pass'}; or name another frontier seat with --agent. "
                "Nothing started."
            )
            return 3
        print(
            f"   seat: {seat['agent']} ({seat.get('rung') or seat.get('ladder') or '--agent'}"
            + (f", pool {seat['pool']}" if seat.get("pool") else "")
            + ")"
            + (f" · passed over: {'; '.join(passed)}" if passed else "")
        )

        digest_path, window_since = None, None
        if tower or veto:
            title = socket_title(ts, seat["agent"], mode=mode)
            prompt = compose_prompt(
                program=program,
                records=records,
                allocator=allocator,
                closed=closed,
                note=note,
                mode=mode,
            )
        else:
            since = _number(last_done.get("at")) if last_done else None
            if dry_run:
                digest_path = f"{DIGEST_DIR}/{_core(program)}/‹stamp›/digest.md"
                window_since = since
            else:
                path, d = digest(
                    program,
                    int(since * 1000) if since else None,
                    int(ts * 1000),
                    room=active_room,
                )
                digest_path = str(path)
                window_since = (d["window"]["since"] or 0) / 1000 or since
                print(f"   digest: {digest_path}")
            title = socket_title(window_since or ts, seat["agent"])
            prompt = compose_prompt(
                program=program,
                records=records,
                since=window_since,
                until=ts,
                digest_path=digest_path,
                previous=last_done,
                allocator=allocator,
                closed=closed,
                note=note,
                mode="clock",
            )

        keep_open = tower or veto
        launch_ladder = seat.get("ladder") or None
        launch_agent = explicit if explicit else (None if launch_ladder else seat["agent"])

        if dry_run:
            print(f"   socket (not written): {title} #prog-recon beneath {parent}")
            print("   its prompt:\n" + "\n".join("     │ " + line for line in prompt.rstrip("\n").splitlines()))
            print(
                "   would run: "
                + " ".join(
                    seat_command(
                        launch_agent,
                        "[ap:‹socket›]",
                        program,
                        row=row_name,
                        ladder=launch_ladder,
                        keep_open=keep_open,
                    )
                )
            )
            print("🧪 dry run: nothing written, nothing started; no input was created.")
            return 0

        if mode == "clock":
            last_skip = summary.get("last_skip")
            if isinstance(last_skip, Mapping) and last_skip.get("kind") == "skip":
                try:
                    record_pass_event(
                        active_store,
                        program=program,
                        kind="skip_clear",
                        caller=caller,
                        env=env,
                        now=ts,
                    )
                except StateRefused as exc:
                    print(f"❌ {exc.code}: {exc.message}")
                    return 2

        try:
            socket = write_socket(parent, title, prompt)
        except Exception as exc:  # noqa: BLE001 — loud failure
            print(f"❌ the socket could not be written beneath {parent} ({' '.join(str(exc).split())[:200]}); nothing started")
            return 1
        print(f"   socket: {socket}")

        try:
            started = start_seat(
                launch_agent,
                socket,
                program,
                row=row_name,
                ladder=launch_ladder,
                keep_open=keep_open,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            started = {
                "session": None,
                "message_id": None,
                "ring_id": None,
                "ring_to": None,
                "output": f"{type(exc).__name__}: {exc}",
                "returncode": 1,
            }
        sid = started.get("session") if isinstance(started, Mapping) else None
        out = str(started.get("output") or "") if isinstance(started, Mapping) else ""
        code = int(started.get("returncode", 1)) if isinstance(started, Mapping) else 1
        if not sid:
            tail = "\n".join(out.strip().splitlines()[-6:])
            print(
                f"❌ the seat did not start (exit {code}); the socket {socket} is written. Start it by hand:\n   "
                + " ".join(
                    seat_command(
                        launch_agent,
                        socket,
                        program,
                        row=row_name,
                        ladder=launch_ladder,
                        keep_open=keep_open,
                    )
                )
                + f"\n{tail}"
            )
            return 1

        wake_line = format_completion_wake(
            sid,
            message_id=started.get("message_id"),
            ring_id=started.get("ring_id"),
            ring_to=started.get("ring_to"),
        )
        if veto:
            print(f"🚀 Veto seat started: {sid} · {seat['agent']} · socket {socket}")
            print(wake_line)
            return 0
        if tower:
            print(f"🚀 Tower started: {sid} · {seat['agent']} · socket {socket}")
            print(wake_line)
            return 0
        print(f"🚀 pass started: {sid} · {seat['agent']} · socket {socket}")
        print(wake_line)
        return 0
    finally:
        _close_if_owned(active_store, owned)


# @beacon[
#   id=oc-optimizer@cmd_resume,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Resume a running or stopped Tower or veto with unchanged authority, program, mode and purge checks. Preserve capture-parent resolution and the one-transaction steer plus outcome ring through waiter_address_for; intermediate waiting retains that ring and only authoritative outcomes release it.,
# ]
def cmd_resume(
    program: str,
    session: str,
    *,
    mode: str,
    note: str | None = None,
    socket_parent: str | None = None,
    dry_run: bool = False,
    store: Any = None,
    room: Any = None,
    env: Mapping[str, str] | None = None,
    caller: str | None = None,
    now: float | None = None,
) -> int:
    from engine.state import StateRefused

    if mode not in ("tower", "veto"):
        print(f"❌ --mode {mode!r}: resume takes tower or veto; a clock pass is started fresh. Nothing resumed.")
        return 2
    veto = mode == "veto"
    if veto and not (note and note.strip()):
        print(
            "❌ --mode veto rules on one specification draft or remediation revision: name it in --note-file "
            "(its handle and rev, its author's session id, and on a remediation round the `fail` it answers). Nothing resumed."
        )
        return 2
    if not SID.fullmatch(session or ""):
        print(f"❌ {session!r} is not a session id (ses_…, cc-… or agy-…). Nothing resumed.")
        return 2

    program = _handle(program)
    ts = _now() if now is None else float(now)
    expected_row = VETO_ROW if veto else TOWER_ROW

    active_store, active_room, owned = _open_store_and_room(store=store, room=room, read_only=dry_run)
    try:
        try:
            _require_holder(active_store, program, caller=caller, env=env)
        except StateRefused as exc:
            print(f"❌ {exc.code}: {exc.message}")
            return 2

        sess_ans = active_room.session(session, live=False)
        if not isinstance(sess_ans, Mapping) or sess_ans.get("ok") is not True or not isinstance(sess_ans.get("data"), dict):
            code = (sess_ans.get("code") if isinstance(sess_ans, Mapping) else None) or "no_session_row"
            msg = _room_error(sess_ans if isinstance(sess_ans, Mapping) else {}, f"session {session} has no readable row")
            print(f"❌ {code if code not in msg else ''} {msg}".strip())
            return 2
        sess = sess_ans["data"]
        if sess.get("program") != program:
            print(f"❌ wrong_program: session {session} belongs to {sess.get('program')!r}, not {program}")
            return 2
        if sess.get("row") != expected_row:
            print(f"❌ wrong_row: session {session} has row {sess.get('row')!r}, expected {expected_row}")
            return 2
        if sess.get("purge_state") == "purged":
            print(f"❌ Session {session} is deleted; start a fresh seat.")
            return 2

        try:
            prog = _read_program(active_room, program)
        except Exception as exc:  # noqa: BLE001
            print(f"❌ {program}'s program record could not be read ({exc}); nothing resumed")
            return 1

        parent = _handle(socket_parent) if socket_parent else prog.get("notes_ap")
        if not parent:
            print(
                f"❌ working_notes_not_recorded: {program} has no recorded notes_ap and no --socket parent was given; "
                "nothing resumed"
            )
            return 2

        try:
            allocator, closed = _read_allocator(active_room, program, prog)
        except Exception as exc:  # noqa: BLE001
            print(f"❌ {program}'s allocator authority could not be read ({exc}); nothing resumed")
            return 1

        records = _program_prompt_context(prog, parent=parent)
        who = "the side-channel veto seat" if veto else "the Tower"
        kind_word = "quick" if records["quick"] else (records.get("kind") or "full")
        print(f"{'🛑' if veto else '🗼'} Warm resume of {who} · {session} · {program} · {kind_word} · {_title(records['name'])[:90]}")
        title = socket_title(ts, f"warm {session}", mode=mode)
        prompt = compose_prompt(
            program=program,
            records=records,
            allocator=allocator,
            closed=closed,
            note=note,
            mode=mode,
        )
        if dry_run:
            print(f"   socket (not written): {title} #prog-recon beneath {parent}")
            print("   its prompt:\n" + "\n".join("     │ " + line for line in prompt.rstrip("\n").splitlines()))
            print(f"   would send steer to {session} with record [ap:‹socket›]")
            print("🧪 dry run: nothing written, nothing sent.")
            return 0

        try:
            socket = write_socket(parent, title, prompt)
        except Exception as exc:  # noqa: BLE001
            print(f"❌ the socket could not be written beneath {parent} ({' '.join(str(exc).split())[:200]}); nothing resumed")
            return 1
        print(f"   socket: {socket}")

        res = resume_seat(
            session,
            socket,
            program=program,
            mode=mode,
            store=active_store,
            caller=caller,
            env=env,
        )
        if not res["ok"]:
            code = int(res.get("returncode") or 1)
            print(f"❌ the resume did not send (exit {code}); the socket {socket} is written: {res.get('error')}")
            return code
        print(f"🚀 {who[0].upper() + who[1:]} resumed warm: {session} · socket {socket} · M-{res['message_id']}")
        print(
            format_completion_wake(
                session,
                message_id=res["message_id"],
                ring_id=res["ring_id"],
                ring_to=res["ring_to"],
            )
        )
        return 0
    finally:
        _close_if_owned(active_store, owned)


# @beacon[
#   id=oc-optimizer@cmd_done,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer done "[ap:ROOT]" --hot-list "[ap:H]" --next 1h-12h|none [--why-file F]: writes one 'done' declaration row via engine.optimizer.store.record_pass_event (passing session=None so an unseated clock pass records its attested caller id); prints StateRefused code and exits non-zero on refusal.,
# ]
def cmd_done(
    program: str,
    hot_list: str,
    next_text: str,
    why: str | None,
    *,
    store: Any = None,
    env: Mapping[str, str] | None = None,
    caller: str | None = None,
    now: float | None = None,
) -> int:
    from engine.optimizer.store import record_pass_event
    from engine.state import StateRefused

    program = _handle(program)
    ts = _now() if now is None else float(now)
    hot = _handle(hot_list)
    if not re.fullmatch(r"\[ap:[A-Z0-9]{6}\]|[0-9a-f]{8}(?:-[0-9a-f-]{27})?", hot):
        print(f"❌ invalid_argument: --hot-list {hot_list!r} is not a handle ([ap:XXXXXX] or an 8-hex UUID segment)")
        return 2
    if next_text.strip().lower() == "none":
        if not (why or "").strip():
            print("❌ invalid_argument: --next none needs --why-file: say why nothing more can be gained")
            return 2
        next_at = None
    else:
        seconds = parse_duration(next_text)
        if seconds is None or not NEXT_RANGE_S[0] <= seconds <= NEXT_RANGE_S[1]:
            print(f"❌ invalid_argument: --next {next_text!r}: give a duration from 1h to 12h (e.g. 3h, 2h30m), or none")
            return 2
        next_at = ts + seconds

    active_store, _room, owned = _open_store_and_room(store=store)
    try:
        try:
            row = record_pass_event(
                active_store,
                program=program,
                kind="done",
                session=None,
                hot_list=hot,
                next_at=next_at,
                why=(why or "").strip() or None,
                caller=caller,
                env=env,
                now=ts,
            )
        except StateRefused as exc:
            print(f"❌ {exc.code}: {exc.message}")
            return 2
        print(
            f"✅ pass done recorded for {program} (row #{row['id']}, by {row['by']}): at {_iso(row['at'])} · "
            f"hot list {row['hot_list']} · next "
            + (
                f"declared {_iso(row['next_at'])} (in {_span(row['next_at'] - ts)})"
                if row["next_at"] is not None
                else f"none: {row['why']}"
            )
        )
        return 0
    finally:
        _close_if_owned(active_store, owned)


# @beacon[
#   id=oc-optimizer@cmd_skip,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer skip "[ap:ROOT]" --until UTC|duration|done --why-file F, or --clear: writes one 'skip' (skip_until epoch or null for until done) or 'skip_clear' row via engine.optimizer.store.record_pass_event; declarations only, never schedules or rings.,
# ]
def cmd_skip(
    program: str,
    until: str | None,
    why: str | None,
    clear: bool,
    *,
    store: Any = None,
    env: Mapping[str, str] | None = None,
    caller: str | None = None,
    now: float | None = None,
) -> int:
    from engine.optimizer.store import record_pass_event
    from engine.state import StateRefused

    program = _handle(program)
    ts = _now() if now is None else float(now)

    active_store, _room, owned = _open_store_and_room(store=store)
    try:
        if clear:
            try:
                row = record_pass_event(
                    active_store,
                    program=program,
                    kind="skip_clear",
                    caller=caller,
                    env=env,
                    now=ts,
                )
            except StateRefused as exc:
                print(f"❌ {exc.code}: {exc.message}")
                return 2
            print(f"✅ skip cleared for {program} (row #{row['id']}, by {row['by']})")
            return 0

        if not until or not (why or "").strip():
            print("❌ invalid_argument: skip needs --until ‹UTC time|duration|done› and --why-file F (or --clear)")
            return 2
        if until.strip().lower() == "done":
            skip_until = None
        else:
            skip_until = parse_time(until, ts)
            if skip_until is None or skip_until <= ts:
                print(f"❌ invalid_argument: --until {until!r}: give a future UTC time (2026-12-05T03:00Z), a duration (4h) or done")
                return 2
        try:
            row = record_pass_event(
                active_store,
                program=program,
                kind="skip",
                skip_until=skip_until,
                why=why.strip(),
                caller=caller,
                env=env,
                now=ts,
            )
        except StateRefused as exc:
            print(f"❌ {exc.code}: {exc.message}")
            return 2
        print(
            f"✅ {program}: skip recorded (row #{row['id']}, by {row['by']}) until "
            + ("the program is done" if row["skip_until"] is None else str(_iso(row["skip_until"])))
            + f" ({row['why'][:160]})"
        )
        return 0
    finally:
        _close_if_owned(active_store, owned)


# @beacon[
#   id=oc-optimizer@cmd_release,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer release "[ap:ROOT]" --session ID --why-file F: writes one 'release' declaration row via engine.optimizer.store.record_pass_event (which validates caller authority, program, and ANALYST.wallclock row); prints StateRefused code and exits non-zero on refusal.,
# ]
def cmd_release(
    program: str,
    session: str,
    why: str | None,
    *,
    store: Any = None,
    env: Mapping[str, str] | None = None,
    caller: str | None = None,
    now: float | None = None,
) -> int:
    from engine.optimizer.store import record_pass_event
    from engine.state import StateRefused

    program = _handle(program)
    ts = _now() if now is None else float(now)
    session_id, reason = (session or "").strip(), (why or "").strip()
    if not session_id or not reason:
        print("❌ invalid_argument: release needs --session ‹the pass's session id› and --why-file F")
        return 2

    active_store, _room, owned = _open_store_and_room(store=store)
    try:
        try:
            row = record_pass_event(
                active_store,
                program=program,
                kind="release",
                session=session_id,
                why=reason,
                caller=caller,
                env=env,
                now=ts,
            )
        except StateRefused as exc:
            print(f"❌ {exc.code}: {exc.message}")
            return 2
        print(
            f"✅ {program}: pass {row['session']} released (row #{row['id']}, by {row['by']}) at "
            f"{_iso(row['at'])} ({row['why'][:160]})"
        )
        return 0
    finally:
        _close_if_owned(active_store, owned)


def open_programs(room: Any, *, include_sealed: bool = False) -> list[dict[str, Any]]:
    """Page Room.programs strictly via Room (open programs by default; all when include_sealed=True)."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        answer = room.programs(
            lifecycle=None if include_sealed else "open",
            include_sealed=include_sealed,
            limit=100,
            cursor=cursor,
            live=False,
        )
        if not isinstance(answer, Mapping) or answer.get("ok") is not True:
            raise RuntimeError(_room_error(answer if isinstance(answer, Mapping) else {}, "programs unreadable"))
        items.extend(answer.get("items") or ())
        if not answer.get("has_more") or not answer.get("next_cursor"):
            break
        cursor = answer["next_cursor"]
    return items


# @beacon[
#   id=oc-optimizer@program_status,
#   slice_labels=opc-optimizer-clock,opc-room-api,
#   kind=ast,
#   comment=Ask Room.running_sessions for one program's exact clock, Tower and veto codebook rows before full projection. Partition only that used population and preserve retained releases, pass summaries and declaration facts.,
# ]
def program_status(
    program: str,
    now: float,
    *,
    room: Any,
    prog_row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read optimizer declarations and the exact running codebook rows at their Room owner."""
    prog = dict(prog_row) if prog_row is not None else _read_program(room, program)
    open_ans = room.running_sessions(program=program, rows=(ROW, TOWER_ROW, VETO_ROW), live=False)
    if not isinstance(open_ans, Mapping) or open_ans.get("ok") is not True:
        raise RuntimeError(_room_error(open_ans if isinstance(open_ans, Mapping) else {}, f"Running sessions are unreadable for {program}."))
    open_items = open_ans.get("items") or []
    clock_all = [s for s in open_items if s.get("row") == ROW]
    clock_ids = [s["id"] for s in clock_all]
    open_towers = [
        {"id": s["id"], "started_at": s.get("started_at"), "socket": s.get("socket")}
        for s in open_items
        if s.get("row") == TOWER_ROW
    ]
    open_vetoes = [
        {"id": s["id"], "started_at": s.get("started_at"), "socket": s.get("socket")}
        for s in open_items
        if s.get("row") == VETO_ROW
    ]

    sum_ans = room.optimizer_program_summary(program, open_pass_sessions=clock_ids)
    if not isinstance(sum_ans, Mapping) or sum_ans.get("ok") is not True:
        raise RuntimeError(_room_error(sum_ans if isinstance(sum_ans, Mapping) else {}, f"optimizer summary unreadable for {program}"))
    summary = sum_ans["data"]

    passes_ans = room.optimizer_passes(program, limit=10)
    if not isinstance(passes_ans, Mapping) or passes_ans.get("ok") is not True:
        raise RuntimeError(_room_error(passes_ans if isinstance(passes_ans, Mapping) else {}, f"optimizer_passes unreadable for {program}"))

    released_set = set(summary.get("released_open_sessions") or ())
    open_clock = [
        {"id": s["id"], "started_at": s.get("started_at"), "socket": s.get("socket")}
        for s in clock_all
        if s["id"] not in released_set
    ]
    last_done = summary.get("last_done")
    next_at = _number(last_done.get("next_at")) if isinstance(last_done, Mapping) else None
    return {
        "program": program,
        "title": prog.get("title"),
        "kind": prog.get("kind"),
        "lifecycle": prog.get("lifecycle"),
        "shows": prog.get("shows"),
        "last_done": last_done,
        "next_at_passed": bool(next_at is not None and next_at <= now),
        "last_skip": summary.get("last_skip"),
        "open_clock_passes": open_clock,
        "open_towers": open_towers,
        "open_vetoes": open_vetoes,
        "recent_releases": summary.get("recent_releases") or [],
        "released_open_sessions": summary.get("released_open_sessions") or [],
        "recent_passes": passes_ans.get("items") or [],
    }


def render_status(row: Mapping[str, Any], now: float) -> list[str]:
    title = _title(str(row.get("title") or ""))[:70] or "—"
    out = [
        f"{row['program']} · {title} · {row.get('kind') or 'not recorded'} · "
        f"{row.get('lifecycle') or 'not recorded'}"
    ]
    open_clock = row.get("open_clock_passes") or []
    if open_clock:
        out.append("   open clock pass: " + ", ".join(s["id"] for s in open_clock))
    else:
        out.append("   open clock pass: none")

    done = row.get("last_done")
    if isinstance(done, Mapping):
        next_at = _number(done.get("next_at"))
        if next_at is not None:
            passed_note = (
                f" (declared next_at passed {_span(now - next_at)} ago; display only)"
                if row.get("next_at_passed")
                else f" (in {_span(next_at - now)})"
            )
            next_desc = f"next_at {_iso(next_at)}{passed_note}"
        else:
            next_desc = f"none ({done.get('why') or '—'})"
        hot = f" · hot list {done['hot_list']}" if done.get("hot_list") else ""
        sess = f" · session {done['session']}" if done.get("session") else ""
        out.append(f"   last done: {_iso(done.get('at'))} by {done.get('by')}{sess}{hot} · {next_desc}")
    else:
        out.append("   last done: none")

    skip = row.get("last_skip")
    if isinstance(skip, Mapping):
        if skip.get("kind") == "skip":
            until = "done" if skip.get("skip_until") is None else str(_iso(skip.get("skip_until")))
            out.append(f"   skip: until {until} · by {skip.get('by')} at {_iso(skip.get('at'))} · {skip.get('why')}")
        elif skip.get("kind") == "skip_clear":
            out.append(f"   skip: cleared at {_iso(skip.get('at'))} by {skip.get('by')}")
    else:
        out.append("   skip: none")

    towers = row.get("open_towers") or []
    if towers:
        out.append("   open towers (display): " + ", ".join(s["id"] for s in towers))
    vetoes = row.get("open_vetoes") or []
    if vetoes:
        out.append("   open vetoes (display): " + ", ".join(s["id"] for s in vetoes))
    for rel in row.get("recent_releases") or []:
        out.append(
            f"   released: {rel.get('session')} · at {_iso(rel.get('at'))} by {rel.get('by')}: "
            f"{str(rel.get('why') or '—')[:160]}"
        )
    return out


# @beacon[
#   id=oc-optimizer@cmd_status,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read optimizer status through Room programs, running sessions, optimizer summaries and pass declarations. Display the last done declaration, skips, unreleased running clock passes, Towers, vetoes and releases without scheduling or side files.,
# ]
def cmd_status(
    program: str | None,
    as_json: bool = False,
    show_all: bool = False,
    *,
    room: Any = None,
    store: Any = None,
    now: float | None = None,
) -> int:
    ts = _now() if now is None else float(now)
    active_store, active_room, owned = _open_store_and_room(store=store, room=room, read_only=True)
    try:
        try:
            if program:
                pid = _handle(program)
                rows = [program_status(pid, ts, room=active_room)]
            else:
                progs = open_programs(active_room, include_sealed=show_all)
                rows = [program_status(p["id"], ts, room=active_room, prog_row=p) for p in progs]
        except Exception as exc:  # noqa: BLE001 — loud failure
            if as_json:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            else:
                print(f"❌ status unreadable: {exc}")
            return 1

        if as_json:
            print(json.dumps({"at": _iso(ts), "programs": rows}, ensure_ascii=False))
            return 0
        print(f"🏎️ Wall-clock optimizer status · {_iso(ts)}")
        if not rows:
            print("   no open programs")
            return 0
        for row in rows:
            print("\n".join(render_status(row, ts)))
        return 0
    finally:
        _close_if_owned(active_store, owned)


# --------------------------------------------------------------------------------------------- once-over (job:oc-optimizer)


def once_over_brief(
    now: float,
    rows: list[dict[str, Any]],
    *,
    cleanliness: Mapping[str, Any] | None = None,
) -> str:
    """Compose the once-over brief strictly from Room open-program facts and optional 6h cleanliness rollup (zero FO-* side state)."""
    oc = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
    lines = [
        f"Wall-clock once-over · {_iso(now)}",
        f"Run every oc_* command as {oc} ‹name›; never python on a script.",
        "",
        "## Open programs (Room)",
    ]
    for row in rows:
        done = row.get("last_done") if isinstance(row.get("last_done"), Mapping) else None
        skip = row.get("last_skip") if isinstance(row.get("last_skip"), Mapping) else None
        open_clock = [s["id"] for s in row.get("open_clock_passes") or ()]
        done_desc = (
            f"last done {done.get('session') or done.get('by')} at {_iso(done.get('at'))}"
            + (f" · hot list {done['hot_list']}" if done.get("hot_list") else "")
            + (
                f" · next_at {_iso(done.get('next_at'))}"
                if done.get("next_at") is not None
                else " · next none"
            )
            if done
            else "last done none"
        )
        skip_desc = ""
        if skip and skip.get("kind") == "skip":
            until = "done" if skip.get("skip_until") is None else str(_iso(skip.get("skip_until")))
            skip_desc = f" · skip until {until}"
        open_desc = f" · open clock pass: {', '.join(open_clock)}" if open_clock else ""
        lines.append(
            f"- {row['program']} · {(_title(str(row.get('title') or '')) or '—')[:100]} · "
            f"{row.get('kind') or 'not recorded'} · {done_desc}{skip_desc}{open_desc}"
        )
    if cleanliness is not None:
        lines += _render_fleet_cleanliness(cleanliness)
    lines += [
        "",
        "## Where to look",
        f"1. Per-program declarations and open passes: `{oc} optimizer status`.",
        "2. Each program's `🏎️ Wall-clock hot list` (named beside `last done` above when recorded) and its git worktrees.",
        f"3. Cross-program traffic and overlaps: `{oc} view --running`, `{oc} search`, `{oc} peek`.",
        "",
        "## How to finish",
        "Write your findings and any rulings sent in `## Result` of this socket, then close yourself with Core's stop verb:",
        f"   {oc} card --done --covers M-‹n› --close (where M-‹n› is the newest input you handled)",
    ]
    return "\n".join(lines)


def once_over_prompt(brief: str) -> str:
    """The once-over socket prompt: agents/memory/fleet-optimizer.md doctrine, then the Room-built brief."""
    doctrine_path = (
        FLEET_DOCTRINE
        if FLEET_DOCTRINE != _DEFAULT_FLEET_DOCTRINE
        else latest_published_root(__file__) / "agents" / "memory" / f"{FLEET_KIND}.md"
    )
    return (
        "session_role: WALLCLOCK_OPTIMIZER\n\n"
        + doctrine_path.read_text(encoding="utf-8").rstrip()
        + "\n\n---\n\n"
        + brief.rstrip()
        + "\n"
    )


def _once_over_seat(
    *,
    room: Any,
    catalog: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[str], str | None]:
    from oc_seat_posture import SeatChoiceError, choose_seat as posture_choose_seat

    pre_refused = _precheck_neon_gate(room)

    try:
        choice = posture_choose_seat(
            LADDER,
            None,
            None,
            None,
            None,
            refused=pre_refused,
            room=room,
            catalog=catalog,
            prefer_quick=True,
        )
    except SeatChoiceError as exc:
        return None, _format_passed_over(exc.passed_over), f"{exc.code}: {exc}"
    passed = _format_passed_over(choice.passed_over)
    if not choice.agent:
        return None, passed, f"seat_agent_missing: choice for {LADDER} resolved no agent name"
    return (
        {
            "agent": choice.agent,
            "model": choice.model,
            "pool": choice.pool,
            "ladder": choice.ladder,
            "rung": choice.rung,
        },
        passed,
        None,
    )


def _resolve_manager_dock(room: Any) -> tuple[str | None, str | None]:
    """Socket parent for the once-over strictly from Room.seat('role:primary') -> holder's recorded `socket`."""
    seat_ans = room.seat("role:primary")
    if not isinstance(seat_ans, Mapping) or seat_ans.get("ok") is not True:
        return None, _room_error(seat_ans if isinstance(seat_ans, Mapping) else {}, "role:primary unreadable")
    seat_data = seat_ans.get("data") if isinstance(seat_ans.get("data"), Mapping) else {}
    holder = seat_data.get("holder") if seat_data.get("status") == "held" else None
    if not isinstance(holder, str) or not holder.strip():
        return None, "role:primary has no current holder"
    holder_ans = room.session(holder, live=False)
    if not isinstance(holder_ans, Mapping) or holder_ans.get("ok") is not True or not isinstance(holder_ans.get("data"), dict):
        return None, f"role:primary holder {holder} has no readable session row"
    dock = holder_ans["data"].get("socket")
    if not isinstance(dock, str) or not dock.strip():
        return (
            None,
            f"role:primary holder {holder} has no recorded socket "
            f"(declare with: oc.sh room session-meta set {holder} --socket [ap:X])",
        )
    return _handle(dock), None


def _default_send_notice(
    store: Any,
    *,
    key: str,
    body: str,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    from engine.msg.store import Mail

    row, _created = Mail(store).send(
        kind="notice",
        to="role:primary",
        key=key,
        body=body,
        attested_actor=True,
        act="notice",
        env=env,
    )
    return row


# @beacon[
#   id=oc-optimizer@cmd_once_over,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Run the optimizer's once-over owner. Running predecessor sessions below one hour hold the start; overdue predecessors use oc_seat.stop_session carrying the oc_optimizer.cmd_once_over provenance and retain optimizer-timed-out notices, including unsettled engine receipts. Otherwise retain the existing program-count, background policy, chooser and attested quick-start owners.,
# ]
def cmd_once_over(
    *,
    dry_run: bool = False,
    store: Any = None,
    room: Any = None,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
    write: Any = None,
    quick_start: Any = None,
    send_notice: Any = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
) -> int:
    """Run the once-over owner with its existing cutoff through the shared stop door and declared provenance."""
    import oc_backend
    from engine.msg.vocab import MailError
    from engine.state import StateRefused

    ts = _now() if now is None else float(now)
    active_store, active_room, owned = _open_store_and_room(store=store, room=room, read_only=dry_run)
    try:
        open_ans = active_room.running_sessions(live=False)
        if not isinstance(open_ans, Mapping) or open_ans.get("ok") is not True:
            print(f"❌ Running sessions are unreadable: {_room_error(open_ans if isinstance(open_ans, Mapping) else {}, 'running_sessions failed')}")
            return 1
        once_overs = [s for s in open_ans.get("items") or () if s.get("started_by_job") == ONCE_OVER_JOB]
        if once_overs:
            missing = [s for s in once_overs if _number(s.get("started_at")) is None]
            if missing:
                print(f"❌ started_at_not_recorded: open once-over session {missing[0]['id']} has no started_at")
                return 1
            overdue = [s for s in once_overs if (ts - float(s["started_at"])) >= ONCE_OVER_CUTOFF_S]
            if overdue:
                if dry_run:
                    for s in overdue:
                        age = ts - float(s["started_at"])
                        print(
                            f"🧪 dry run: would close overdue once-over {s['id']} (age {_span(age)} >= 1h) and "
                            f"send notice optimizer-timed-out:{s['id']} to role:primary"
                        )
                    return 0
                for s in overdue:
                    sid = s["id"]
                    engine = str(s.get("engine") or "")
                    age = ts - float(s["started_at"])
                    try:
                        import oc_seat

                        stopped = oc_seat.stop_session(
                            sid, store=active_store, room=active_room, host=host,
                            env=env, attested_actor=True,
                            entry_point="oc_optimizer.cmd_once_over",
                        )
                    except (StateRefused, oc_backend.SeatError) as exc:
                        print(f"❌ The optimizer stop was refused for {sid}: {exc}")
                        return 2
                    notice_key = f"optimizer-timed-out:{sid}"
                    notice_body = (
                        f"Wall-clock once-over session {sid} ({engine}) ran past Dan's 1-hour cutoff ([ap:MGS0KW]; "
                        f"started {_iso(float(s['started_at']))}, age {_span(age)}). "
                        f"Door answer: {stopped['status']}. Engine receipt: {json.dumps(stopped['stop_result'], default=str)}."
                    )
                    try:
                        (send_notice or _default_send_notice)(
                            active_store,
                            key=notice_key,
                            body=notice_body,
                            env=env,
                        )
                    except (StateRefused, MailError) as exc:
                        code = getattr(exc, "code", type(exc).__name__)
                        msg = getattr(exc, "message", str(exc))
                        print(f"❌ {code}: {msg}")
                        return 2
                    print(f"🛑 once-over timed out and closed: {sid} (age {_span(age)}) · notice {notice_key} sent to role:primary")
                return 0
            s = once_overs[0]
            age = ts - float(s["started_at"])
            print(f"⏳ once-over already running: {s['id']} (started {_iso(float(s['started_at']))}, age {_span(age)} < 1h)")
            return 0

        try:
            open_progs = open_programs(active_room, include_sealed=False)
        except Exception as exc:  # noqa: BLE001 — loud failure
            print(f"❌ open programs unreadable: {exc}")
            return 1
        if len(open_progs) < ONCE_OVER_MIN_PROGRAMS:
            print(
                f"⏭️ once-over skipped: {len(open_progs)} open program(s) "
                f"(requires at least {ONCE_OVER_MIN_PROGRAMS})."
            )
            return 0

        manager_dock, dock_err = _resolve_manager_dock(active_room)
        if not manager_dock:
            print(f"❌ primary_socket_not_recorded: {dock_err}; nothing started.")
            return 1

        seat, passed, seat_err = _once_over_seat(room=active_room, catalog=catalog)
        if not seat:
            detail = seat_err or "; ".join(passed) or "ladder empty"
            print(f"⏳ once-over waiting: no rung of {LADDER} is open ({detail}). Nothing started.")
            return 0

        try:
            rows = [program_status(p["id"], ts, room=active_room, prog_row=p) for p in open_progs]
        except Exception as exc:  # noqa: BLE001 — loud failure
            print(f"❌ program status unreadable for once-over: {exc}")
            return 1

        fleet_clean = _build_fleet_cleanliness(active_room, open_progs, now=ts)
        brief = once_over_brief(ts, rows, cleanliness=fleet_clean)
        prompt = once_over_prompt(brief)
        title = f"🌐 WALL-CLOCK ONCE-OVER · {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(ts))} · {seat['agent']}"
        if dry_run:
            print(
                f"🧪 dry run: would start once-over {seat['agent']} ({seat.get('rung') or seat.get('ladder') or LADDER}"
                + (f", pool {seat['pool']}" if seat.get("pool") else "")
                + f") beneath {manager_dock} · {len(open_progs)} open programs"
            )
            print(f"   socket (not written): {title}")
            print("   brief:\n" + "\n".join("     │ " + line for line in brief.splitlines()))
            return 0

        try:
            socket_ap = (write or write_socket)(manager_dock, title, prompt, ())
        except Exception as exc:  # noqa: BLE001 — loud failure
            print(f"❌ once-over socket capture failed beneath {manager_dock} ({' '.join(str(exc).split())[:200]}); nothing started")
            return 1

        ns = argparse.Namespace(
            agent=None,
            socket=socket_ap,
            program=None,
            parent_seat=None,
            helper=False,
            standing_role=None,
            model=None,
            variant=None,
            ladder=seat.get("ladder") or LADDER,
            title=title,
            row=ROW,
            target=None,
            map=None,
            no_map=True,
            key=f"once-over:{socket_ap}",
            queue=False,
            no_wait=True,
            no_auto_resume=False,
            no_chinese=False,
            allow_gpt62=False,
            fork_self=False,
            fork_from=None,
            before=None,
        )
        if quick_start is not None:
            rc = quick_start(ns, store=active_store, room=active_room, env=env, attested_job_start=True)
        else:
            import oc_seat

            try:
                rc = oc_seat.cmd_quick(
                    ns,
                    store=active_store,
                    room=active_room,
                    host=host,
                    catalog=catalog,
                    env=env,
                    attested_job_start=True,
                )
            except Exception as exc:  # noqa: BLE001 — SeatError or host failure surfaced loudly
                print(f"❌ once-over launch failed ({exc}); socket {socket_ap} is written")
                return int(getattr(exc, "exit_code", 1) or 1)
        if rc != 0:
            print(f"❌ once-over launch exited {rc}; socket {socket_ap} is written")
            return int(rc)
        print(f"🚀 once-over started: {seat['agent']} · socket {socket_ap} beneath {manager_dock} · {len(open_progs)} open programs")
        return 0
    finally:
        _close_if_owned(active_store, owned)


# --------------------------------------------------------------------------------------------- install


UNITS = ("oc-optimizer.service", "oc-optimizer.timer")
UNIT_DIR = Path("/etc/systemd/system")


def _resolve_optimizer_manager(*, registry_path: Path | None = None) -> str:
    row = oc_tripwire.check_timer_registry_for_enable(
        "oc-optimizer.timer",
        timer_path=HERE / "systemd" / "oc-optimizer.timer",
        registry_path=registry_path,
    )
    return row["manager"]


def _optimizer_unit_dir(manager: str, *, unit_dir: Path | None = None) -> Path:
    if unit_dir is not None:
        return Path(unit_dir)
    if manager == "system":
        return UNIT_DIR
    if manager == "user":
        return Path.home() / ".config" / "systemd" / "user"
    raise ValueError(f"unsupported systemd manager {manager!r}")


def unit_text(name: str, *, user: str | None = None, home: str | None = None) -> str:
    """Render one optimizer systemd unit template with canonical stable paths."""
    import pwd

    entry = pwd.getpwuid(os.getuid())
    user, home = user or entry.pw_name, home or entry.pw_dir
    return (
        (HERE / "systemd" / name)
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", str(stable_entry("scripts/oc.sh", origin=__file__)))
        .replace("@USER@", user)
        .replace("@HOME@", home)
        .replace("@REPO@", str(stable_entry("", origin=__file__)))
    )


def install_commands(unit_dir: Path | None = None, *, registry_path: Path | None = None) -> list[list[str]]:
    """Commands `install` runs for the registry-declared manager: write units, chmod 0644, daemon-reload, enable --now."""
    manager = _resolve_optimizer_manager(registry_path=registry_path)
    target_dir = _optimizer_unit_dir(manager, unit_dir=unit_dir)
    commands: list[list[str]] = []
    if manager == "system":
        for name in UNITS:
            target = target_dir / name
            commands += [["sudo", "-n", "tee", str(target)], ["sudo", "-n", "chmod", "0644", str(target)]]
        return commands + [
            ["sudo", "-n", "systemctl", "daemon-reload"],
            ["sudo", "-n", "systemctl", "enable", "--now", "oc-optimizer.timer"],
        ]
    for name in UNITS:
        target = target_dir / name
        commands += [["tee", str(target)], ["chmod", "0644", str(target)]]
    return commands + [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "oc-optimizer.timer"],
    ]


# @beacon[
#   id=oc-optimizer@install,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=X-12 oc.sh optimizer install [--dry-run]: validates oc-optimizer.timer via oc_tripwire.check_timer_registry_for_enable before writing, reloading, or enabling, derives system/user manager and default unit dir solely from its registry row (sudo -n for system, user commands + --user for user, no per-call deadline), reloads systemd, and enables --now the timer.,
# ]
def install(
    *,
    dry_run: bool = False,
    run: Any = None,
    unit_dir: Path | None = None,
    registry_path: Path | None = None,
) -> int:
    manager = _resolve_optimizer_manager(registry_path=registry_path)
    target_dir = _optimizer_unit_dir(manager, unit_dir=unit_dir)
    texts = {name: unit_text(name) for name in UNITS}
    commands = install_commands(target_dir, registry_path=registry_path)
    if dry_run:
        for name, text in texts.items():
            print(f"# {target_dir / name}\n{text}")
        print("would run:\n" + "\n".join("  " + " ".join(c) for c in commands))
        return 0
    if manager == "user" and run is None:
        target_dir.mkdir(parents=True, exist_ok=True)
    runner = run or subprocess.run
    verified_target = False
    for command in commands:
        is_tee = command[0] == "tee" or (len(command) > 2 and command[2] == "tee")
        is_systemctl = command[0] == "systemctl" or (len(command) > 2 and command[2] == "systemctl")
        if is_systemctl and not verified_target:
            timer_target = target_dir / "oc-optimizer.timer"
            if timer_target.exists():
                oc_tripwire.check_timer_registry_for_enable(
                    "oc-optimizer.timer",
                    manager=manager,
                    timer_path=timer_target,
                    registry_path=registry_path,
                )
            verified_target = True
        name = Path(command[-1]).name if is_tee else None
        done = runner(command, input=texts[name] if name else None, capture_output=True, text=True)
        if done.returncode != 0:
            print(
                f"❌ {' '.join(command)} failed (exit {done.returncode}): "
                f"{' '.join((done.stderr or done.stdout or '').split())[:300]}"
            )
            return 1
    list_hint = "systemctl list-timers" if manager == "system" else "systemctl --user list-timers"
    print(f"✅ oc-optimizer.timer installed and started ({list_hint} oc-optimizer.timer)")
    return 0


# --------------------------------------------------------------------------------------------- CLI entrypoint


def main(argv: list[str] | None = None) -> int:
    """Parse optimizer commands with explicit conditional capture-parent and veto-note help."""
    ap = argparse.ArgumentParser(prog="oc.sh optimizer", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="verb", required=True)

    s = sub.add_parser("start", help="start a clock pass, Tower clearance seat, or side-channel veto seat")
    s.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    s.add_argument("--mode", choices=MODES, default="clock", help="clock (default), tower, or veto")
    s.add_argument("--socket", dest="socket_parent", help='parent handle "[ap:PARENT]" (required when Room.program notes_ap is not recorded; otherwise uses that pointer)')
    s.add_argument("--hot-list", dest="hot_list", help='explicit hot-list handle "[ap:H]" for clock mode')
    s.add_argument("--note-file", help="note text file (required for veto); passed into the prompt; - reads stdin")
    s.add_argument("--author-session", dest="author_session", help="draft author session id (veto mode only; excludes the author's maker family)")
    s.add_argument("--agent", help="explicit frontier seat (a quick-* agent)")
    s.add_argument("--dry-run", action="store_true", help="read and choose only: print the seat, socket and prompt")

    rs = sub.add_parser("resume", help="resume an open Tower or side-channel veto seat on a new socket")
    rs.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    rs.add_argument("--session", required=True, help="the Tower's or veto seat's session id (ses_…, cc-… or agy-…)")
    rs.add_argument("--mode", choices=("tower", "veto"), required=True, help="tower or veto")
    rs.add_argument("--socket", dest="socket_parent", help='parent handle "[ap:PARENT]" (required when Room.program notes_ap is not recorded; otherwise uses that pointer)')
    rs.add_argument("--note-file", help="note text file (required for veto); - reads stdin")
    rs.add_argument("--dry-run", action="store_true", help="print the socket and prompt; write and send nothing")

    dn = sub.add_parser("done", help="record a clock-pass done declaration in optimizer_passes")
    dn.add_argument("program")
    dn.add_argument("--hot-list", required=True, help='the program\'s hot list, "[ap:H]"')
    dn.add_argument("--next", required=True, help="1h-12h (e.g. 3h, 2h30m), or none")
    dn.add_argument("--why-file", help="reason (required with --next none); - reads stdin")

    sk = sub.add_parser("skip", help="record a skip or skip_clear declaration in optimizer_passes")
    sk.add_argument("program")
    sk.add_argument("--until", help="a UTC time (2026-12-05T03:00Z), a duration (4h), or done")
    sk.add_argument("--why-file", help="reason (required with --until); - reads stdin")
    sk.add_argument("--clear", action="store_true", help="record skip_clear")

    rl = sub.add_parser("release", help="record a release declaration freeing a clock-pass slot")
    rl.add_argument("program")
    rl.add_argument("--session", required=True, help="the clock pass's session id")
    rl.add_argument("--why-file", help="reason (required); - reads stdin")

    st = sub.add_parser("status", help="read declarations and open optimizer sessions strictly from Room")
    st.add_argument("program", nargs="?")
    st.add_argument("--all", action="store_true", help="include sealed programs")
    st.add_argument("--json", action="store_true")

    oo = sub.add_parser("once-over", help="scheduled once-over tick (job:oc-optimizer): cutoff close or start")
    oo.add_argument("--dry-run", action="store_true", help="inspect and report only; close, write, and start nothing")

    ins = sub.add_parser("install", help="write and enable oc-optimizer.service and .timer (sudo -n)")
    ins.add_argument("--dry-run", action="store_true", help="print the units and the commands; run nothing")

    d = sub.add_parser("digest", help="build the one-file digest a wall-clock optimizer pass reads first")
    d.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    d.add_argument("--since", help="ISO timestamp: steps whose request started at or after it")
    d.add_argument("--until", help="ISO timestamp: steps whose request started before it")
    d.add_argument("--out", help="write digest.md/digest.json into this folder instead of the default folder")
    d.add_argument("--json", action="store_true", help="print the digest's JSON instead of its path")
    d.add_argument("--no-cache", action="store_true", help="read every message again (telemetry's cache untouched)")

    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if args.verb == "start":
        return cmd_start(
            _handle(args.program),
            agent=args.agent,
            note=_read_text(args.note_file),
            socket_parent=args.socket_parent,
            hot_list=args.hot_list,
            author_session=args.author_session,
            dry_run=args.dry_run,
            mode=args.mode,
        )
    if args.verb == "resume":
        return cmd_resume(
            _handle(args.program),
            args.session,
            mode=args.mode,
            note=_read_text(args.note_file),
            socket_parent=args.socket_parent,
            dry_run=args.dry_run,
        )
    if args.verb == "done":
        return cmd_done(_handle(args.program), args.hot_list, args.next, _read_text(args.why_file))
    if args.verb == "skip":
        return cmd_skip(_handle(args.program), args.until, _read_text(args.why_file), args.clear)
    if args.verb == "release":
        return cmd_release(_handle(args.program), args.session, _read_text(args.why_file))
    if args.verb == "status":
        return cmd_status(_handle(args.program) if args.program else None, args.json, show_all=args.all)
    if args.verb == "once-over":
        return cmd_once_over(dry_run=args.dry_run)
    if args.verb == "install":
        return install(dry_run=args.dry_run)

    try:
        since = _iso_to_ms(args.since) if args.since else _since_default(_handle(args.program))
        until = _iso_to_ms(args.until) if args.until else None
    except (ValueError, OverflowError):
        ap.error("--since/--until must be ISO timestamps (e.g. 2026-12-03T16:45:00Z)")
    if since is not None and until is not None and until <= since:
        ap.error("--until must be after --since")
    path, data = digest(
        _handle(args.program),
        since,
        until,
        Path(args.out) if args.out else None,
        not args.no_cache,
    )
    print(json.dumps(data, ensure_ascii=False) if args.json else path)
    return 0 if data["sessions"] else 1


if __name__ == "__main__":
    sys.exit(main())
