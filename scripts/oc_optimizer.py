#!/usr/bin/env python3
"""oc_optimizer.py — the wall-clock optimizer's scripts: the one-file digest a pass reads first.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh optimizer digest "[ap:ROOT]"
    bash …/oc.sh optimizer digest "[ap:ROOT]" --since 2026-12-03T16:45Z --until 2026-12-04T13:40Z [--json] [--out DIR]

The digest (design [ap:G6ZET3] §3; manual [ap:3XGMY1]) is where a program's hours went, in one file, built by script so
the frontier pass reads instead of gathers: the critical path (when no primary worker was working, and what else ran
then), per-session time with the model time spent on test and fixture work (oc_telemetry.test_side_of), test runs,
transitions between primary workers, single-tool round trips, and what several sessions read or ran again. Every number
is a proxy from tool inputs and clocks, said so on the page. Read-only: it writes only its own folder,
~/.local/state/opencode-companion/optimizer/‹program›/‹stamp›/ (digest.md, digest.json), the newest few kept.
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
#   comment=oc.sh optimizer digest "[ap:ROOT]" [--since/--until ISO] [--out DIR] [--json]: runs oc_telemetry over every session of the program (both backends, helpers included) with each step's calls kept, reads Program Core's live account, and writes digest.md + digest.json into ~/.local/state/opencode-companion/optimizer/‹core›/‹stamp›/ (the newest KEEP_DIGESTS kept), printing the path. Read-only otherwise.,
# ]
def digest(program: str, since: int | None = None, until: int | None = None, out: Path | None = None,
           use_cache: bool = True) -> tuple[Path, dict]:
    import oc_telemetry as T
    inv = T.Inventory()
    targets = T.phase_program_targets(inv, program)
    parents = {t["sid"]: t.get("parent") for t in targets}
    res = T.phase_run(inv, targets, use_cache, since, until, calls=True)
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh optimizer", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    d = sub.add_parser("digest", help="build the one-file digest a wall-clock optimizer pass reads first")
    d.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    d.add_argument("--since", help="ISO timestamp: steps whose request started at or after it")
    d.add_argument("--until", help="ISO timestamp: steps whose request started before it")
    d.add_argument("--out", help="write digest.md/digest.json into this folder instead of the state folder")
    d.add_argument("--json", action="store_true", help="print the digest's JSON instead of its path")
    d.add_argument("--no-cache", action="store_true", help="read every message again (telemetry's cache untouched)")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import oc_telemetry as T
    try:
        since = T.iso_to_ms(args.since) if args.since else None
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
