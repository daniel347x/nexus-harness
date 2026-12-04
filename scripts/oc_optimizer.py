#!/usr/bin/env python3
"""oc_optimizer.py — the wall-clock optimizer's scripts: the digest, and the pass's start, end, skip and status.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh optimizer start "[ap:ROOT]" [--note-file F] [--agent A] [--dry-run]
    bash …/oc.sh optimizer done "[ap:ROOT]" --hot-list "[ap:H]" --next 3h|none [--why-file F]
    bash …/oc.sh optimizer skip "[ap:ROOT]" --until 2026-12-05T03:00Z|4h|done --why-file F   ·   --clear
    bash …/oc.sh optimizer status ["[ap:ROOT]"] [--json]
    bash …/oc.sh optimizer digest "[ap:ROOT]" [--since 2026-12-03T16:45Z] [--until 2026-12-04T13:40Z] [--json] [--out DIR]

The wall-clock optimizer (design [ap:G6ZET3]; manual [ap:3XGMY1]) is a frontier seat the Conductor starts every few
hours to find any way the program could finish sooner. `start` is the one command: it refuses while a pass runs (exit
2), builds the digest, picks the seat from the `wallclock_optimizers` ladder (exit 3 when no rung is open), writes the
socket and its prompt, starts the seat --no-wait and prints the background wait. The pass ends with `done`, which says
when the next is due; `skip` is the Conductor's recorded exception; `status` says what is due where.

The digest (§3) is where a program's hours went, in one file, built by script so the frontier pass reads instead of
gathers: the critical path (when no primary worker was working, and what else ran then), per-session time with the
model time spent on test and fixture work (oc_telemetry.test_side_of), test runs, transitions between primary workers,
single-tool round trips, and what several sessions read or ran again. Every number is a proxy from tool inputs and
clocks, said so on the page. It writes only ~/.local/state/opencode-companion/optimizer/‹program›/‹stamp›/ (digest.md,
digest.json), the newest few kept. The pass state is one JSON per program in …/optimizer/programs/.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

STATE = Path(os.environ.get("OC_OPTIMIZER_DIR") or Path.home() / ".local/state/opencode-companion/optimizer")
LAUNCHER = f"bash {HERE / 'oc.sh'}"
KEEP_DIGESTS = 6                      # per program; older digest folders are pruned at each build
GAP_MS = 10 * 60 * 1000               # a primary-idle interval shorter than this is ordinary turn-taking
REPEAT_SESSIONS = 3                   # read or run by at least this many sessions = worth preparing once
# Roles that are support, never a line (Program Core's word for the rest is the program's spine).
SUPPORT_ROLES = {"CONDUCTOR", "HELPER", "PROMPT AUTHOR", "RECON", "NAVIGATOR", "CONSOLIDATOR", "TEST ANALYST",
                 "WALL-CLOCK OPTIMIZER", "READINESS READER", "PIECE CHECKER", "PLANNER", "CONSOLIDATION AUDITOR",
                 "FOCUSED AUDITOR", "WHOLE-UNIT AUDITOR", "FINDINGS AUDITOR", "ADJUDICATOR", "STRICTNESS PASS",
                 "SERIES AUTHOR", "TEST AUTHOR"}
WF_READ_VERBS = {"read", "scry", "search", "point.read", "dock.peek", "dock.render", "dock.get_description",
                 "estate", "run", "render", "sift", "render_tags", "render_search", "render_symbols", "render_nodes",
                 "snippet", "ancestors"}
NORMALIZE = ((re.compile(r"\bses_[0-9A-Za-z]{10,40}|\bcc-[0-9a-f-]{20,40}"), "‹session›"),
             (re.compile(r"\[ap:[0-9A-Za-z]{6}\]"), "‹ap›"), (re.compile(r"\b[0-9a-f]{7,40}\b"), "‹hash›"),
             (re.compile(r"\d+(?![A-Za-z\d])"), "N"), (re.compile(r"\s+"), " "))
SKIP_CMD_RX = re.compile(r"oc\.sh\s+(?:steer|ask|handoff|timer)\b|oc_seat\.sh\s+(?:wait|quick|resume|info)\b|"
                         r"context_status|^\s*(?:cd\s+\S+\s*&&\s*)?(?:pwd|ls|git\s+(?:status|log|diff|rev-parse))\b")


def _min(ms) -> float:
    return round((ms or 0) / 60000, 1)


def _at(ms) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ms / 1000)) if ms else "—"


def _union(spans: list[list[int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for a, b in sorted(s for s in spans if s[0] is not None and s[1] is not None and s[1] >= s[0]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def is_primary(session: dict, parent: str | None) -> bool:
    """A line's own worker: not support, not a helper (a session with a parent seat)."""
    return not parent and (session.get("role") or "UNKNOWN") not in SUPPORT_ROLES


def _steps(session: dict) -> list[list[int]]:
    return [[r["start"], r["end"]] for r in session.get("step_details") or [] if r.get("wall_ms") is not None]


def critical_path(sessions: list[dict], parents: dict, since: int | None, until: int | None) -> dict:
    """When no primary worker had a step running: the intervals of at least GAP_MS, each with the other sessions
    that worked inside it (role and active minutes), and the window's minutes split once (no double counting)."""
    primary = [s for s in sessions if is_primary(s, parents.get(s["sid"]))]
    busy = _union([x for s in primary for x in _steps(s)])
    all_steps = [x for s in sessions for x in _steps(s)]
    start = since or min((a for a, _b in all_steps), default=None)
    end = until or max((b for _a, b in all_steps), default=None)
    if start is None or end is None:
        return {"primary_sessions": [s["sid"] for s in primary], "elapsed_ms": 0, "gaps": [], "idle_ms": 0}
    cuts, cursor = [], start
    for a, b in busy + [[end, end]]:
        a, b = max(a, start), min(b, end)
        if a - cursor >= GAP_MS:
            cuts.append([cursor, a])
        cursor = max(cursor, b)
    gaps = []
    for a, b in cuts:
        others = defaultdict(int)
        for s in sessions:
            for x, y in _steps(s):
                lo, hi = max(a, x), min(b, y)
                if hi > lo:
                    others[s.get("role") or "UNKNOWN"] += hi - lo
        gaps.append({"start": a, "end": b, "ms": b - a,
                     "others": {k: v for k, v in sorted(others.items(), key=lambda kv: -kv[1])}})
    busy_ms = sum(min(b, end) - max(a, start) for a, b in busy if min(b, end) > max(a, start))
    return {"primary_sessions": [s["sid"] for s in primary], "start": start, "end": end, "elapsed_ms": end - start,
            "primary_busy_ms": busy_ms, "idle_ms": sum(g["ms"] for g in gaps), "gaps": gaps}


def transitions(sessions: list[dict], parents: dict) -> list[dict]:
    """Primary worker to primary worker: last step of one, first step of the next (a hand-over or a landing)."""
    spans = sorted((min(a for a, _b in st), max(b for _a, b in st), s["sid"])
                   for s in sessions if is_primary(s, parents.get(s["sid"])) and (st := _steps(s)))
    return [{"from": p[2], "to": n[2], "start": p[1], "end": n[0], "ms": n[0] - p[1]}
            for p, n in zip(spans, spans[1:]) if n[0] > p[1]]


def repetition(sessions: list[dict]) -> dict:
    """What several sessions read, and the commands run again (set-ups, builds, test selections): the candidates for
    'prepare once, pass to all' and 'do once'."""
    reads, cmds = defaultdict(lambda: {"sessions": set(), "count": 0}), defaultdict(lambda: {"sessions": set(), "count": 0})
    for s in sessions:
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

    def top(table, minimum_sessions):
        rows = [{"what": k, "sessions": len(v["sessions"]), "count": v["count"], **({"tests": True} if v.get("tests") else {})}
                for k, v in table.items() if len(v["sessions"]) >= minimum_sessions or v["count"] >= 2 * minimum_sessions]
        return sorted(rows, key=lambda r: (-r["sessions"], -r["count"]))[:25]
    return {"reads": top(reads, REPEAT_SESSIONS), "commands": top(cmds, REPEAT_SESSIONS)}


def session_rows(sessions: list[dict], parents: dict) -> list[dict]:
    rows = []
    for s in sessions:
        side = s.get("test_side") or {}
        calls = s.get("step_calls") or []
        tooled = [c for c in calls if c]
        rows.append({"sid": s["sid"], "role": s.get("role"), "primary": is_primary(s, parents.get(s["sid"])),
                     "title": (s.get("title") or "")[:90], "wall_min": _min(s.get("wall_ms")),
                     "active_min": _min(s.get("active_ms")), "test_min": _min(side.get("test_ms")),
                     "mixed_min": _min(side.get("mixed_ms")), "product_min": _min(side.get("product_ms")),
                     "steps": s.get("steps"), "single_tool_share": round(sum(len(c) == 1 for c in tooled) / len(tooled), 2)
                     if tooled else None,
                     "test_tools_min": _min((s.get("tool_execution") or {}).get("tests")),
                     "background_tests": {k: (s.get("background_tests") or {}).get(k) for k in ("matched", "unmatched")}
                     | {"elapsed_min": _min((s.get("background_tests") or {}).get("elapsed_ms"))}})
    return sorted(rows, key=lambda r: (not r["primary"], -r["active_min"]))


def _meta_now(program: str) -> str:
    """Program Core's live account (lines, legs, sockets): its text, or why it could not be read."""
    try:
        out = subprocess.run(["bash", str(HERE / "oc.sh"), "meta", "program", program, "--now"], capture_output=True,
                             text=True, timeout=90)
        text = (out.stdout or out.stderr or "").strip().splitlines()
        return "\n".join(text[:60]) or "(no output)"
    except (OSError, subprocess.SubprocessError) as e:
        return f"(unreadable: {type(e).__name__})"


# @beacon[
#   id=oc-optimizer@build_digest,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The wall-clock optimizer's one file: from oc_telemetry.phase_run(calls=True) over the program's sessions (every role, helpers included), the critical path (primary-idle intervals ≥10 min and what else ran then), transitions between primary workers, per-session time with test-side model minutes and single-tool round trips, test runs, and reads/commands repeated across sessions. Pure over its inputs; Program Core's live account is passed in.,
# ]
def build_digest(res: dict, program: str, since: int | None, until: int | None, parents: dict,
                 meta_text: str = "") -> dict:
    sessions = res.get("sessions") or []
    path = critical_path(sessions, parents, since, until)
    primary = [s for s in sessions if is_primary(s, parents.get(s["sid"]))]
    side = defaultdict(int)
    for s in primary:
        for k, v in (s.get("test_side") or {}).items():
            side[k] += v
    total = res.get("total") or {}
    return {"schema": "wallclock-digest/1", "program": program, "generated_at": int(time.time() * 1000),
            "window": {"since": path.get("start"), "until": path.get("end")},
            "critical_path": path, "transitions": transitions(sessions, parents),
            "primary_test_side": dict(side), "total_test_side": total.get("test_side") or {},
            "tests": {"foreground_tool_min": _min((total.get("tool_execution") or {}).get("tests")),
                      "background": total.get("background_tests") and {
                          k: total["background_tests"].get(k) for k in ("matched", "unmatched")}
                      | {"elapsed_min": _min(total["background_tests"].get("elapsed_ms"))}},
            "sessions": session_rows(sessions, parents), "repetition": repetition(sessions),
            "program_core_now": meta_text, "problems": res.get("problems") or [], "unsupported": res.get("unsupported") or []}


def render(d: dict) -> str:
    cp, side = d["critical_path"], d["primary_test_side"]
    lines = [f"# Wall-clock digest · {d['program']}",
             f"Window {_at(d['window']['since'])} → {_at(d['window']['until'])} · built {_at(d['generated_at'])} · "
             f"schema {d['schema']}",
             "Every figure is a proxy from tool inputs and clocks (oc_telemetry --phases): correct it from the records "
             "where they disagree, and say where you did.", "",
             "## The critical path",
             f"Elapsed {_min(cp.get('elapsed_ms'))} min · a primary worker had a step running for "
             f"{_min(cp.get('primary_busy_ms'))} min · **primary idle (gaps ≥ {GAP_MS // 60000} min): "
             f"{_min(cp.get('idle_ms'))} min** in {len(cp.get('gaps') or [])} gaps · "
             f"primary sessions: {len(cp.get('primary_sessions') or [])}"]
    for g in cp.get("gaps") or []:
        others = ", ".join(f"{k} {_min(v)}" for k, v in g["others"].items()) or "nothing else ran"
        lines.append(f"- {_at(g['start'])} → {_at(g['end'])} · {_min(g['ms'])} min idle · meanwhile: {others}")
    lines += ["", "## Transitions between primary workers"]
    lines += [f"- {t['from']} → {t['to']} · {_min(t['ms'])} min ({_at(t['start'])} → {_at(t['end'])})"
              for t in d["transitions"]] or ["- none"]
    lines += ["", "## Test and fixture work (model steps by the paths their tools touched)",
              f"Primary workers: **test-side {_min(side.get('test_ms'))} min** in {side.get('test_steps', 0)} steps · "
              f"**mixed product+test {_min(side.get('mixed_ms'))} min** in {side.get('mixed_steps', 0)} · "
              f"product only {_min(side.get('product_ms'))} min in {side.get('product_steps', 0)}",
              f"All sessions: test-side {_min(d['total_test_side'].get('test_ms'))} min · mixed "
              f"{_min(d['total_test_side'].get('mixed_ms'))} min · product {_min(d['total_test_side'].get('product_ms'))} min",
              f"Test runs: foreground runner tool time {d['tests']['foreground_tool_min']} min · background "
              f"{json.dumps(d['tests']['background'], ensure_ascii=False) if d['tests']['background'] else 'none matched'}",
              "", "## Sessions (primary first)",
              "| session | role | primary | wall | active | test-side | mixed | product | single-tool steps | title |",
              "|---|---|---|---:|---:|---:|---:|---:|---:|---|"]
    for r in d["sessions"]:
        single = "" if r["single_tool_share"] is None else f"{int(100 * r['single_tool_share'])}%"
        primary_mark = "yes" if r["primary"] else ""
        title = r["title"].replace("|", "/")
        lines.append(f"| {r['sid']} | {r['role']} | {primary_mark} | {r['wall_min']} | {r['active_min']} | "
                     f"{r['test_min']} | {r['mixed_min']} | {r['product_min']} | {single} | {title} |")
    rep = d["repetition"]
    lines += ["", f"## Read by {REPEAT_SESSIONS} or more sessions (prepare once, pass to all)"]
    lines += [f"- {r['sessions']} sessions, {r['count']} reads · {r['what']}" for r in rep["reads"]] or ["- none"]
    lines += ["", "## Commands run again (set-ups, builds, test selections)"]
    lines += [f"- {r['sessions']} sessions, {r['count']} runs{' · tests' if r.get('tests') else ''} · `{r['what']}`"
              for r in rep["commands"]] or ["- none"]
    lines += ["", "## Program Core now (oc.sh meta program --now)", "```", d["program_core_now"] or "(not read)", "```"]
    if d["problems"] or d["unsupported"]:
        lines += ["", "## Unread (lower bounds above)"]
        lines += [f"- {r['sid']} · {r.get('error') or r.get('reason')}" for r in d["problems"] + d["unsupported"]]
    return "\n".join(lines) + "\n"


def _prune(folder: Path) -> None:
    for old in sorted((p for p in folder.parent.glob("2*") if p.is_dir() and p != folder), reverse=True)[KEEP_DIGESTS - 1:]:
        for f in old.iterdir():
            f.unlink()
        old.rmdir()


# @beacon[
#   id=oc-optimizer@digest,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer digest "[ap:ROOT]" [--since/--until ISO] [--out DIR] [--json]: runs oc_telemetry over every session of the program (both backends, helpers included) with each step's calls kept, reads the optimizer's own earlier passes as support (their row ANALYST.wallclock or their title, never a primary worker), reads Program Core's live account, and writes digest.md + digest.json into ~/.local/state/opencode-companion/optimizer/‹core›/‹stamp›/ (the newest KEEP_DIGESTS kept), printing the path. --since defaults (on the command line) to the last pass's start in the state file. Read-only otherwise.,
# ]
def digest(program: str, since: int | None = None, until: int | None = None, out: Path | None = None,
           use_cache: bool = True) -> tuple[Path, dict]:
    import oc_telemetry as T
    inv = T.Inventory()
    targets = T.phase_program_targets(inv, program)
    parents = {t["sid"]: t.get("parent") for t in targets}
    res = T.phase_run(inv, targets, use_cache, since, until, calls=True)
    by_sid = {t["sid"]: t for t in targets}
    for s in res.get("sessions") or []:            # the engine's title words do not know this role yet
        if s.get("role") in (None, "UNKNOWN") and is_pass_session(s, by_sid.get(s["sid"])):
            s["role"] = "WALL-CLOCK OPTIMIZER"
    d = build_digest(res, program, since, until, parents, _meta_now(program))
    core = re.sub(r"[^0-9A-Za-z]", "", program.replace("[ap:", "")) or "program"
    folder = out or STATE / core / time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "digest.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "digest.md").write_text(render(d), encoding="utf-8")
    if out is None:
        _prune(folder)
    return folder / "digest.md", d


def _handle(text: str) -> str:
    text = text.strip()
    return f"[ap:{text}]" if re.fullmatch(r"[0-9A-Z]{6}", text) else text


# ------------------------------------------------------------------------------------- the pass: state and timing

PROGRAMS = STATE / "programs"         # one small JSON per program: its last pass, the next due, a skip, reminders
FLEET_DIR = STATE / "fleet"           # the once-over's run folders, FO-‹stamp›/
ROW = "ANALYST.wallclock"             # the pass's stamp row (oc_stamp.ROWS): Program Core files it as support
LADDER = "wallclock_optimizers"       # the seat ladders page's ladder for this role ([ap:UM3CSW])
DEFAULT_LADDER = {"preferred": ["sol61-xhigh", "opus55-xhigh"], "acceptable": ["sol61-max", "opus55-max"],
                  "last_resort": []}  # design §4, used only when the page has no such ladder
TIERS = ("preferred", "acceptable", "last_resort")
MANUAL = "[ap:3XGMY1]"
FIRST_PASS_AFTER_S = 2 * 3600         # a program's first pass is due once it has run this long
NO_DONE_NEXT_S = 2 * 3600             # a pass that ended without `done` (its seat died): the next is due this long after
NEXT_RANGE_S = (3600, 12 * 3600)      # `done --next` takes 1h–12h, or none
RUNNING_STATES = ("busy", "waiting")  # Program Core's session readings that mean a pass still runs
BAND_RANK = {"cold": 0, "on line": 1, "unknown": 2, "hot": 3}
META_READ_S = 60                      # Program Core's index read, bounded
WORKFLOWY_READ_S = 60                 # the root, its children, Working notes and the StageConfiguration, bounded
SEAT_START_S = 600                    # oc_seat.sh quick --no-wait returns once the seat has its first message
SEAT_SCRIPT = HERE / "oc_seat.sh"
WALLCLOCK_TITLE = re.compile(r"wall-?clock[ _]optimizer", re.I)
WORKING_NOTES = re.compile(r"^\s*(?:\[ap:[A-Z0-9]+\]\s*)?📁\s*Working notes\b")
HOT_LIST = re.compile(r"^\s*(?:\[ap:[A-Z0-9]+\]\s*)?(?:🏎️?\s*Wall-clock hot list|🔥\s*Test hot list)\b", re.I)
AP_IN = re.compile(r"\[ap:([A-Z0-9]{6})\]")
SID = re.compile(r"\b(ses_[0-9A-Za-z]{10,40}|cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b")


def is_pass_session(session: dict, target: dict | None = None) -> bool:
    """A session that is one of the optimizer's own passes: its title says so, or its launch row is ANALYST.wallclock."""
    if WALLCLOCK_TITLE.search(str(session.get("title") or "")) or WALLCLOCK_TITLE.search(str((target or {}).get("title") or "")):
        return True
    import oc_stamp
    return ((oc_stamp.read_launch_stamp((target or {}).get("record")) or {}).get("row")) == ROW


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(ts)) if ts else None


def _span(seconds: float) -> str:
    minutes = int(abs(seconds) // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes} min"


def parse_duration(text) -> int | None:
    """`3h`, `90m`, `2h30m`, `3.5h` → seconds, or None."""
    t = str(text or "").strip().lower().replace(" ", "")
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+)m(?:in)?)?", t)
    if not t or not m or not (m[1] or m[2]):
        return None
    return int(float(m[1] or 0) * 3600 + int(m[2] or 0) * 60)


def parse_time(text, now: float) -> float | None:
    """A duration from now (`4h`), or a UTC time (`2026-12-05T03:00Z`; one with no zone is read as UTC) → epoch s."""
    seconds = parse_duration(text)
    if seconds is not None:
        return now + seconds
    from datetime import datetime, timezone
    try:
        when = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def state_file(program: str) -> Path:
    return PROGRAMS / f"{re.sub(r'[^0-9A-Za-z]', '', program.replace('[ap:', '')) or 'program'}.json"


def load_state(program: str) -> dict:
    try:
        st = json.loads(state_file(program).read_text(encoding="utf-8"))
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(program: str, st: dict) -> Path:
    """Write the program's state file whole, through a temporary file beside it (never half written)."""
    path = state_file(program)
    path.parent.mkdir(parents=True, exist_ok=True)
    st.update(schema="wallclock-state/1", program=program, updated=_iso(_now()))
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def _bounded(fn, seconds: float):
    """fn() on a worker thread for at most `seconds` (Program Core's records reads run event loops of their own, so
    they never run on a caller's); TimeoutError past it, the late answer abandoned."""
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(fn).result(timeout=seconds)
    finally:
        pool.shutdown(wait=False)


def program_facts(program: str, *, fresh: bool = True) -> dict:
    """What Program Core's index holds about a program and its passes → {handle, kind, name, status, activity,
    conductor, first_started, passes: [{sid, started, state, at}] newest first}, or {error, passes: []}. The passes
    are its members stamped ANALYST.wallclock; with `fresh`, each pass's state is read from its backend now."""
    def ask() -> dict:
        import oc_meta
        meta = oc_meta.open_meta()
        view = meta.program(program)
        members = list(view.members or ())
        sessions = meta.sessions(members) if members else {}
        passes = [s for s in sessions.values() if (s.role or "") == ROW]
        if fresh and passes:
            now = meta.sessions([s.id for s in passes], fresh=True)
            passes = [now.get(s.id) or s for s in passes]
        started = [s.started for s in sessions.values() if s.started]
        return {"handle": view.handle, "kind": view.kind, "name": view.name, "status": view.status,
                "activity": view.activity, "conductor": view.conductor, "lifecycle": view.lifecycle,
                "first_started": min(started) if started else None,
                "passes": sorted(({"sid": s.id, "started": s.started, "state": s.state.value, "at": s.state.at}
                                  for s in passes), key=lambda p: -(p["started"] or 0))}
    try:
        return _bounded(ask, META_READ_S)
    except Exception as e:  # noqa: BLE001 — an unreadable Program Core is a reading, never a crash
        return {"error": " ".join(str(e).split())[:200] or type(e).__name__, "passes": []}


# @beacon[
#   id=oc-optimizer@pass_timing,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=When a program's next wall-clock optimizer pass is due, the one reading status and the doorbell share: running (a pass session Program Core reads busy or waiting); skipped (the Conductor's skip, until a time or until done); none (the last pass's done --next none); due/later at the last done's --next; a pass that ended without done is due 2 h after its end (Program Core's newest ANALYST.wallclock session stands in for a lost state file); no pass yet: due once the program has run 2 h.,
# ]
def pass_timing(st: dict, facts: dict, now: float) -> dict:
    """→ {state, due_at, last, why, running}: state is running · skipped · none · due · later · unknown. `last` is the
    newest pass on record ({session, started, ended, hot_list, source}), the state file's, else Program Core's."""
    passes = facts.get("passes") or []
    running = next((p for p in passes if p.get("state") in RUNNING_STATES), None)
    start, done = st.get("last_start") or {}, st.get("last_done") or {}
    newest = passes[0] if passes else None
    last = None
    if start:
        last = {"session": start.get("session"), "started": start.get("at"), "socket": start.get("socket"),
                "agent": start.get("agent"), "source": "state"}
    if newest and newest["sid"] != (last or {}).get("session") and (
            not last or (newest.get("started") or 0) > (last.get("started") or 0) + 120):
        last = {"session": newest["sid"], "started": newest.get("started"), "source": "program core"}
    if last and newest and newest["sid"] == last.get("session") and newest.get("state") not in RUNNING_STATES:
        last["ended"] = newest.get("at")
    finished = bool(done) and (done.get("at") or 0) >= ((last or {}).get("started") or 0)
    if finished:
        last = {**(last or {}), "ended": done.get("at"), "hot_list": done.get("hot_list")}
    out = {"last": last, "running": running and running["sid"]}
    if running:
        return {**out, "state": "running", "due_at": None, "why": f"pass {running['sid']} is {running['state']}"}
    skip = st.get("skip") or {}
    if skip and ((skip.get("until_done") and facts.get("status") not in ("done", "sealed"))
                 or (skip.get("until") or 0) > now):
        until = "the program is done" if skip.get("until_done") else _iso(skip.get("until"))
        return {**out, "state": "skipped", "due_at": skip.get("until"), "why": f"skipped until {until}: {skip.get('why')}"}
    if finished and done.get("none"):
        return {**out, "state": "none", "due_at": None, "why": f"the last pass set none: {done.get('why') or '—'}"}
    if finished and done.get("next"):
        due, why = done["next"], f"set by the last pass's done ({_iso(done.get('at'))})"
    elif last:
        ended = last.get("ended") or last.get("started") or now
        due, why = ended + NO_DONE_NEXT_S, "the last pass ended without done: 2 h after it"
    elif facts.get("first_started"):
        due, why = facts["first_started"] + FIRST_PASS_AFTER_S, "no pass yet: 2 h after the program's first session"
    else:
        return {**out, "state": "unknown", "due_at": None,
                "why": f"Program Core has no start for it ({facts.get('error') or 'no sessions'})"}
    return {**out, "state": "due" if due <= now else "later", "due_at": due, "why": why}


# --------------------------------------------------------------------------------------------- the pass's seat

def ladder_rungs(ladders: dict | None) -> tuple[list[tuple[str, str]], bool]:
    """[(tier, seat)] of the wallclock_optimizers ladder in tier order, and whether it came from the page (else the
    built-in DEFAULT_LADDER). A tier may be a single seat."""
    ladder = (ladders or {}).get(LADDER)
    from_page = isinstance(ladder, dict)
    rungs = []
    for tier in TIERS:
        listed = (ladder if from_page else DEFAULT_LADDER).get(tier) or []
        listed = [listed] if isinstance(listed, str) else listed if isinstance(listed, (list, tuple)) else []
        rungs += [(tier, s.strip()) for s in listed if isinstance(s, str) and s.strip()]
    return rungs, from_page


# @beacon[
#   id=oc-optimizer@choose_seat,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=The wall-clock optimizer's seat (design §4): within each tier of the wallclock_optimizers ladder in order, the open rungs (a quick agent file, a known family, not closed by the program's allocator line, not at its wall) by room (cold, on line, unknown, hot), ladder order breaking ties (Sol before Opus); the first tier with an open rung wins. Nothing below frontier: none open is None, and start exits 3.,
# ]
def choose_seat(ladders: dict | None, bands: dict | None, closed, families: dict[str, str], *,
                agents: Path | None = None) -> tuple[dict | None, list[str]]:
    """→ ({agent, seat, family, band, tier}, every rung passed over with why) or (None, every rung with why)."""
    from oc_seat_posture import AGENTS, family_of, model_of_agent
    agents = agents or AGENTS
    rungs, _ = ladder_rungs(ladders)
    closed, passed = set(closed or ()), []
    for tier in TIERS:
        open_ = []
        for at, (rung_tier, seat) in enumerate(rungs):
            if rung_tier != tier:
                continue
            agent = seat if seat.startswith("quick-") else f"quick-{seat}"
            try:
                model = model_of_agent(agent, agents) if re.fullmatch(r"quick-[A-Za-z0-9-]+", agent) else None
            except (OSError, UnicodeError):
                model = None
            family = family_of(model, families)
            band = (bands or {}).get(family) if family else None
            band = band if band in BAND_RANK or band == "wall" else "unknown"
            why = ("no quick agent file" if not model else "family unknown" if not family
                   else f"{family} closed by the program's allocator line" if family in closed
                   else f"{family} at its wall" if band == "wall" else None)
            if why:
                passed.append(f"{seat} ({why})")
            else:
                open_.append((BAND_RANK[band], at, {"agent": agent, "seat": seat, "family": family, "band": band,
                                                      "tier": tier}))
        if open_:
            open_.sort(key=lambda row: row[:2])
            pick = open_[0][2]
            passed += [f"{row[2]['seat']} ({row[2]['family']} {row[2]['band']})" for row in open_[1:]]
            return pick, passed
    return None, passed


# ------------------------------------------------------------------------------------- the program's records

async def _records(program: str) -> dict:
    import html
    from oc_common import WorkflowyHTTP, cached_children, extract_yaml_block, quick_policy
    async with WorkflowyHTTP() as wf:
        name, note = await wf.read_note(program)
        note = html.unescape(note or "")
        quick = quick_policy(note)
        policy = quick[0] if quick else (extract_yaml_block(note, "policy") or {}).get("policy") or {}
        interface = (extract_yaml_block(note, "program_interface", history=False) or {}).get("program_interface") or {}
        _, kids = await cached_children(wf, program)
        working = next((k for k in kids if WORKING_NOTES.match(k.get("name") or "")), None)
        found = [k for k in kids if HOT_LIST.match(k.get("name") or "")]
        if working:
            found += [k for k in (await cached_children(wf, working["uuid"]))[1] if HOT_LIST.match(k.get("name") or "")]
        stage, stage_handle = {}, None
        if not quick:
            seed = interface.get("seed") if isinstance(interface.get("seed"), dict) else {}
            value = seed.get("stage_configuration")
            stage_handle = value.get("handle") if isinstance(value, dict) else value
            if isinstance(stage_handle, list) and len(stage_handle) == 1:      # YAML reads [ap:X] unquoted as a list
                stage_handle = f"[{stage_handle[0]}]"
            if stage_handle and str(stage_handle) != program:
                _, stage_note = await wf.read_note(str(stage_handle))
                stage = (extract_yaml_block(html.unescape(stage_note or ""), "stage_configuration") or {}).get(
                    "stage_configuration") or {}
    found.sort(key=lambda k: "Test hot list" in (k.get("name") or ""))      # a 🏎️ page before an older 🔥 one
    hot = found[0] if found else None
    tests = (stage.get("tests") if isinstance(stage, dict) else None) or policy.get("tests") or {}
    maps = policy.get("maps") or ([policy["map"]] if policy.get("map") else []) or (stage or {}).get("maps") or []
    return {"name": re.sub(r"^\[name:[^\]]*\]\s*", "", name or "").strip(), "quick": quick is not None,
            "policy": policy, "plan": policy.get("job") if quick else interface.get("state"),
            "working": working and {"uuid": working["uuid"], "name": working.get("name")},
            "hot_list": hot and {"handle": _node_handle(hot), "name": hot.get("name"),
                                 "older": "Test hot list" in (hot.get("name") or "")},
            "maps": [str(m) for m in maps] if isinstance(maps, list) else [str(maps)],
            "stage": stage_handle, "tests": tests if isinstance(tests, dict) else {"protocol": str(tests)}}


def _node_handle(row: dict) -> str:
    m = AP_IN.search(row.get("name") or "")
    return f"[ap:{m[1]}]" if m else str(row.get("uuid") or "")[:8]


def program_records(program: str) -> dict:
    """One bounded Workflowy pass over the program's own records: its root (name, kind, policy, plan), its 📁 Working
    notes, its hot list (a 🏎️ Wall-clock hot list, else an older 🔥 Test hot list) and, in a full program, its
    StageConfiguration's tests block."""
    from oc_common import run_bounded
    return run_bounded(lambda: _records(program), WORKFLOWY_READ_S)


def allocator_line(program: str) -> tuple[list, str | None]:
    """[(where, block)] of the program's recorded allocator line in force (oc_seat_posture.recorded_blocks), and why
    it could not be read (None when it was)."""
    from oc_seat_posture import recorded_blocks
    try:
        return recorded_blocks(program), None
    except Exception as e:  # noqa: BLE001 — an unreadable line closes nothing; the prompt says so
        return [], " ".join(str(e).split())[:160] or type(e).__name__


def _title(name: str) -> str:
    text = AP_IN.sub("", name or "")
    text = re.sub(r"(?:\s+#[\w-]+)+\s*$", "", text)
    return re.sub(r"^\s*(?:⚡\s*QUICK PROGRAM|PROGRAM)\s*·\s*", "", text).strip()


def socket_title(since: float, agent: str) -> str:
    """The pass's socket title (design §9): ⚡ QUICK · WALL-CLOCK OPTIMIZER · since ‹HH:MM› UTC · ‹agent›."""
    return f"⚡ QUICK · WALL-CLOCK OPTIMIZER · since {time.strftime('%H:%M', time.gmtime(since))} UTC · {agent}"


def compose_prompt(*, program: str, records: dict, since: float | None, until: float, digest_path: str,
                   previous: dict | None, blocks: list, line_error: str | None, closed, note: str | None) -> str:
    """The pass's socket note: the prompt template of the Conductor-side draft [ap:65EZ1F] §7, filled in."""
    hot = records.get("hot_list")
    home = (f"📁 Working notes {records['working']['uuid'][:8]}" if records.get("working") else "the root " + program)
    if hot and hot.get("older"):
        hot_line = (f"{hot['handle']} (an older 🔥 Test hot list: rename it `🏎️ Wall-clock hot list` and rewrite it in "
                    "place, keeping its handle)")
    elif hot:
        hot_line = f"{hot['handle']} (rewrite it in place)"
    else:
        hot_line = f"none yet (create `🏎️ Wall-clock hot list` beneath {home})"
    prev = (f"{previous.get('session') or '—'}, ended {_iso(previous.get('ended')) or 'without done'}"
            if previous else "none")
    plan = records.get("plan")
    plan_line = (f"the job {plan}" if records.get("quick") else f"ConductorState {plan}") if plan else "none recorded"
    maps = ", ".join(records.get("maps") or []) or (f"see the StageConfiguration {records['stage']}"
                                                     if records.get("stage") else "none recorded")
    tests = records.get("tests") or {}
    tests_line = (" · ".join(f"{k} {tests[k]}" for k in ("protocol", "cadence", "run_from") if tests.get(k))
                  or "none recorded")
    newest = next(((where, b) for where, b in reversed(blocks) if isinstance(b, dict)), None)
    if newest:
        line = " ".join(str(newest[1].get("last_line") or json.dumps(newest[1], ensure_ascii=False)).split())[:300]
        alloc = f"{line} (from {newest[0]})"
    else:
        alloc = f"none recorded{f' (unreadable: {line_error})' if line_error else ''}"
    alloc += f" · closed: {', '.join(sorted(closed)) or 'none'}"
    title = _title(records.get("name") or "")
    return "\n".join([
        "session_role: WALLCLOCK_OPTIMIZER",
        f"You are this program's wall-clock optimizer. Read your manual first: {MANUAL}. It is your whole job.",
        "",
        f"Program: {program} · {'quick' if records.get('quick') else 'full'} · {title}",
        f"Window: since {_iso(since) or 'the first worker'} (the last pass, or the first worker's start) until {_iso(until)}",
        f"Digest: {digest_path} (JSON beside it). Read it first.",
        f"Hot list: {hot_line}",
        f"Previous pass: {prev}",
        f"Plan: {plan_line}",
        f"Project Maps (standing rules bind your recommendations; the test must-read is there): {maps}",
        f"Tests: {tests_line}",
        f"Allocator line: {alloc}",
        f"From the Conductor: {note.strip() if note and note.strip() else 'nothing'}",
        "",
        f"Run every oc_* command as bash {HERE / 'oc.sh'} ‹name›.",
        f"End with: oc.sh optimizer done \"{program}\" --hot-list \"{hot['handle'] if hot else '[ap:H]'}\" "
        "--next ‹duration|none›",
    ]) + "\n"


async def _capture(parent: str, name: str, content: str) -> str:
    from oc_common import WorkflowyHTTP, note_json
    async with WorkflowyHTTP() as wf:
        reply = await wf.call("anchor", "point.capture", {"parent_handle": parent, "name": name, "content": content,
                                                          "ap_id": "auto", "tags": ["prog-recon"]})
    j = note_json(reply) or {}
    ap = (j.get("detail") or {}).get("ap_id") or j.get("ap_id")
    if j.get("success") is False or not re.fullmatch(r"\[ap:[A-Z0-9]+\]", str(ap or "")):
        raise RuntimeError(f"the capture returned no AP-ID: {reply[:200]}")
    return ap


def write_socket(parent: str, name: str, content: str) -> str:
    from oc_common import run_bounded
    return run_bounded(lambda: _capture(parent, name, content), WORKFLOWY_READ_S)


def seat_command(agent: str, socket: str, program: str) -> list[str]:
    return ["bash", str(SEAT_SCRIPT), "quick", "--agent", agent, "--socket", socket, "--program", program,
            "--row", ROW, "--no-wait"]


def start_seat(agent: str, socket: str, program: str) -> tuple[str | None, str, int]:
    """oc_seat.sh quick … --row ANALYST.wallclock --no-wait → (its session id, its output, its exit code)."""
    done = subprocess.run(seat_command(agent, socket, program), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=SEAT_START_S)
    out = (done.stdout or "") + (done.stderr or "")
    launch = next((line for line in out.splitlines() if line.lstrip().startswith("🚀")), "")
    found = SID.search(launch) or SID.search(out)
    return (found[1] if found else None), out, done.returncode


def wait_line(sid: str) -> str:
    return f"bash {SEAT_SCRIPT} wait {sid} --max 3000"


def _read_text(path: str | None) -> str | None:
    if not path:
        return None
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


# @beacon[
#   id=oc-optimizer@cmd_start,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer start "[ap:ROOT]" [--note-file F] [--agent A] [--dry-run]: the Conductor's one command for a wall-clock optimizer pass. Refuses while a pass runs (exit 2, naming it); reads the root, Working notes, hot list and StageConfiguration tests; picks the seat (choose_seat over the wallclock_optimizers ladder, the posture's bands and the program's closed families; exit 3 when no rung is open); builds the digest since the last pass; writes the socket ⚡ QUICK · WALL-CLOCK OPTIMIZER · since HH:MM UTC · agent (#prog-recon, beneath Working notes or the root) with its prompt; starts oc_seat.sh quick --row ANALYST.wallclock --no-wait; records the start; prints the socket, session and background wait. --dry-run reads only.,
# ]
def cmd_start(program: str, *, agent: str | None = None, note: str | None = None, dry_run: bool = False) -> int:
    now = _now()
    st = load_state(program)
    facts = program_facts(program)
    timing = pass_timing(st, facts, now)
    if timing["state"] == "running":
        print(f"⛔ a wall-clock optimizer pass already runs in {program}: {timing['running']} "
              f"(collect it: {wait_line(timing['running'])}). Nothing started.")
        return 2
    try:
        records = program_records(program)
    except Exception as e:  # noqa: BLE001
        print(f"❌ {program}'s records could not be read ({' '.join(str(e).split())[:200] or type(e).__name__}); "
              "nothing started")
        return 1
    blocks, line_error = allocator_line(program)
    from oc_seat_posture import call_families, closed_families, read_bands, read_ladders
    closure = closed_families(program, recorded=lambda _p: blocks)
    ladders, source = read_ladders()
    bands, at, band_error = read_bands()
    if agent:
        seat = {"agent": agent if agent.startswith("quick-") else f"quick-{agent}", "seat": agent, "tier": "--agent"}
        passed = []
    else:
        seat, passed = choose_seat(ladders, bands, closure.families, call_families())
    print(f"🏎️ Wall-clock optimizer · {program} · {'quick' if records['quick'] else 'full'} · "
          f"{_title(records['name'])[:90]}")
    print(f"   last pass: {timing['last'] and timing['last'].get('session') or 'none'} · {timing['why']}")
    print(f"   posture {at or 'unreadable' + (f' ({band_error})' if band_error else '')} · ladder "
          f"{LADDER} from {source if ladder_rungs(ladders)[1] else 'the built-in default'} · closed: "
          f"{', '.join(sorted(closure.families)) or 'none'}"
          + (f" · ⚠️ allocator line unreadable: {line_error}" if line_error else ""))
    if not seat:
        print(f"⏳ no rung of {LADDER} is open: {'; '.join(passed) or 'the ladder is empty'}. Nothing below frontier "
              "runs this pass: retry at the next doorbell (30 min) or once `oc.sh posture` shows ChatGPT or Claude "
              "below its wall, or name another frontier seat with --agent. Nothing started.")
        return 3
    print(f"   seat: {seat['agent']} ({seat['tier']}" + (f", {seat['family']} {seat['band']}" if seat.get('family') else "")
          + ")" + (f" · passed over: {'; '.join(passed)}" if passed else ""))
    previous = timing["last"]
    since = (previous or {}).get("started")
    parent = records["working"]["uuid"] if records.get("working") else program
    if dry_run:
        core = re.sub(r"[^0-9A-Za-z]", "", program.replace("[ap:", ""))
        digest_path, window_since = f"{STATE}/{core}/‹stamp›/digest.md", since or facts.get("first_started")
    else:
        path, d = digest(program, int(since * 1000) if since else None)
        digest_path, window_since = str(path), (d["window"]["since"] or 0) / 1000 or since
        print(f"   digest: {digest_path}")
    title = socket_title(window_since or now, seat["agent"])
    prompt = compose_prompt(program=program, records=records, since=window_since, until=now, digest_path=digest_path,
                            previous=previous, blocks=blocks, line_error=line_error, closed=closure.families, note=note)
    if dry_run:
        print(f"   socket (not written): {title} #prog-recon beneath {parent}")
        print("   its prompt:\n" + "\n".join("     │ " + line for line in prompt.rstrip("\n").splitlines()))
        print("   would run: " + " ".join(seat_command(seat["agent"], "[ap:‹socket›]", program)))
        print(f"🧪 dry run: nothing written, nothing started. A real start prints its background wait: "
              f"{wait_line('‹session›')}")
        return 0
    try:
        socket = write_socket(parent, title, prompt)
    except Exception as e:  # noqa: BLE001
        print(f"❌ the socket could not be written beneath {parent} ({' '.join(str(e).split())[:200]}); nothing started")
        return 1
    print(f"   socket: {socket}")
    try:
        sid, out, code = start_seat(seat["agent"], socket, program)
    except (OSError, subprocess.SubprocessError) as e:
        sid, out, code = None, f"{type(e).__name__}: {e}", 1
    if not sid:
        tail = "\n".join(out.strip().splitlines()[-6:])
        print(f"❌ the seat did not start (exit {code}); the socket {socket} is written. Start it by hand:\n   "
              + " ".join(seat_command(seat["agent"], socket, program)) + f"\n{tail}")
        return 1
    st["last_start"] = {"at": now, "session": sid, "socket": socket, "agent": seat["agent"], "digest": digest_path,
                        "since": window_since}
    st["history"] = ([st["last_start"]] + list(st.get("history") or []))[:20]
    st.pop("skip", None)
    st.pop("reminders", None)
    save_state(program, st)
    print(f"🚀 pass started: {sid} · {seat['agent']} · socket {socket}")
    print(f"🛎️ Collect it beside your wait, in the background (Claude Code Bash run_in_background: true; OpenCode "
          f"background: true); exit 2 = still running, start the same wait again:\n   {wait_line(sid)}")
    print(f"   Record it as support (quick_state.support, or ConductorState in_flight): wall-clock optimizer · "
          f"{socket} · {sid}. Its Result's Act-now items are yours to adopt, adapt or decline, one line each.")
    return 0


# @beacon[
#   id=oc-optimizer@cmd_done,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer done "[ap:ROOT]" --hot-list "[ap:H]" --next 1h–12h|none [--why-file F]: a wall-clock optimizer pass's last act. Records when it ended, its hot list and when the next pass is due (none needs a why), and clears the doorbell's reminders for the period. Writes only the program's state file.,
# ]
def cmd_done(program: str, hot_list: str, next_text: str, why: str | None) -> int:
    now = _now()
    hot = _handle(hot_list)
    if not re.fullmatch(r"\[ap:[A-Z0-9]{6}\]|[0-9a-f]{8}(?:-[0-9a-f-]{27})?", hot):
        print(f"❌ --hot-list {hot_list!r} is not a handle ([ap:XXXXXX] or an 8-hex UUID segment)")
        return 2
    if next_text.strip().lower() == "none":
        if not (why or "").strip():
            print("❌ --next none needs --why-file: say why nothing more can be gained")
            return 2
        next_at = None
    else:
        seconds = parse_duration(next_text)
        if seconds is None or not NEXT_RANGE_S[0] <= seconds <= NEXT_RANGE_S[1]:
            print(f"❌ --next {next_text!r}: give a duration from 1h to 12h (e.g. 3h, 2h30m), or none")
            return 2
        next_at = now + seconds
    st = load_state(program)
    st["last_done"] = {"at": now, "hot_list": hot, "next": next_at, "none": next_at is None,
                       "why": (why or "").strip() or None, "session": (st.get("last_start") or {}).get("session")}
    st.pop("reminders", None)
    save_state(program, st)
    print(f"✅ pass recorded for {program}: ended {_iso(now)} · hot list {hot} · next "
          + (f"due {_iso(next_at)} (in {_span(next_at - now)})" if next_at else f"none: {st['last_done']['why']}"))
    return 0


# @beacon[
#   id=oc-optimizer@cmd_skip,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer skip "[ap:ROOT]" --until UTC|duration|done --why-file F, or --clear: the Conductor's recorded exception (Dan: a truly short program, very high confidence it is not needed, or another reason). Silences the doorbell until then; start clears it. Writes only the program's state file.,
# ]
def cmd_skip(program: str, until: str | None, why: str | None, clear: bool) -> int:
    now = _now()
    st = load_state(program)
    if clear:
        had = st.pop("skip", None)
        save_state(program, st)
        print(f"✅ skip cleared for {program}" if had else f"✅ {program} had no skip")
        return 0
    if not until or not (why or "").strip():
        print("❌ skip needs --until ‹UTC time|duration|done› and --why-file F (or --clear)")
        return 2
    if until.strip().lower() == "done":
        st["skip"] = {"at": now, "until": None, "until_done": True, "why": why.strip()}
    else:
        when = parse_time(until, now)
        if when is None or when <= now:
            print(f"❌ --until {until!r}: give a future UTC time (2026-12-05T03:00Z), a duration (4h) or done")
            return 2
        st["skip"] = {"at": now, "until": when, "until_done": False, "why": why.strip()}
    save_state(program, st)
    print(f"✅ {program}: no wall-clock optimizer pass until "
          + ("the program is done" if st["skip"]["until_done"] else _iso(st["skip"]["until"]))
          + f" ({st['skip']['why'][:160]}). Add one line to your next DECISION (or quick_state's notes).")
    return 0


def running_programs() -> tuple[list[str], str | None]:
    """The programs Program Core's index reads as running (overview(): no fresh read), or ([], why)."""
    def ask():
        import oc_meta
        return [c.handle for c in oc_meta.open_meta().overview().programs if c.status == "running"]
    try:
        return _bounded(ask, META_READ_S), None
    except Exception as e:  # noqa: BLE001
        return [], " ".join(str(e).split())[:160] or type(e).__name__


def fleet_newest() -> dict | None:
    """The newest once-over run folder: {run, report, at}, or None."""
    runs = sorted((p for p in FLEET_DIR.glob("FO-*") if p.is_dir()), reverse=True) if FLEET_DIR.is_dir() else []
    if not runs:
        return None
    report = runs[0] / "report.md"
    return {"run": runs[0].name, "folder": str(runs[0]), "report": str(report) if report.exists() else None}


def program_status(program: str, now: float) -> dict:
    st = load_state(program)
    facts = program_facts(program)
    timing = pass_timing(st, facts, now)
    return {"program": program, "name": facts.get("name"), "status": facts.get("status"), "kind": facts.get("kind"),
            "timing": timing, "skip": st.get("skip"), "reminders": st.get("reminders"),
            "last_done": st.get("last_done"), "error": facts.get("error")}


def render_status(row: dict, now: float) -> list[str]:
    t, last = row["timing"], row["timing"].get("last") or {}
    when = {"due": lambda: f"DUE since {_iso(t['due_at'])} ({_span(now - t['due_at'])} ago)",
            "later": lambda: f"next due {_iso(t['due_at'])} (in {_span(t['due_at'] - now)})",
            "running": lambda: f"RUNNING · {t['running']}", "skipped": lambda: "skipped",
            "none": lambda: "no further pass", "unknown": lambda: "unknown"}[t["state"]]()
    out = [f"{row['program']} · {(_title(row.get('name') or '') or '—')[:70]} · {row.get('kind') or '?'} · "
           f"{row.get('status') or '?'} · {when}",
           f"   why: {t['why']}",
           "   last pass: " + (f"{last.get('session') or '—'} started {_iso(last.get('started')) or '—'}"
                               f" · ended {_iso(last.get('ended')) or '—'}" + (f" · hot list {last['hot_list']}"
                                                                             if last.get("hot_list") else "")
                               + (" (from Program Core: no state file)" if last.get("source") == "program core" else "")
                               if last else "none")]
    rem = row.get("reminders") or {}
    if rem.get("sent"):
        out.append(f"   reminders this period: {len(rem['sent'])} (last {_iso(rem['sent'][-1])})"
                   + (f" · inbox told {_iso(rem['inbox'])}" if rem.get("inbox") else ""))
    if row.get("error"):
        out.append(f"   ⚠️ Program Core unreadable: {row['error']}")
    return out


# @beacon[
#   id=oc-optimizer@cmd_status,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer status ["[ap:ROOT]"] [--json]: for one program, or every program Program Core reads as running plus every program with a state file: its last pass (the state file's, else its newest ANALYST.wallclock session), when the next is due (pass_timing), any skip, reminders sent and a running pass; then the fleet once-over's newest run and report. Writes nothing.,
# ]
def cmd_status(program: str | None, as_json: bool = False) -> int:
    now = _now()
    if program:
        programs, why = [program], None
    else:
        running, why = running_programs()
        stored = [json.loads(p.read_text(encoding="utf-8")).get("program") for p in PROGRAMS.glob("*.json")
                  if p.is_file()] if PROGRAMS.is_dir() else []
        programs = list(dict.fromkeys([*running, *(s for s in stored if s)]))
    rows = [program_status(p, now) for p in programs]
    fleet = fleet_newest()
    if as_json:
        print(json.dumps({"at": _iso(now), "programs": rows, "fleet": fleet, "unread": why}, ensure_ascii=False))
        return 0
    print(f"🏎️ Wall-clock optimizer status · {_iso(now)}" + (f" · ⚠️ running programs unread: {why}" if why else ""))
    for row in rows:
        print("\n".join(render_status(row, now)))
    if not rows:
        print("   no running program and no state file")
    print("Fleet once-over: " + (f"newest {fleet['run']} · report {fleet['report'] or 'not written'}" if fleet
                                 else "none yet"))
    return 0


def _since_default(program: str) -> int | None:
    """The digest's default --since: the last pass's start in the state file, else None (the first worker's)."""
    at = (load_state(program).get("last_start") or {}).get("at")
    return int(at * 1000) if at else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh optimizer", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("start", help="start a wall-clock optimizer pass: digest, seat, socket, --no-wait start, "
                                     "and the background wait to collect it (exit 2 a pass runs, 3 no rung open)")
    s.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    s.add_argument("--note-file", help="what only the Conductor knows (what comes next, a suspicion), passed verbatim "
                                       "into the prompt; - reads stdin")
    s.add_argument("--agent", help="another frontier seat (a quick-* agent), as a StageConfiguration "
                                   "wallclock_optimizer row or a Brief line names it")
    s.add_argument("--dry-run", action="store_true", help="read and choose only: print the seat, socket and prompt")
    dn = sub.add_parser("done", help="the pass's last act: when it ended and when the next is due")
    dn.add_argument("program")
    dn.add_argument("--hot-list", required=True, help='the program\'s 🏎️ Wall-clock hot list, "[ap:H]"')
    dn.add_argument("--next", required=True, help="1h–12h (3h, 2h30m), or none when nothing more can be gained")
    dn.add_argument("--why-file", help="why (required with --next none); - reads stdin")
    sk = sub.add_parser("skip", help="the Conductor's recorded exception: no pass (and no doorbell) until then")
    sk.add_argument("program")
    sk.add_argument("--until", help="a UTC time (2026-12-05T03:00Z), a duration (4h), or done")
    sk.add_argument("--why-file", help="the reason, also one line of your next DECISION; - reads stdin")
    sk.add_argument("--clear", action="store_true", help="remove the skip")
    st = sub.add_parser("status", help="each program's last pass, next due, skip and reminders; the fleet's newest run")
    st.add_argument("program", nargs="?")
    st.add_argument("--json", action="store_true")
    d = sub.add_parser("digest", help="build the one-file digest a wall-clock optimizer pass reads first")
    d.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    d.add_argument("--since", help="ISO timestamp: steps whose request started at or after it (default: the last "
                                   "pass's start, else the first worker's)")
    d.add_argument("--until", help="ISO timestamp: steps whose request started before it")
    d.add_argument("--out", help="write digest.md/digest.json into this folder instead of the state folder")
    d.add_argument("--json", action="store_true", help="print the digest's JSON instead of its path")
    d.add_argument("--no-cache", action="store_true", help="read every message again (telemetry's cache untouched)")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.verb == "start":
        return cmd_start(_handle(args.program), agent=args.agent, note=_read_text(args.note_file), dry_run=args.dry_run)
    if args.verb == "done":
        return cmd_done(_handle(args.program), args.hot_list, args.next, _read_text(args.why_file))
    if args.verb == "skip":
        return cmd_skip(_handle(args.program), args.until, _read_text(args.why_file), args.clear)
    if args.verb == "status":
        return cmd_status(_handle(args.program) if args.program else None, args.json)
    import oc_telemetry as T
    try:
        since = T.iso_to_ms(args.since) if args.since else _since_default(_handle(args.program))
        until = T.iso_to_ms(args.until) if args.until else None
    except (ValueError, OverflowError):
        ap.error("--since/--until must be ISO timestamps (e.g. 2026-12-03T16:45:00Z)")
    if since is not None and until is not None and until <= since:
        ap.error("--until must be after --since")
    path, d = digest(_handle(args.program), since, until, Path(args.out) if args.out else None, not args.no_cache)
    print(json.dumps(d, ensure_ascii=False) if args.json else path)
    return 0 if d["sessions"] else 1


if __name__ == "__main__":
    sys.exit(main())
