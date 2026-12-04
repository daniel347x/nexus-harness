"""Every session's program shape, line, kind and component: a deterministic, recomputable labelling over the ledger.

Rules `l1` (LINES_VERSION), from the ledger alone (sessions, programs, the read rows), never Workflowy, a model or a
transcript, so the same ledger always gives the same labels (`usage_db lines` relabels; each build does too):

  · program shape: `quick` (its Conductor was launched as a quick program and it stayed small: at most
    QUICK_MAX_WORKERS non-helper workers, or first-to-last call within QUICK_MAX_HOURS); `full` (a full program, or a
    quick one past both bounds, which keeps `launched_quick` = 1); `job`, `manager`, `session`, `unattributed` (the
    ledger's program kinds of one-session work); `none` (no program).
  · line: a quick program while it stays small, a job or a conversation is one line, the program itself. In a full
    program (a quick one that grew included) a Conductor serves the whole program (WHOLE); a session whose start
    stamped its line (engine.meta.vocab, `--line` or its socket's title at the start) takes the line Meta answers for
    it (`session(s).line`: that stamp, or a later follow-up's), else the stamped one; a helper takes its parent's line;
    a pre-pass base serves the whole program; any other session takes the unit its title names (`U18`, `W2-U03`), but
    only a DECLARED unit, one that some non-helper session of the same program names alone (a helper's title is never
    read, so a measuring helper's `U06-A6` is never a line), and never in a program launched quick (its titles name
    other programs' units); in a program with waves a bare `U5` is its one wave's `W2-U05`, or unplaced when several
    waves have one. Several declared units: SEVERAL, with `serves` listing them. Else the line Meta answers (its
    socket's title, Meta's one parser); otherwise NULL (unplaced).
  · kind: what the session does, from its row (launch stamp, else the taxonomy's read row), else its seat role, else
    the Toolkit's socket words in a role-less title; the launcher's REMEDIATION marker makes it remediation; a helper
    takes its parent's.
  · component: the piece of its line the title names, leftmost first (`Chain 1 · r1`, `Fidelity audit 1`, `Audit 2`,
    `Readiness 2`, `FINAL`, `PREFIX`), else for building and support work `Leg 3` or `stage 0`; a helper takes its
    parent's; NULL when the title names none.

Every label carries its basis, so a reader shows how much of a program each rule placed and how much is unplaced.
Unit and component names are socket-naming conventions, not structure: a program that names its lines otherwise
(`G1`, `line A`, `Step 3`) is placed by Meta's reading of its sockets' titles, or stamps its lines at each start.
`label` reads only what it is handed; `label_lines` hands it Meta's lines (oc_meta.lines, one batch read of Meta's
index). Writes only `session_lines`.
"""
from __future__ import annotations

from collections import defaultdict
import json
import re
import time

from engine.meta import vocab

LINES_VERSION = "l1"
QUICK_MAX_WORKERS = 6        # a quick program with more non-helper workers than this ...
QUICK_MAX_HOURS = 12.0       # ... that also ran longer than this (first to last call) counts with the full programs
WHOLE = "*"                  # serves the whole program: a full program's Conductor or pre-pass base
SEVERAL = "+"                # serves several declared units, listed in `serves`
COLUMNS = ("session_id", "program_root", "program_shape", "launched_quick", "line", "line_basis", "serves", "kind",
           "kind_basis", "component", "component_basis", "rules")
ONE_LINE_KINDS = {"job": "job: one line", "manager": "Manager conversation: one line",
                  "session": "one-session program: one line"}

_PREFIX = re.compile(r"^\[ap:[A-Za-z0-9]+\]-\d+\s*")            # the launch title's `[ap:PROG]-NNN ` prefix
_HANDLES = re.compile(r"\[ap:[A-Za-z0-9]+\]|\b[0-9a-f]{8}\b")    # socket handles and commit or UUID segments
_UNIT = re.compile(r"(?<![A-Za-z0-9])(?:W(\d{1,2})-)?U(\d{1,3})([a-z]?)(?![A-Za-z0-9])")
_REMEDIATION = re.compile(r"·\s*REMEDIATION\s*·")
_QUICK_REST = re.compile(r"·\s*QUICK\s*·\s*(.*)$")
_PIECES = (   # (pattern, name) — the leftmost match names the component
    (re.compile(r"\bChain\s+(\d+)(?:[\s·,]*(?:r|round\s*)(\d+)\b)?", re.I),
     lambda m: f"Chain {int(m[1])}" + (f" · r{int(m[2])}" if m[2] else "")),
    (re.compile(r"\bFidelity\s+audit\s+(\d+)", re.I), lambda m: f"Fidelity audit {int(m[1])}"),
    (re.compile(r"\bAudit\s+(\d+)\b", re.I), lambda m: f"Audit {int(m[1])}"),
    (re.compile(r"\bReadiness(?:\s+(\d+))?\b", re.I), lambda m: "Readiness" + (f" {int(m[1])}" if m[1] else "")),
    (re.compile(r"\b(FINAL|PREFIX)\b"), lambda m: m[1]),
)
_LEG = re.compile(r"\bLeg\s*(\d+)\b", re.I)
_STAGE0 = re.compile(r"\bstage\s+0\b", re.I)
_LEG_KINDS = {"implementation", "remediation", "authoring", "sidecar"}

# A row's family (oc_stamp.ROWS codes, FAMILY or FAMILY.sub) → kind. IMPL.repair_chain is remediation (see kind_of).
ROW_KINDS = {
    "CONDUCTOR": "conductor", "SPEC_AUTHOR": "spec", "AUDIT_SPEC": "spec", "IMPL": "implementation",
    "AUDIT_IMPL": "audit", "AUDIT_WAVE": "audit", "AUDIT_OTHER": "audit", "AUDIT_REMED": "remediation",
    "CONSOLIDATOR": "consolidation", "AUDIT_CONSOL": "consolidation", "PROMPT_AUTHOR": "authoring",
    "PREPASS": "authoring", "RESEARCH": "research", "PROSE": "prose", "ANALYST": "sidecar", "READER": "sidecar",
    "SURVEY": "sidecar", "RECON_FALLBACK": "sidecar", "MEASURE_HELPER": "helper", "HOUSEKEEPING": "sidecar",
    "EXPERIMENT_SUBJECT": "experiment", "MANAGER": "manager", "MGR_TOOL": "manager", "FORKLIFT": "manager",
    "HELPER": "helper", "NO_NODE": "other",
}
# The ledger's seat roles (usage_db_sources' classification) → kind, for sessions without a row.
SEAT_KINDS = {
    "Conductor": "conductor", "implementer": "implementation", "step down implementer": "implementation",
    "test author": "implementation", "findings auditor": "audit", "adjudicator": "audit",
    "adjudicator / verdict": "audit", "piece checker": "audit", "focused auditor": "remediation",
    "spec author": "spec", "series author": "spec", "strictness pass": "spec", "readiness reader": "spec",
    "consolidator": "consolidation", "consolidation auditor": "consolidation", "prompt author": "authoring",
    "pre-pass / base": "authoring", "pre-pass fork": "authoring", "test analyst": "sidecar",
    "wall-clock optimizer": "sidecar", "fleet optimizer": "sidecar", "navigator": "sidecar",
    "planner": "sidecar", "RECON": "sidecar", "prose worker": "prose", "helper": "helper", "Manager": "manager",
    "fork / forklift": "manager", "allocator": "manager", "inbox agent": "manager",
}


def _meta(row) -> dict:
    try:
        value = json.loads(row.get("metadata") or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def _detail(title) -> str:
    """The launch title without its program prefix and without handles (so `[ap:U18ABC]` is never a unit)."""
    return _HANDLES.sub(" ", _PREFIX.sub("", title or ""))


def units_named(title) -> list[str]:
    """Every unit token a title names, canonical and sorted: `U8` → `U08`, `W2-U3` → `W2-U03`, `U3a` → `U03a`."""
    names = {(f"W{int(m[1])}-" if m[1] else "") + f"U{int(m[2]):02d}{m[3]}" for m in _UNIT.finditer(_detail(title))}
    return sorted(names)


def _waved(units) -> dict:
    """A bare unit → its one waved spelling (`U05` → `W2-U05`) when exactly one wave of the program has it, None when
    several do (ambiguous); a unit no wave has is absent and stays bare."""
    by_bare: dict = defaultdict(set)
    for unit in units:
        if unit.startswith("W"):
            by_bare[unit.split("-", 1)[1]].add(unit)
    return {bare: (next(iter(spellings)) if len(spellings) == 1 else None) for bare, spellings in by_bare.items()}


def _canon(unit, waved) -> str | None:
    """A unit in its program's spelling: waved units as named; a bare one through `waved` (None when ambiguous)."""
    return unit if unit.startswith("W") or unit not in waved else waved[unit]


def component_named(title, kind) -> str | None:
    """The piece of its line a title names: the leftmost chain round, fidelity audit, audit, readiness reading, FINAL
    or PREFIX; else, for building and support work, its leg or stage 0; else None."""
    text = _detail(title)
    found = [(m.start(), i, name(m)) for i, (rx, name) in enumerate(_PIECES) for m in [rx.search(text)] if m]
    if found:
        return min(found)[2]
    if kind in _LEG_KINDS:
        if m := _LEG.search(text):
            return f"Leg {int(m[1])}"
        if _STAGE0.search(text):
            return "stage 0"
    return None


def kind_of(row_code, seat_role, title) -> tuple[str, str]:
    """(kind, basis) of a session's own work: its row's family, else its seat role, else a role-less title's Toolkit
    words (`Findings`, `Audit N` → audit; `stage 0`, `Leg N` → implementation); the REMEDIATION marker the launcher
    puts in a title whose socket sits in a Chain turns building and auditing into remediation."""
    kind, basis = None, None
    if isinstance(row_code, str) and row_code:
        family = row_code.split(".", 1)[0].upper()
        if row_code == "IMPL.repair_chain":
            kind, basis = "remediation", "row"
        elif family in ROW_KINDS:
            kind, basis = ROW_KINDS[family], "row"
    if kind is None and seat_role in SEAT_KINDS:
        kind, basis = SEAT_KINDS[seat_role], "seat role"
    if kind is None:
        detail = _detail(title)
        rest = (m[1] if (m := _QUICK_REST.search(detail)) else "") if seat_role == "quick worker" else ""
        if re.match(r"\s*(?:Findings|Audit|Verdict)\b", rest) or re.search(r"\bAudit\s+\d+\b", rest):
            kind, basis = "audit", "title words"
        elif re.search(r"\bstage\s+0\b|\bLeg\s*\d+\b", rest, re.I):
            kind, basis = "implementation", "title words"
    if kind in ("implementation", "audit") and _REMEDIATION.search(title or ""):
        kind, basis = "remediation", f"{basis} + REMEDIATION marker"
    return (kind, basis) if kind else ("unknown", "no row, seat role or title words")


def program_shape(program_kind, rows) -> tuple[str, int]:
    """(shape, launched_quick) of one program from all of its sessions' rows (each with `kind` already set)."""
    if program_kind != "program":
        return (program_kind or "none"), 0
    launched_quick = int(any(_meta(r).get("quick_program") is True for r in rows if r["kind"] == "conductor"))
    workers = sum(1 for r in rows if r["kind"] != "conductor" and not _is_helper(r))
    firsts = [r["first_call"] for r in rows if r.get("first_call") is not None]
    lasts = [r.get("last_call") or r["first_call"] for r in rows if r.get("first_call") is not None]
    span_hours = (max(lasts) - min(firsts)) / 3600 if firsts else 0.0
    small = workers <= QUICK_MAX_WORKERS or span_hours <= QUICK_MAX_HOURS
    return ("quick" if launched_quick and small else "full"), launched_quick


def _is_helper(row) -> bool:
    code = row.get("row_code") or ""
    return row.get("seat_role") == "helper" or code.upper().startswith(("HELPER", "MEASURE_HELPER"))


# @beacon[
#   id=usage-db-lines@label,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Pure rules l1: every session's program shape (quick stays quick while small: ≤6 workers or ≤12 h), line (a small quick program, a job or a conversation = one line; in a full program, a quick one that grew included, the Conductor serves the whole program, a session whose start stamped its line takes Meta's line for it, a helper its parent's, the pre-pass base the whole program, others the unit their title names when a non-helper session names it alone (never in a program launched quick), else Meta's line from its socket's title), kind (row, else seat role, else Toolkit title words; REMEDIATION marker) and component (leftmost chain round, audit, readiness, FINAL or PREFIX, else a leg), each with its basis; unplaced stays NULL.,
# ]
def label(sessions, lines=None) -> list[dict]:
    """One label dict (COLUMNS) per session dict, from `id, program_root, program_kind, seat_role, row_code,
    parent_session, title, metadata, first_call, last_call`; `lines` is Meta's answer for each session's line
    ({id: line}, oc_meta.lines), absent ids unanswered. Pure and deterministic: no clock, no I/O."""
    rows = {r["id"]: dict(r) for r in sessions}
    for r in rows.values():
        r["own_kind"], r["own_kind_basis"] = kind_of(r.get("row_code"), r.get("seat_role"), r.get("title"))
        r["kind"] = r["own_kind"]
    programs = defaultdict(list)
    for r in rows.values():
        programs[r.get("program_root")].append(r)

    def parent(r):
        p = rows.get(r.get("parent_session"))
        return p if p is not None and p.get("program_root") == r.get("program_root") and _is_helper(r) else None

    def resolved_kind(r, seen=()):
        p = parent(r)
        if p is None or r["id"] in seen or len(seen) > 8:
            return r["own_kind"], r["own_kind_basis"]
        kind, _ = resolved_kind(p, seen + (r["id"],))
        return (kind, "helper: its parent's kind") if kind not in ("unknown", "helper") else ("helper", "helper")

    for r in rows.values():
        r["kind"], r["kind_basis"] = resolved_kind(r)

    out = {}
    for program, members in programs.items():
        program_kind = members[0].get("program_kind") if program is not None else None
        shape, launched_quick = program_shape(program_kind, members) if program is not None else ("none", 0)
        declared, waved = set(), {}
        if shape == "full" and not launched_quick:
            own = [units_named(r.get("title")) for r in members if not _is_helper(r)]
            waved = _waved({u for named in own for u in named})
            declared = {_canon(named[0], waved) for named in own if len(named) == 1} - {None}
        for r in members:
            out[r["id"]] = {"session_id": r["id"], "program_root": program, "program_shape": shape,
                            "launched_quick": launched_quick, "rules": LINES_VERSION, "kind": r["kind"],
                            "kind_basis": r["kind_basis"], "serves": None}
            if shape in ("quick", *ONE_LINE_KINDS):
                out[r["id"]].update(line=program, line_basis=ONE_LINE_KINDS.get(shape, "quick program: one line"))
            elif shape != "full":
                out[r["id"]].update(line=None, line_basis="no program")
        if shape != "full":
            continue

        def line_of(r, seen=()):
            got = out[r["id"]]
            if "line" in got:
                return got["line"]
            p = parent(r)
            said, stamped = (lines or {}).get(r["id"]), vocab.line_of(_meta(r))
            if r["kind"] == "conductor" and not _is_helper(r):
                got.update(line=WHOLE, line_basis="conductor: the whole program")
            elif stamped:     # a fact its start wrote: Meta's answer for it (a later follow-up's line), else the stamp
                got.update(line=said or stamped, line_basis="stamped: Meta's line" if said else "stamped at its start")
            elif p is not None and r["id"] not in seen and len(seen) <= 8:
                line = line_of(p, seen + (r["id"],))
                got.update(line=line, serves=out[p["id"]]["serves"],
                           line_basis="helper: its parent's line" if line else "helper: its parent is unplaced")
            elif r["own_kind"] == "authoring" and (r.get("seat_role") == "pre-pass / base"
                                                   or (r.get("row_code") or "").upper().startswith("PREPASS")):
                got.update(line=WHOLE, line_basis="pre-pass base: the whole program")
            else:
                named = [] if launched_quick else [_canon(u, waved) for u in units_named(r.get("title"))]
                units = sorted({u for u in named if u in declared})
                if len(units) == 1:
                    got.update(line=units[0], line_basis="title: one declared unit")
                elif units:
                    got.update(line=SEVERAL, serves=",".join(units), line_basis="title: several declared units")
                elif said:
                    got.update(line=said, line_basis="Meta's line")     # its socket's title, through Meta's parser
                elif launched_quick:
                    got.update(line=None, line_basis="unplaced: launched quick, no line stamped or named")
                elif None in named:
                    got.update(line=None, line_basis="unplaced: its unit is in several waves")
                elif named:
                    got.update(line=None, line_basis="unplaced: its units are not declared")
                else:
                    got.update(line=None, line_basis="unplaced: no unit named")
            return got["line"]

        for r in members:
            line_of(r)

    def component_of(r, seen=()):
        got = out[r["id"]]
        if "component" in got:
            return got["component"]
        p = parent(r)
        if p is not None and r["id"] not in seen and len(seen) <= 8:
            name = component_of(p, seen + (r["id"],))
            got.update(component=name, component_basis="helper: its parent's component" if name else None)
        else:
            name = component_named(r.get("title"), r["kind"])
            got.update(component=name, component_basis="title" if name else None)
        return got["component"]

    for r in rows.values():
        component_of(r)
    return [{k: out[sid].get(k) for k in COLUMNS} for sid in sorted(out)]


SESSIONS_SQL = """
    SELECT s.id, s.program_root, p.kind AS program_kind, s.seat_role, coalesce(s.stamp_row, r.code) AS row_code,
           s.parent_session, s.title, s.metadata, s.first_call, s.last_call
    FROM sessions s LEFT JOIN programs p ON p.id = s.program_root
    LEFT JOIN session_rows_read r ON r.session_id = s.id
"""


# @beacon[
#   id=usage-db-lines@label_lines,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Relabels every session into session_lines under rules l1 (label), each full program's sessions with Meta's lines (oc_meta.lines: one batch read of Meta's index; Meta unreadable, none, said in the receipt): writes only rows whose labels changed, removes rows of sessions gone from the ledger, stamps labelled_at on a change; dry_run computes without writing. Returns the compact receipt (sessions, changed, removed, rules, Meta's lines, sessions per line basis). Each build runs it, never fatally; usage_db lines runs it by hand.,
# ]
def label_lines(db, *, dry_run: bool = False, meta=None) -> dict:
    """Label every session and store what changed; the receipt counts sessions per line basis. ``meta``: the Meta
    to ask (default: the live one, read-only)."""
    import oc_meta
    sessions = [dict(r) for r in db.execute(SESSIONS_SQL)]
    lines = oc_meta.lines([r["id"] for r in sessions if r.get("program_kind") == "program"], meta=meta)
    labels = label(sessions, lines)
    receipt = {"rules": LINES_VERSION, "sessions": len(labels), "changed": 0, "removed": 0, "meta_lines": len(lines),
               "line_basis": dict(sorted(_count(labels, "line_basis").items(), key=lambda kv: -kv[1]))}
    if dry_run:
        receipt["dry_run"] = True
        return receipt
    have = {r[0]: tuple(r[1:]) for r in db.execute(f"SELECT {', '.join(COLUMNS)} FROM session_lines")}
    now = time.time()
    keep = set()
    for row in labels:
        keep.add(row["session_id"])
        values = tuple(row[k] for k in COLUMNS)
        if have.get(row["session_id"]) != values[1:]:
            db.execute(f"INSERT OR REPLACE INTO session_lines ({', '.join(COLUMNS)}, labelled_at) "
                       f"VALUES ({', '.join('?' for _ in COLUMNS)}, ?)", values + (now,))
            receipt["changed"] += 1
    for gone in set(have) - keep:
        db.execute("DELETE FROM session_lines WHERE session_id=?", (gone,))
        receipt["removed"] += 1
    return receipt


def _count(labels, key) -> dict:
    counts: dict = defaultdict(int)
    for row in labels:
        counts[row[key]] += 1
    return dict(counts)


COVERAGE_SQL = """
    SELECT l.program_root, l.program_shape, l.line, l.line_basis, l.kind, l.component, count(DISTINCT l.session_id) AS sessions,
           sum(coalesce(c.input_uncached, 0) + coalesce(c.cache_read, 0) + coalesce(c.cache_write, 0)
               + coalesce(c.output, 0) + coalesce(c.reasoning, 0)) AS tokens,
           min(coalesce(c.model_start, c.timestamp)) AS first_at, max(coalesce(c.model_end, c.timestamp)) AS last_at
    FROM session_lines l JOIN calls c ON c.session_id = l.session_id
    {where}
    GROUP BY 1, 2, 3, 4, 5, 6
"""


# @beacon[
#   id=usage-db-lines@coverage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=What the stored labels place, in tokens: by program shape and, for full programs, by line basis (how much a rule placed, how much is unplaced); with a program, its lines and each line's components (one per kind and name, whichever rule placed each session) with sessions, tokens and first and last round trip. Read-only.,
# ]
def coverage(db, program: str | None = None) -> dict:
    """Token shares by program shape and line basis (all programs), or one program's lines and components."""
    where, params = ("WHERE l.program_root = ?", (program,)) if program else ("", ())
    rows = [dict(r) for r in db.execute(COVERAGE_SQL.format(where=where), params)]
    total = sum(r["tokens"] or 0 for r in rows) or 1

    def share(key, subset):
        acc: dict = defaultdict(lambda: [0, 0])
        for r in subset:
            acc[r[key]][0] += r["sessions"]
            acc[r[key]][1] += r["tokens"] or 0
        part = sum(v[1] for v in acc.values()) or 1
        return [{key: k, "sessions": v[0], "tokens": v[1], "share": round(v[1] / part, 4)}
                for k, v in sorted(acc.items(), key=lambda kv: -kv[1][1])]

    result = {"rules": LINES_VERSION, "program": program, "tokens": total if rows else 0,
              "shapes": share("program_shape", rows),
              "full_line_basis": share("line_basis", [r for r in rows if r["program_shape"] == "full"])}
    if program:
        lines: dict = {}
        for r in rows:
            entry = lines.setdefault(r["line"], {"line": r["line"], "sessions": 0, "tokens": 0, "first_at": None,
                                                 "last_at": None, "components": []})
            entry["sessions"] += r["sessions"]
            entry["tokens"] += r["tokens"] or 0
            entry["first_at"] = min(x for x in (entry["first_at"], r["first_at"]) if x is not None)
            entry["last_at"] = max(x for x in (entry["last_at"], r["last_at"]) if x is not None)
            # One component per kind and name, whichever rule placed each of its sessions (a helper and its parent).
            part = entry.setdefault("parts", {}).setdefault((r["kind"], r["component"]), {
                "kind": r["kind"], "component": r["component"], "sessions": 0, "tokens": 0, "first_at": r["first_at"],
                "last_at": r["last_at"]})
            part["sessions"] += r["sessions"]
            part["tokens"] += r["tokens"] or 0
            part["first_at"] = min(part["first_at"], r["first_at"])
            part["last_at"] = max(part["last_at"], r["last_at"])
        for entry in lines.values():
            entry["components"] = sorted(entry.pop("parts").values(), key=lambda c: c["first_at"] or 0)
        result["lines"] = sorted(lines.values(), key=lambda e: e["first_at"] or 0)
    return result


def _sessions(n) -> str:
    return f"{n:,} session" + ("" if n == 1 else "s")


def _clock(at) -> str:
    return time.strftime("%m-%d %H:%MZ", time.gmtime(at)) if at else "-"


def render_coverage(result: dict, receipt: dict | None = None) -> str:
    """Markdown of coverage() (and the labelling receipt when given)."""
    out = []
    if receipt:
        out.append(f"Lines {receipt['rules']}: {receipt['sessions']:,} sessions labelled, {receipt['changed']:,} changed"
                   + (" (dry run, nothing written)" if receipt.get("dry_run") else "") + ".")
    out.append("")
    out.append("| Program shape | Sessions | Tokens (M) | Share |")
    out.append("|---|---:|---:|---:|")
    for r in result["shapes"]:
        out.append(f"| {r['program_shape']} | {r['sessions']:,} | {r['tokens'] / 1e6:,.1f} | {100 * r['share']:.1f}% |")
    if result["full_line_basis"]:
        out.append("")
        out.append("| Full programs: line basis | Sessions | Tokens (M) | Share |")
        out.append("|---|---:|---:|---:|")
        for r in result["full_line_basis"]:
            out.append(f"| {r['line_basis']} | {r['sessions']:,} | {r['tokens'] / 1e6:,.1f} | {100 * r['share']:.1f}% |")
    for entry in result.get("lines", []):
        out.append("")
        name = {WHOLE: "program-wide", SEVERAL: "several units", None: "unplaced"}.get(entry["line"], entry["line"])
        out.append(f"**{name}**: {_sessions(entry['sessions'])}, {entry['tokens'] / 1e6:,.1f} M tokens, "
                   f"{_clock(entry['first_at'])} → {_clock(entry['last_at'])}")
        for c in entry["components"]:
            out.append(f"- {c['kind']} · {c['component'] or '(no component named)'}: {_sessions(c['sessions'])}, "
                       f"{c['tokens'] / 1e6:,.1f} M, {_clock(c['first_at'])} → {_clock(c['last_at'])}")
    return "\n".join(out).strip() + "\n"
