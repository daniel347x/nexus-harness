#!/usr/bin/env python3
"""oc_optimizer.py — the wall-clock optimizer on first-class engine facts (F4 §3.14.5).

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh optimizer start "[ap:ROOT]" [--mode clock|tower|veto] [--socket "[ap:PARENT]"] [--hot-list "[ap:H]"] [--note-file F] [--agent A] [--dry-run]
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
`session`, `open_sessions`, `optimizer_passes`, `optimizer_program_summary`, `seat`,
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
    "Primary/support split reads only recorded facts (parent seat, typed assignment_purpose, "
    "recorded row, recorded role); sessions with no recorded classification fact are counted `not known`. "
    "No socket title or Workflowy cache is consulted."
)
WF_READ_VERBS = {
    "read", "scry", "search", "point.read", "dock.peek", "dock.render", "dock.get_description",
    "estate", "run", "render", "sift", "render_tags", "render_search", "render_symbols", "render_nodes",
    "snippet", "ancestors",
}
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
SUPPORT_ROW_PREFIXES = (
    "ANALYST.", "SPEC_AUTHOR.", "AUDIT.", "ORCH.", "SUPPORT.", "HELPER.", "RESEARCH.", "PROSE.",
)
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


def classify_session(session: Mapping[str, Any], parent: str | None) -> tuple[str, str]:
    """Classify a digest session strictly from recorded facts -> ('primary'|'support'|'not known', why)."""
    if parent:
        return "support", "helper (has a parent seat)"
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
        if r.startswith(SUPPORT_ROW_PREFIXES):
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
        open_ans = active_room.open_sessions(program=program, live=False)
        open_items = open_ans.get("items") if isinstance(open_ans, Mapping) and open_ans.get("ok") else []
        lines = [
            f"{p.get('id')} · {p.get('kind') or 'not recorded'} · lifecycle={p.get('lifecycle') or 'not recorded'} · "
            f"lead={p.get('lead') or 'none'} · title={_title(p.get('title') or '') or '—'}",
            f"open_sessions: {len(open_items)}",
        ]
        for s in open_items[:40]:
            lines.append(
                f"  - {s['id']} · role={s.get('role') or 'not known'} · row={s.get('row') or 'none'} · "
                f"engine={s.get('engine') or '?'}"
            )
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001 — display-only section names the read failure plainly
        return f"(unreadable: {type(exc).__name__}: {exc})"
    finally:
        _close_if_owned(store, owned)


# @beacon[
#   id=oc-optimizer@build_digest,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Builds the wall-clock digest purely from telemetry and recorded session facts (parent, assignment_purpose, row, role; sessions with none count as not known; zero socket-title or Workflowy cache reads), with Room's program summary passed in.,
# ]
def build_digest(
    res: dict[str, Any],
    program: str,
    since: int | None,
    until: int | None,
    parents: Mapping[str, str | None],
    meta_text: str = "",
) -> dict[str, Any]:
    sessions_list = res.get("sessions") or []
    path = critical_path(sessions_list, parents, since, until)
    primary = [s for s in sessions_list if is_primary(s, parents.get(s["sid"]))]
    side: dict[str, int] = defaultdict(int)
    for s in primary:
        for k, v in (s.get("test_side") or {}).items():
            side[k] += v
    total = res.get("total") or {}
    return {
        "schema": "wallclock-digest/1",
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
) -> tuple[dict[str, str | None], dict[str, Any]]:
    import oc_telemetry as T

    inv = T.Inventory()
    targets = T.phase_program_targets(inv, program)
    parents = {t["sid"]: t.get("parent") for t in targets}
    res = T.phase_run(inv, targets, use_cache, since, until, calls=True)
    by_sid = {t["sid"]: t for t in targets}
    for s in res.get("sessions") or []:
        if s.get("role") in (None, "UNKNOWN") and is_pass_session(s, by_sid.get(s["sid"])):
            s["role"] = "WALL-CLOCK OPTIMIZER"
    return parents, res


# @beacon[
#   id=oc-optimizer@digest,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer digest "[ap:ROOT]" [--since/--until ISO] [--out DIR] [--json]: runs oc_telemetry over the program's sessions, classifies primary/support/not-known strictly from recorded facts (Room role/parent/row and telemetry typed fields, zero Workflowy cache or launch-stamp reads), includes Room's live program summary, and writes digest.md + digest.json.,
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
    parents, res = _telemetry_phase_run(program, since, until, use_cache)
    meta_text = _meta_now(program) if room is None else _meta_now(program, room=room)
    d = build_digest(res, program, since, until, parents, meta_text)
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
#   comment=Composes clock-mode, Tower-mode, or side-channel veto prompts strictly from Room facts and explicit flags; clock mode ends with `oc.sh optimizer done` followed by Core I-7 `oc.sh card --done --covers M-‹n› --close` (CQ-1/CQ-2 [ap:VT71R3]); Tower and veto prompts carry the SkyView line plus the three permanent architecture rules in priority order (edge-case restraint, no feature cuts, no side channels) and never call `optimizer done`.,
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
    """Compose the socket prompt for clock, Tower, or side-channel veto mode."""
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
                "Your one job is to rule `pass` or `fail` on the draft named below under Dan's three permanent "
                "architecture rules, in priority order: "
                "(1) Overriding everything — do not fail a draft or demand top-heavy over-design for unnecessary, "
                "irrelevant edge cases Dan would not care about (never happened in the records, tiny, or only he could "
                "cause by hand) simply to take \"never removing a feature\" literally; the simple behavior stands with "
                "at most one line under Tolerated (Dan: \"Veto the vetoes. If they're addressing unnecessary, irrelevant "
                "edge cases that I don't care a whit about, just say no.\"). "
                "(2) Second — do not remove features for the sake of a clean architecture or of avoiding side channels: "
                "a draft that cuts a feature instead of supporting it on first-class facts fails like a side channel, "
                "and a side channel kept to save a feature fails too. "
                "(3) Third — no side channels: one domain model, one writer and one read API — fail any side channel, "
                "inferred or guessed state, or brittle, made-up algorithm that does not use the ground truth at the core "
                "of the data model. "
                "Never rule on correctness or fit. You edit nothing but this socket."
            ),
            "",
            f"Program: {program} · {kind_word} · {title}",
            f"SkyView: {skyview_line}",
            f"From the Conductor: {note_text}",
            "",
            f"Run every oc_* command as bash {oc_path} ‹name›.",
            "End with `pass` or `fail` in `## Result` of this socket; each `fail` names the mechanism and where it "
            "sits, the feature it touches, and the first-class route that keeps it or `no clean fit`, nothing else.",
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
                "irrelevant edge cases that I don't care a whit about, just say no.\"; manual §6). "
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
            "(`oc.sh steer --manager --asks --file F`; encouraged, never required; best effort). "
            "Substantive product and safety words stay protected."
        ),
        "",
        f"Program: {program} · {kind_word} · {title}",
        f"Window: since {_iso(since) or 'the first worker'} until {_iso(until)}",
        f"Digest: {digest_path} (JSON beside it). Read it first.",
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


def _precheck_neon_policy(
    active_room: Any,
    *,
    row: str,
    launcher: str,
) -> tuple[bool, list[dict[str, str]]]:
    """Read sole background_seat_policy.neon_allowed and conditionally check sole engine.neon_gate.require_open."""
    import background_seat_policy
    from engine import neon_gate as engine_neon_gate
    from engine.state import StateRefused

    allowed = background_seat_policy.neon_allowed(
        own=background_seat_policy.Classification(row=row, launcher=launcher),
    )
    if not allowed:
        return False, []
    try:
        engine_neon_gate.require_open(active_room)
    except StateRefused as exc:
        return True, [{"pool": "neon", "reason": exc.code, "detail": exc.message}]
    return True, []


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
                body=f"session {session} finished M-{mid}",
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
    """Format exact armed completion-ring output or runnable oc.sh ring --on command from typed receipt/tx facts."""
    if message_id is not None and ring_id is not None and ring_to:
        return (
            f"🛎️ Completion wake armed for {sid}: ring M-{ring_id} -> {ring_to} "
            f"(covers M-{message_id}; idempotent: oc.sh ring --on M-{message_id})"
        )
    if message_id is not None:
        return f"🛎️ Completion wake for {sid}: oc.sh ring --on M-{message_id}"
    return (
        f"🛎️ Completion wake for {sid}: first-input message_id unavailable in receipt; "
        f"inspect oc.sh room mail --to {sid} --newest before arming oc.sh ring --on M-<id>."
    )


# --------------------------------------------------------------------------------------------- CLI verbs


# @beacon[
#   id=oc-optimizer@cmd_start,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Start a clock pass, Tower or veto seat after snapshot authority, declared Neon policy and clock-slot checks; choose through choose_seat with quick preference and qualified ladder forwarding, resolve the explicit or recorded capture parent, and launch through typed start_seat receipts without stdout scraping. A blocking clock notice includes the required release reason file; it releases nothing. Tower/veto keep open, clock does not; existing skip_clear and completion-wake acts remain distinct.,
# ]
def cmd_start(
    program: str,
    *,
    agent: str | None = None,
    note: str | None = None,
    socket_parent: str | None = None,
    hot_list: str | None = None,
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

    active_store, active_room, owned = _open_store_and_room(store=store, room=room)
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
            open_ans = active_room.open_sessions(program=program, live=False)
            if not isinstance(open_ans, Mapping) or open_ans.get("ok") is not True:
                print(f"❌ open sessions unreadable for {program} ({_room_error(open_ans, 'open_sessions failed')}); nothing started")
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

        from background_seat_policy import BackgroundSeatError
        from oc_seat_posture import SeatChoiceError, choose_seat as posture_choose_seat

        try:
            neon_allowed, pre_refused = _precheck_neon_policy(
                active_room,
                row=row_name,
                launcher="oc_optimizer",
            )
        except BackgroundSeatError as exc:
            print(f"❌ {exc.code}: {exc}")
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
                neon_allowed,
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
                path, d = digest(program, int(since * 1000) if since else None, room=active_room)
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
#   comment=Resume an open Tower or side-channel veto seat on a newly captured socket: preflights via core sessions.check_program_authority_snapshot(allow_desk_run=True, allow_role_desk=False), verifies Room.session(S) matches program and mode row (ANALYST.tower or ANALYST.veto; historical pre-fix NULL rows stay honestly refused) and is unclosed (clock passes refused), resolves socket parent from --socket or Room.program(P).notes_ap, and calls resume_seat which enforces current core sessions.holds_program_authority inside ONE Store.write('state') tx before committing steer + completion ring via sessions.waiter_address_for and printing exact armed wake output.,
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

    active_store, active_room, owned = _open_store_and_room(store=store, room=room)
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
        from engine.room import Room

        if Room.session_is_closed(sess):
            # An everyday park is a close like the flag; an idle park is not closed and stays warm-resumable.
            print(f"❌ close_requested: session {session} is closed (close requested or everyday-parked); start a fresh seat")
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
#   comment=Read one program's optimizer declarations and open clock/Tower/veto seats strictly via Room.open_sessions filtered by sessions.row == ANALYST.{wallclock,tower,veto} (historical pre-fix NULL rows stay honestly excluded).,
# ]
def program_status(
    program: str,
    now: float,
    *,
    room: Any,
    prog_row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read one program's optimizer declarations and open sessions strictly through Room."""
    prog = dict(prog_row) if prog_row is not None else _read_program(room, program)
    open_ans = room.open_sessions(program=program, live=False)
    if not isinstance(open_ans, Mapping) or open_ans.get("ok") is not True:
        raise RuntimeError(_room_error(open_ans if isinstance(open_ans, Mapping) else {}, f"open_sessions unreadable for {program}"))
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
#   comment=oc.sh optimizer status ["[ap:ROOT]"] [--all] [--json]: reads strictly Room.programs (open programs by default), Room.open_sessions(program=P), Room.optimizer_program_summary, and Room.optimizer_passes; displays declarations (last done, skip/skip_clear, open unreleased clock passes, open Towers/vetoes, recent releases) without scheduling or side files.,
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


def once_over_brief(now: float, rows: list[dict[str, Any]]) -> str:
    """Compose the once-over brief strictly from Room open-program facts (zero FO-* folder or side state)."""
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
    from background_seat_policy import BackgroundSeatError
    from oc_seat_posture import SeatChoiceError, choose_seat as posture_choose_seat

    try:
        neon_allowed, pre_refused = _precheck_neon_policy(
            room,
            row=ROW,
            launcher="oc_optimizer.fleet",
        )
    except BackgroundSeatError as exc:
        return None, [], f"{exc.code}: {exc}"

    try:
        choice = posture_choose_seat(
            LADDER,
            None,
            None,
            None,
            None,
            neon_allowed,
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


def _stop_closed_session(
    store: Any,
    session_id: str,
    engine: str,
    *,
    generation: int | None = None,
    host: Any = None,
) -> None:
    """Core I-8 close engine step after sessions.request_close (matching oc_seat.cmd_close)."""
    from engine.state import sessions as state_sessions

    state_sessions.wait_for_no_passing(store, session=session_id)
    if engine == "opencode":
        import oc_client

        oc_client.oc_interrupt(session_id)
    elif engine == "claude":
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError(f"generation_not_recorded: close_session for {session_id!r} requires exact generation")
        import oc_backend

        conn = host if host is not None else oc_backend.connect(require_seats=False, wait=True)
        conn.call("close_session", session_id=session_id, generation=generation)
    elif engine == "antigravity":
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError(f"generation_not_recorded: antigravity close for {session_id!r} requires exact generation")
        import oc_backend

        conn = host if host is not None else oc_backend.connect(require_seats=False, wait=True)
        conn.call("antigravity", operation="close", session_id=session_id, generation=generation)
    else:
        raise ValueError(f"unsupported_engine: cannot close session {session_id!r} with engine {engine!r}")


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
#   comment=oc.sh optimizer once-over [--dry-run] (ExecStart of oc-optimizer.service, attested job:oc-optimizer): reads Room.active_sessions() for started_by_job=='job:oc-optimizer' — exits 0 if active < 1h; if >= 1h (Dan [ap:MGS0KW]), executes listed-job sessions.request_close(..., attested_actor=True) inside active_store.write(close_write_modules()), reads exact closed generation from Room.session(sid, tx=tx, live=False) inside that transaction, stops the engine via oc_interrupt / close_session / antigravity(operation='close') with that generation, and sends one act-2 Mail.send notice keyed optimizer-timed-out:<sid> to role:primary; else requires >= 2 open Room.programs(), resolves role:primary's recorded socket, reads Neon background admission solely through background_seat_policy.neon_allowed, conditionally checks engine.neon_gate.require_open before capture, chooses seat through oc_seat_posture.choose_seat(..., prefer_quick=True), and launches in-process via attested oc_seat.cmd_quick with agent=None and ladder=seat.get('ladder') or LADDER (exact resolved qualified SeatChoice.ladder).,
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
    close_engine: Any = None,
    send_notice: Any = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
) -> int:
    """Run the once-over pass, using Room.active_sessions for the existing job and its one-hour cutoff."""
    from engine.msg.vocab import MailError
    from engine.state import StateRefused, close_write_modules, sessions as state_sessions

    ts = _now() if now is None else float(now)
    active_store, active_room, owned = _open_store_and_room(store=store, room=room)
    try:
        # The one-hour cutoff counts active rows (slot holders); parked rows hold no process (spec [ap:8A9S5O] rev 14).
        open_ans = active_room.active_sessions(live=False)
        if not isinstance(open_ans, Mapping) or open_ans.get("ok") is not True:
            print(f"❌ active_sessions unreadable: {_room_error(open_ans if isinstance(open_ans, Mapping) else {}, 'active_sessions failed')}")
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
                        with active_store.write(close_write_modules()) as tx:
                            state_sessions.request_close(tx, session=sid, attested_actor=True, env=env, now=ts)
                            closed_ans = active_room.session(sid, tx=tx, live=False)
                    except StateRefused as exc:
                        print(f"❌ {exc.code}: {exc.message}")
                        return 2
                    if (
                        not isinstance(closed_ans, Mapping)
                        or closed_ans.get("ok") is not True
                        or not isinstance(closed_ans.get("data"), Mapping)
                    ):
                        err = closed_ans.get("error") if isinstance(closed_ans, Mapping) else {}
                        code = (err or {}).get("code") or "no_session_row"
                        msg = (err or {}).get("message") or f"session {sid!r} has no row after request_close"
                        print(f"❌ {code}: {msg}")
                        return 1
                    generation = closed_ans["data"].get("generation")
                    if engine in ("claude", "antigravity") and (not isinstance(generation, int) or isinstance(generation, bool)):
                        print(f"❌ generation_not_recorded: closed session {sid!r} ({engine}) has no integer generation")
                        return 1
                    try:
                        if close_engine is not None:
                            close_engine(active_store, sid, engine, generation=generation)
                        else:
                            _stop_closed_session(active_store, sid, engine, generation=generation, host=host)
                    except Exception as exc:  # noqa: BLE001 — close_requested_at is durable; surface stop error loudly
                        print(f"❌ close engine step failed for {sid} ({type(exc).__name__}: {exc})")
                        return 1
                    notice_key = f"optimizer-timed-out:{sid}"
                    notice_body = (
                        f"Wall-clock once-over session {sid} ({engine}) ran past Dan's 1-hour cutoff ([ap:MGS0KW]; "
                        f"started {_iso(float(s['started_at']))}, age {_span(age)}) and was closed by {ONCE_OVER_JOB}."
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

        brief = once_over_brief(ts, rows)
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
