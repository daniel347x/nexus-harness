"""Deterministic session line labelling strictly from Room's declared program, role, and program_kind.

Reads zero title heuristics, zero legacy metadata stores, and zero runtime schema probes.
Absent Room facts read 'not recorded'.
"""
from __future__ import annotations

from collections import defaultdict
import time
from typing import Any

from usage_db_store import totals_source

LINES_VERSION = "l2"
WHOLE = "*"
NOT_RECORDED = "not recorded"
COLUMNS = (
    "session_id",
    "program_root",
    "line",
    "line_basis",
    "serves",
    "kind",
    "kind_basis",
    "component",
    "component_basis",
    "rules",
    "leg_number",
)
ONE_LINE_KINDS = frozenset({"quick", "job", "manager", "session", "lane"})


def _room_program_kind(room: Any, program_root: str) -> str:
    if room is None or not hasattr(room, "program_kind"):
        return NOT_RECORDED
    resp = room.program_kind(program_root)
    if not isinstance(resp, dict):
        raise RuntimeError(f"Room.program_kind({program_root}): unexpected reply {resp!r}")
    if resp.get("ok"):
        data = resp.get("data") or {}
        kind = data.get("kind") if isinstance(data, dict) else None
        return str(kind) if isinstance(kind, str) and kind.strip() else NOT_RECORDED
    err = resp.get("error") or {}
    if isinstance(err, dict) and err.get("code") in ("no_program", "not_recorded", "not_found", "unknown_coverage"):
        return NOT_RECORDED
    if isinstance(err, dict):
        raise RuntimeError(f"Room.program_kind({program_root}): {err.get('code')}: {err.get('message')}")
    raise RuntimeError(f"Room.program_kind({program_root}): {err or resp}")


def _program_kind_map(program_roots: set[str], room: Any) -> dict[str, str]:
    kinds: dict[str, str] = {}
    for pid in sorted(program_roots):
        if pid.startswith("[ap:"):
            kinds[pid] = _room_program_kind(room, pid)
        else:
            prefix, sep, _rest = pid.partition(":")
            kinds[pid] = prefix if sep and prefix in ONE_LINE_KINDS else NOT_RECORDED
    return kinds


def _is_helper(row: dict[str, Any]) -> bool:
    role = (row.get("seat_role") or row.get("role") or "").strip().lower()
    return role == "helper"


# @beacon[
#   id=usage-db-lines@label,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Pure v7 line labeller strictly from declared Room program, role, and program_kind (reading 'not recorded' when absent; zero title parsing or legacy metadata stores).,
# ]
def label(sessions: list[dict[str, Any]], *, program_kinds: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Compute session_lines rows strictly from declared program_root, role/seat_role, parent_session, and program_kind."""
    rows = {r["id"]: dict(r) for r in sessions}
    kinds_map = dict(program_kinds or {})

    def parent_of(r: dict[str, Any]) -> dict[str, Any] | None:
        if not _is_helper(r):
            return None
        p = rows.get(r.get("parent_session"))
        return p if p is not None and p.get("program_root") == r.get("program_root") else None

    out: dict[str, dict[str, Any]] = {}
    for sid, r in rows.items():
        raw_role = (r.get("seat_role") or r.get("role") or "").strip()
        if raw_role and raw_role != NOT_RECORDED:
            kind, kind_basis = raw_role, "room:role"
        else:
            kind, kind_basis = NOT_RECORDED, NOT_RECORDED
        out[sid] = {
            "session_id": sid,
            "program_root": r.get("program_root"),
            "line": None,
            "line_basis": None,
            "serves": None,
            "kind": kind,
            "kind_basis": kind_basis,
            "component": None,
            "component_basis": None,
            "rules": LINES_VERSION,
            "leg_number": None,
        }

    def resolve_line(r: dict[str, Any], seen: tuple[str, ...] = ()) -> str | None:
        got = out[r["id"]]
        if got["line_basis"] is not None:
            return got["line"]
        program = r.get("program_root")
        if not program:
            got["line"] = None
            got["line_basis"] = "no program"
            return None
        pkind = r.get("program_kind") or kinds_map.get(program) or NOT_RECORDED
        if pkind in ONE_LINE_KINDS:
            got["line"] = program
            got["line_basis"] = f"room:program_kind={pkind}"
            return got["line"]
        role = (r.get("seat_role") or r.get("role") or "").strip().lower()
        if role == "conductor":
            got["line"] = WHOLE
            got["line_basis"] = "room:conductor"
            return got["line"]
        p = parent_of(r)
        if p is not None and r["id"] not in seen and len(seen) <= 8:
            parent_line = resolve_line(p, seen + (r["id"],))
            got["line"] = parent_line
            got["line_basis"] = "room:parent" if parent_line is not None else NOT_RECORDED
            return got["line"]
        got["line"] = None
        got["line_basis"] = NOT_RECORDED
        return None

    for r in rows.values():
        resolve_line(r)

    return [{k: out[sid].get(k) for k in COLUMNS} for sid in sorted(out)]


SESSIONS_SQL = """
    SELECT id, program_root, seat_role, parent_session
    FROM sessions
    ORDER BY id
"""


# @beacon[
#   id=usage-db-lines@label_lines,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Relabels every session into v7 session_lines strictly from Room's declared program, role, and Room.program_kind (never title heuristics, Meta index, or runtime schema probes).,
# ]
def label_lines(db, *, room=None, dry_run: bool = False) -> dict[str, Any]:
    """Label every session from Room's declared fields and store changed rows into v7 session_lines."""
    sessions = [dict(r) for r in db.execute(SESSIONS_SQL)]
    program_roots = {r["program_root"] for r in sessions if r.get("program_root")}
    program_kinds = _program_kind_map(program_roots, room)
    labels = label(sessions, program_kinds=program_kinds)
    receipt: dict[str, Any] = {
        "rules": LINES_VERSION,
        "sessions": len(labels),
        "changed": 0,
        "removed": 0,
        "line_basis": dict(sorted(_count(labels, "line_basis").items(), key=lambda kv: -kv[1])),
    }
    if dry_run:
        receipt["dry_run"] = True
        return receipt
    have = {r[0]: tuple(r[1:]) for r in db.execute(f"SELECT {', '.join(COLUMNS)} FROM session_lines")}
    now = time.time()
    keep: set[str] = set()
    placeholders = ", ".join("?" for _ in COLUMNS)
    col_sql = ", ".join(COLUMNS)
    for row in labels:
        sid = row["session_id"]
        keep.add(sid)
        values = tuple(row[k] for k in COLUMNS)
        if have.get(sid) != values[1:]:
            db.execute(
                f"INSERT OR REPLACE INTO session_lines ({col_sql}, labelled_at) VALUES ({placeholders}, ?)",
                values + (now,),
            )
            receipt["changed"] += 1
    for gone in set(have) - keep:
        db.execute("DELETE FROM session_lines WHERE session_id=?", (gone,))
        receipt["removed"] += 1
    return receipt


def _count(labels: list[dict[str, Any]], key: str) -> dict[Any, int]:
    counts: dict[Any, int] = defaultdict(int)
    for row in labels:
        counts[row[key]] += 1
    return dict(counts)


COVERAGE_SQL = """
    SELECT l.program_root, l.line, l.line_basis, l.kind, l.component, count(DISTINCT l.session_id) AS sessions,
           sum(coalesce(c.input_uncached, 0) + coalesce(c.cache_read, 0) + coalesce(c.cache_write, 0)
               + coalesce(c.output, 0) + coalesce(c.reasoning, 0)) AS tokens,
           min(coalesce(c.model_start, c.timestamp)) AS first_at, max(coalesce(c.model_end, c.timestamp)) AS last_at
    FROM session_lines l JOIN {source} c ON c.session_id = l.session_id
    {where}
    GROUP BY 1, 2, 3, 4, 5
"""


# @beacon[
#   id=usage-db-lines@coverage,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Reads retained line detail and folded daily historical totals over the declared v7 schema (zero schema probes), pairing each program_root with Room.program_kind when available or 'not recorded'.,
# ]
def coverage(db, program: str | None = None, *, room=None) -> dict[str, Any]:
    """Token shares with exact program totals and explicitly coarse retired line detail."""
    where, params = ("WHERE l.program_root = ?", (program,)) if program else ("", ())
    source = totals_source(db)
    rows = [dict(r) for r in db.execute(COVERAGE_SQL.format(where=where, source=source), params)]
    historical = [
        dict(r)
        for r in db.execute(
            f"""
            SELECT d.folded_program_root AS program_root, NULL AS line,
                   'past 30 days: daily totals' AS line_basis, 'not recorded' AS kind, NULL AS component,
                   0 AS sessions,
                   sum(d.input_uncached+d.cache_read+d.cache_write+d.output+d.reasoning) AS tokens,
                   min(coalesce(d.first_at,d.first_call)) AS first_at,
                   max(coalesce(d.last_at,d.last_call)) AS last_at
            FROM {source} d
            WHERE d.folded=1 AND d.call_count>0"""
            + (" AND d.folded_program_root=?" if program else "")
            + " GROUP BY d.folded_program_root",
            params,
        )
    ]
    rows += historical
    program_roots = {r["program_root"] for r in rows if r.get("program_root")}
    program_kinds = _program_kind_map(program_roots, room)
    for r in rows:
        pid = r.get("program_root")
        r["program_kind"] = program_kinds.get(pid, NOT_RECORDED) if pid else "none"

    total = sum(r["tokens"] or 0 for r in rows) or 1

    def share(key: str, subset: list[dict[str, Any]]) -> list[dict[str, Any]]:
        acc: dict[Any, list[int]] = defaultdict(lambda: [0, 0])
        for r in subset:
            acc[r[key]][0] += r["sessions"]
            acc[r[key]][1] += r["tokens"] or 0
        part = sum(v[1] for v in acc.values()) or 1
        return [
            {key: k, "sessions": v[0], "tokens": v[1], "share": round(v[1] / part, 4)}
            for k, v in sorted(acc.items(), key=lambda kv: -kv[1][1])
        ]

    result: dict[str, Any] = {
        "rules": LINES_VERSION,
        "program": program,
        "tokens": total if rows else 0,
        "program_kinds": share("program_kind", rows),
        "line_basis": share("line_basis", rows),
    }
    if historical:
        result["history_note"] = "past 30 days: daily totals"
    if program:
        lines: dict[Any, dict[str, Any]] = {}
        for r in rows:
            entry = lines.setdefault(
                r["line"],
                {"line": r["line"], "sessions": 0, "tokens": 0, "first_at": None, "last_at": None, "components": []},
            )
            entry["sessions"] += r["sessions"]
            entry["tokens"] += r["tokens"] or 0
            if r["first_at"] is not None:
                entry["first_at"] = r["first_at"] if entry["first_at"] is None else min(entry["first_at"], r["first_at"])
            if r["last_at"] is not None:
                entry["last_at"] = r["last_at"] if entry["last_at"] is None else max(entry["last_at"], r["last_at"])
            part = entry.setdefault("parts", {}).setdefault(
                (r["kind"], r["component"]),
                {
                    "kind": r["kind"],
                    "component": r["component"],
                    "sessions": 0,
                    "tokens": 0,
                    "first_at": r["first_at"],
                    "last_at": r["last_at"],
                },
            )
            part["sessions"] += r["sessions"]
            part["tokens"] += r["tokens"] or 0
            if r["first_at"] is not None:
                part["first_at"] = r["first_at"] if part["first_at"] is None else min(part["first_at"], r["first_at"])
            if r["last_at"] is not None:
                part["last_at"] = r["last_at"] if part["last_at"] is None else max(part["last_at"], r["last_at"])
        for entry in lines.values():
            entry["components"] = sorted(entry.pop("parts").values(), key=lambda c: c["first_at"] or 0)
        result["lines"] = sorted(lines.values(), key=lambda e: e["first_at"] or 0)
    return result


def _sessions(n: int) -> str:
    return f"{n:,} session" + ("" if n == 1 else "s")


def _clock(at: float | None) -> str:
    return time.strftime("%m-%d %H:%MZ", time.gmtime(at)) if at else "-"


def render_coverage(result: dict[str, Any], receipt: dict[str, Any] | None = None) -> str:
    """Markdown of coverage() (and the labelling receipt when given)."""
    out = []
    if receipt:
        out.append(
            f"Lines {receipt['rules']}: {receipt['sessions']:,} sessions labelled, {receipt['changed']:,} changed"
            + (" (dry run, nothing written)" if receipt.get("dry_run") else "")
            + "."
        )
    out.append("")
    out.append("| Program kind | Sessions | Tokens (M) | Share |")
    out.append("|---|---:|---:|---:|")
    for r in result["program_kinds"]:
        out.append(f"| {r['program_kind']} | {r['sessions']:,} | {r['tokens'] / 1e6:,.1f} | {100 * r['share']:.1f}% |")
    if result["line_basis"]:
        out.append("")
        out.append("| Line basis | Sessions | Tokens (M) | Share |")
        out.append("|---|---:|---:|---:|")
        for r in result["line_basis"]:
            out.append(f"| {r['line_basis']} | {r['sessions']:,} | {r['tokens'] / 1e6:,.1f} | {100 * r['share']:.1f}% |")
    for entry in result.get("lines", []):
        out.append("")
        name = {WHOLE: "program-wide", None: "unplaced"}.get(entry["line"], entry["line"])
        out.append(
            f"**{name}**: {_sessions(entry['sessions'])}, {entry['tokens'] / 1e6:,.1f} M tokens, "
            f"{_clock(entry['first_at'])} -> {_clock(entry['last_at'])}"
        )
        for c in entry["components"]:
            out.append(
                f"- {c['kind']} · {c['component'] or '(no component)'}: {_sessions(c['sessions'])}, "
                f"{c['tokens'] / 1e6:,.1f} M, {_clock(c['first_at'])} -> {_clock(c['last_at'])}"
            )
    return "\n".join(out).strip() + "\n"
