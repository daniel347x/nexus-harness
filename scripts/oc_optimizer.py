#!/usr/bin/env python3
"""oc_optimizer.py — the wall-clock optimizer's scripts: the digest, and the pass's start, end, skip and status.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh optimizer start "[ap:ROOT]" [--mode clock|tower|veto] [--note-file F] [--agent A] [--dry-run]
    bash …/oc.sh optimizer resume "[ap:ROOT]" --session ID --mode tower|veto [--note-file F] [--dry-run]
    bash …/oc.sh optimizer done "[ap:ROOT]" --hot-list "[ap:H]" --next 3h|none [--why-file F]
    bash …/oc.sh optimizer skip "[ap:ROOT]" --until 2026-12-05T03:00Z|4h|done --why-file F   ·   --clear
    bash …/oc.sh optimizer release "[ap:ROOT]" --session ID --why-file F
    bash …/oc.sh optimizer status ["[ap:ROOT]"] [--json]
    bash …/oc.sh optimizer digest "[ap:ROOT]" [--since 2026-12-03T16:45Z] [--until 2026-12-04T13:40Z] [--json] [--out DIR]
    bash …/oc.sh optimizer backfill-state [--dry-run | --apply]
    bash …/oc.sh optimizer sweep [--dry-run] · fleet [--dry-run] · install [--dry-run]

The wall-clock optimizer (design [ap:G6ZET3], [ap:MYMMK5]; manual [ap:3XGMY1]) is a frontier seat the Conductor starts
in two modes: `clock` (default, every few hours to find any way the program could finish sooner) and `tower` (control
tower outside the program clearing mapped-source specifications in one combined flight by default, or optional takeoff
and landing). `start` is the one command: in
clock mode it refuses while a pass runs (exit 2), builds the digest, picks the seat from the `wallclock_optimizers`
ladder (exit 3 when no rung is open), writes the socket and its prompt, starts the seat --no-wait and prints the
background wait. With `--mode tower` it uses the same frontier ladder and the distinct `ANALYST.tower` birth row,
builds no digest, writes a Tower clearance prompt, leaves clock-mode pass state (`last_start`, `last_done`, `skip`,
`reminders`) and the hot list untouched, and never asks the Tower to call `done` (its session is recorded under
`tower_history` so the single clock-pass projection keeps clock cadence isolated). The same command starts the
side-channel veto seat (`--mode veto`, its page [ap:QBVKQP]): one frontier seat that rules `pass` or `fail` on one
specification draft or remediation revision, named in its note, on side channels, inferred state, brittle made-up
algorithms and features cut instead of supported on first-class facts alone (each `fail` names the feature it touches
and the route that keeps it); its seat is the `side_channel_veto` ladder (built in: Neon xhigh, then Opus 5.5 xhigh, never cheaper),
its birth row `ANALYST.veto`, and it writes no optimizer state. `resume` continues a Tower flight or a veto seat warm
on a new socket composed exactly as a start's (so the architecture paragraph and the `SkyView:` line come from this
module, never from a Conductor's copy), through `oc_seat.sh resume`. Clock passes end with `done`, which
records what the pass assessed; `skip` is the Conductor's recorded exception; `release` is the operator's word that a
pass which cannot settle holds its slot no longer; `status` says what is due where. `sweep` is the
oc-optimizer.timer's doorbell (every 30 minutes, installed by `install` on the Manager's or the Desk's word): it reminds
an overdue program's Conductor, tells the inbox after two unanswered reminders, and starts `fleet`, the once-over across
programs, every six hours while two or more programs run. It starts nothing inside a program.

Program facts and passes are Room's alone (`Room.program(P)`): the accepted `work_facts`, the single `clock_passes`
projection (Tower flights excluded there, never reclassified here) and the SQLite `allocator`. No private Meta read and
no ConductorState/YAML allocator scan remains. The pass state is one `wallclock-state/2` JSON per program in
…/optimizer/programs/‹core›.json, every write through `mutate_state` under an exclusive per-program flock; a legacy
`wallclock-state/1` file reads until its next write upgrades it. `backfill-state` seeds a missing file once from Room's
clock passes and the program's `🏎️ Wall-clock hot list` header, typed (`next_check: none` becomes `next=None,
none=True`, never the string "none"). After `done`, cadence is API-driven: due = the earliest accepted work unit the
pass did not assess + 2 h; no uncovered work is `none` until new work re-arms it.

The digest (§3) is where a program's hours went, in one file, built by script so the frontier pass reads instead of
gathers: the critical path (when no primary worker was working, and what else ran then), per-session time with the
model time spent on test and fixture work (oc_telemetry.test_side_of), test runs, transitions between primary workers,
single-tool round trips, and what several sessions read or ran again. Every number is a proxy from tool inputs and
clocks, said so on the page. It writes only ~/.local/state/opencode-companion/optimizer/‹program›/‹stamp›/ (digest.md,
digest.json), the newest few kept.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from published_source import latest_published_root, stable_entry  # noqa: E402 — after the path line above

STATE = Path(os.environ.get("OC_OPTIMIZER_DIR") or Path.home() / ".local/state/opencode-companion/optimizer")
LAUNCHER = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
KEEP_DIGESTS = 6                      # per program; older digest folders are pruned at each build
GAP_MS = 10 * 60 * 1000               # a primary-idle interval shorter than this is ordinary turn-taking
REPEAT_SESSIONS = 3                   # read or run by at least this many sessions = worth preparing once
# A program's primary sockets: a leg's or unit's RESULT socket (the Toolkit tags each one #prog-result; a quick
# program's root, where its first leg reports, carries the tag too), classified from the current Workflowy cache
# title and tags when resolved (falling back to telemetry's socket_title), never a SUPPORT socket.
PRIMARY_RULE = ("Primary = no parent seat, and the typed assignment_purpose decides: an implementation is primary; "
                "support, audit, spec, conductor, manager, helper, housekeeping and experiment are support; a research, "
                "prose or unclassified session is primary only on a leg or unit RESULT socket (current Workflowy cache "
                "`#prog-result`, else telemetry fallback). A title word never decides.")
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


def _socket_key(handle) -> str | None:
    """Canonical lookup key for a socket handle: [ap:CORE], full lowercase UUID, or 8-hex prefix."""
    from anchor_ids import canonical_ap
    raw = str(handle or "").strip().strip("`'\"")
    if not raw:
        return None
    if re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F-]+)?", raw):
        return raw.lower()
    return canonical_ap(raw) or raw


def _socket_title(session: dict, sockets: dict[str, str] | None = None) -> str:
    """Current Workflowy socket title and tags when resolved in `sockets`, else telemetry's `socket_title` fallback."""
    if sockets:
        from anchor_ids import own_ap
        handle = session.get("socket") or own_ap(
            re.sub(r"^\[name:[^\]]*\]\s*", "", str(session.get("socket_title") or "")))
        if handle:
            raw = str(handle).strip()
            if raw in sockets:
                return str(sockets[raw] or "")
            key = _socket_key(raw)
            if key:
                if key in sockets:
                    return str(sockets[key] or "")
                if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]+", key) and key[:8] in sockets:
                    return str(sockets[key[:8]] or "")
                matches = []
                for k, v in sockets.items():
                    norm = _socket_key(k)
                    if norm == key or (
                        norm and len(key) == 8 and re.fullmatch(r"[0-9a-f]{8}", key) and norm.startswith(key + "-")
                    ):
                        matches.append(str(v or ""))
                if len(matches) == 1:
                    return matches[0]
    return str(session.get("socket_title") or "")


def _socket_parts(title: str) -> tuple[str, set[str]]:
    """Split a socket title line into (plain heading without [name:]/[ap:]/trailing tags, lowercased trailing tags)."""
    import html
    from anchor_ids import leading_ap
    text = html.unescape(str(title or "")).strip()
    text = re.sub(r"^\[name:[^\]]*\]\s*", "", text)
    if match := leading_ap(text):
        text = text[match.end():].strip()
    tokens = text.split()
    tags: set[str] = set()
    while tokens and re.fullmatch(r"#[\w-]+", tokens[-1]):
        tags.add(tokens.pop()[1:].lower())
    return " ".join(tokens), tags


def primary_socket(session: dict, sockets: dict[str, str] | None = None) -> bool:
    """Whether the session's own socket is a leg or unit RESULT socket: `#prog-result`, never `#prog-recon`, read from
    the current Workflowy cache title and tags in `sockets` when resolved (never trusting a missing or stale telemetry
    `socket_title`), else from telemetry's `socket_title`. Support is decided by assignment_purpose, never a title."""
    heading, tags = _socket_parts(_socket_title(session, sockets))
    has_result = any(t in ("prog-result", "prog-result--expand") for t in tags)
    has_recon = any(t == "prog-recon" or t.startswith("prog-recon--") for t in tags)
    return has_result and not has_recon


SUPPORT_PURPOSES = ("support", "audit", "spec", "conductor", "manager", "helper", "housekeeping", "experiment")


# @beacon[
#   id=oc-optimizer@primary_reason,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Decides a primary worker from what the session IS, never by elimination or a title word (zero SUPPORT-title scraping): no parent seat; the typed assignment purpose (the session's own projected column, else H04 oc_stamp's codebook row) decides — implementation is primary, support/audit/spec/conductor/manager/helper/housekeeping/experiment are support, and research/prose/None are primary only on a leg or unit RESULT socket (current Workflowy cache #prog-result, not #prog-recon, else telemetry fallback). → (primary, why); a session carrying the typed purpose names it in the why, a row-derived one keeps the row's wording.,
# ]
def primary_reason(session: dict, parent: str | None, sockets: dict[str, str] | None = None) -> tuple[bool, str]:
    """(primary, why) for one digest session: its typed assignment_purpose (or H04's row), never its title words."""
    if parent:
        return False, "helper (has a parent seat)"
    typed = "assignment_purpose" in session
    purpose = session.get("assignment_purpose") if typed else None
    if typed:
        name = f"assignment_purpose {purpose or 'none'}"
        if purpose == "implementation":
            return True, "assignment_purpose implementation"
        if purpose in SUPPORT_PURPOSES:
            return False, f"assignment_purpose {purpose}"
        if primary_socket(session, sockets):
            return True, f"{name} on a leg or unit RESULT socket"
        return False, f"{name}, not on a leg or unit RESULT socket"
    from engine.meta.rules import role_reading
    role = session.get("role")
    row, derived = role_reading(session.get("row"), None if role in (None, "", "UNKNOWN") else role)
    seen = f"{row}{' (from its role words)' if derived and row != 'unknown' else ''}"
    from oc_stamp import get_row
    code = get_row(row)
    purpose = code.assignment_purpose if code is not None else None
    if purpose == "implementation":
        return True, f"row {seen}"
    if purpose in SUPPORT_PURPOSES:
        return False, f"support row {seen}"
    if primary_socket(session, sockets):
        return True, f"row {seen} on a leg or unit RESULT socket"
    return False, f"row {seen}, not on a leg or unit RESULT socket"


def is_primary(session: dict, parent: str | None, sockets: dict[str, str] | None = None) -> bool:
    """A line's own worker, decided from what the session is (primary_reason)."""
    return primary_reason(session, parent, sockets)[0]


def _steps(session: dict) -> list[list[int]]:
    return [[r["start"], r["end"]] for r in session.get("step_details") or [] if r.get("wall_ms") is not None]


def critical_path(sessions: list[dict], parents: dict, since: int | None, until: int | None,
                  sockets: dict[str, str] | None = None) -> dict:
    """When no primary worker had a step running: the intervals of at least GAP_MS, each with the other sessions
    that worked inside it (role and active minutes), and the window's minutes split once (no double counting)."""
    primary = [s for s in sessions if is_primary(s, parents.get(s["sid"]), sockets)]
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
                if hi > lo:   # by role word, else by its codebook row (a report writer reads RESEARCH.explain)
                    role = s.get("role") if s.get("role") not in (None, "", "UNKNOWN") else s.get("row")
                    others[role or "UNKNOWN"] += hi - lo
        gaps.append({"start": a, "end": b, "ms": b - a,
                     "others": {k: v for k, v in sorted(others.items(), key=lambda kv: -kv[1])}})
    busy_ms = sum(min(b, end) - max(a, start) for a, b in busy if min(b, end) > max(a, start))
    return {"primary_sessions": [s["sid"] for s in primary], "start": start, "end": end, "elapsed_ms": end - start,
            "primary_busy_ms": busy_ms, "idle_ms": sum(g["ms"] for g in gaps), "gaps": gaps}


def transitions(sessions: list[dict], parents: dict, sockets: dict[str, str] | None = None) -> list[dict]:
    """Primary worker to primary worker (a hand-over or a landing): into each primary's first step from the primary
    that finished last before it, and only when no earlier primary was still working then (a parallel line that
    keeps running hands nothing over, so two lines never pair across each other)."""
    spans = sorted((min(a for a, _b in st), max(b for _a, b in st), s["sid"])
                   for s in sessions if is_primary(s, parents.get(s["sid"]), sockets) and (st := _steps(s)))
    out = []
    for n, (start, _end, sid) in enumerate(spans):
        before = spans[:n]
        if before and all(b < start for _a, b, _s in before):
            prev = max(before, key=lambda p: p[1])
            out.append({"from": prev[2], "to": sid, "start": prev[1], "end": start, "ms": start - prev[1]})
    return out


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


def session_rows(sessions: list[dict], parents: dict, sockets: dict[str, str] | None = None) -> list[dict]:
    rows = []
    for s in sessions:
        side = s.get("test_side") or {}
        calls = s.get("step_calls") or []
        tooled = [c for c in calls if c]
        primary, why = primary_reason(s, parents.get(s["sid"]), sockets)
        rows.append({"sid": s["sid"], "role": s.get("role"), "row": s.get("row"), "backend": s.get("backend"),
                     "primary": primary, "primary_by": why,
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
#   comment=The wall-clock optimizer's one file: from oc_telemetry.phase_run(calls=True) over the program's sessions (every role, helpers included, all three backends: OpenCode, Claude and Neon/Antigravity), the critical path (primary-idle intervals ≥10 min and what else ran then; primary decided by primary_reason from each session's row and current Workflowy cache socket title/tags with telemetry fallback), transitions between primary workers, per-session time with test-side model minutes, single-tool round trips and why each is or is not primary, test runs, and reads/commands repeated across sessions. Pure over its inputs; Program Core's live account and current socket titles are passed in.,
# ]
def build_digest(res: dict, program: str, since: int | None, until: int | None, parents: dict,
                 meta_text: str = "", sockets: dict[str, str] | None = None) -> dict:
    sessions = res.get("sessions") or []
    path = critical_path(sessions, parents, since, until, sockets)
    primary = [s for s in sessions if is_primary(s, parents.get(s["sid"]), sockets)]
    side = defaultdict(int)
    for s in primary:
        for k, v in (s.get("test_side") or {}).items():
            side[k] += v
    total = res.get("total") or {}
    return {"schema": "wallclock-digest/1", "program": program, "generated_at": int(time.time() * 1000),
            "window": {"since": path.get("start"), "until": path.get("end")},
            "critical_path": path, "transitions": transitions(sessions, parents, sockets),
            "primary_test_side": dict(side), "total_test_side": total.get("test_side") or {},
            "tests": {"foreground_tool_min": _min((total.get("tool_execution") or {}).get("tests")),
                      "background": total.get("background_tests") and {
                          k: total["background_tests"].get(k) for k in ("matched", "unmatched")}
                      | {"elapsed_min": _min(total["background_tests"].get("elapsed_ms"))}},
            "sessions": session_rows(sessions, parents, sockets), "repetition": repetition(sessions),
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
              "", "## Sessions (primary first)", PRIMARY_RULE,
              "| session | role · row | primary (why) | wall | active | test-side | mixed | product | single-tool steps | title |",
              "|---|---|---|---:|---:|---:|---:|---:|---:|---|"]
    for r in d["sessions"]:
        single = "" if r["single_tool_share"] is None else f"{int(100 * r['single_tool_share'])}%"
        why = str(r.get("primary_by") or "").replace("|", "/")
        primary_mark = f"yes · {why}" if r["primary"] else why
        title = r["title"].replace("|", "/")
        role = f"{r['role']} · {r['row']}" if r.get("row") else str(r["role"])
        lines.append(f"| {r['sid']} | {role} | {primary_mark} | {r['wall_min']} | {r['active_min']} | "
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


async def _cached_socket_titles(program: str) -> dict[str, str]:
    """One cache-only headings inventory of `program`'s subtree → {handle: current name with tags}."""
    from anchor_ids import own_ap
    from oc_common import WorkflowyHTTP, note_json
    async with WorkflowyHTTP() as wf:
        txt = await wf.call("glimpse", "run", {
            "root_handle": program, "recursive": True, "descend_policy": "all",
            "allow_anchor_dock": True, "headings_only": True, "include_rows": True,
        })
    j = note_json(txt)
    if not j or j.get("error") or j.get("success") is False or not isinstance(j.get("rows"), list):
        raise RuntimeError(f"cache subtree inventory of {program} failed: {str(txt)[:200]}")
    short_counts: dict[str, int] = defaultdict(int)
    for row in j["rows"]:
        uuid = str(row.get("uuid") or "").strip().lower()
        if len(uuid) >= 8:
            short_counts[uuid[:8]] += 1
    names: dict[str, str] = {}
    for row in j["rows"]:
        name = str(row.get("name") or "")
        if not name:
            continue
        uuid = str(row.get("uuid") or "").strip().lower()
        if uuid:
            names[uuid] = name
            if len(uuid) >= 8 and short_counts[uuid[:8]] == 1:
                names[uuid[:8]] = name
        ap = own_ap(name)
        if ap:
            names[ap] = name
    return names


def socket_titles(program: str) -> dict[str, str]:
    """Current Workflowy cache titles/tags under `program` in one bounded read, or {} when unreadable."""
    from oc_common import run_bounded
    try:
        return run_bounded(lambda: _cached_socket_titles(program), WORKFLOWY_READ_S)
    except Exception:  # noqa: BLE001 — unreadable cache falls back to telemetry's socket_title per row
        return {}


# @beacon[
#   id=oc-optimizer@digest,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer digest "[ap:ROOT]" [--since/--until ISO] [--out DIR] [--json]: runs oc_telemetry over every session of the program (OpenCode, Claude and Neon/Antigravity, helpers included) with each step's calls kept, reads the optimizer's own earlier passes as support (their launch stamp row ANALYST.wallclock, never a primary worker), reads the program's current Workflowy socket titles/tags once from cache (falling back to telemetry's socket_title when unreadable) plus Program Core's live account, and writes digest.md + digest.json into ~/.local/state/opencode-companion/optimizer/‹core›/‹stamp›/ (the newest KEEP_DIGESTS kept), printing the path. --since defaults (on the command line) to the last pass's start in the state file. Read-only otherwise.,
# ]
def digest(program: str, since: int | None = None, until: int | None = None, out: Path | None = None,
           use_cache: bool = True) -> tuple[Path, dict]:
    import oc_telemetry as T
    inv = T.Inventory()
    targets = T.phase_program_targets(inv, program)
    parents = {t["sid"]: t.get("parent") for t in targets}
    res = T.phase_run(inv, targets, use_cache, since, until, calls=True)
    by_sid = {t["sid"]: t for t in targets}
    sessions = res.get("sessions") or []
    for s in sessions:                             # the engine's title words do not know this role yet
        if s.get("role") in (None, "UNKNOWN") and is_pass_session(s, by_sid.get(s["sid"])):
            s["role"] = "WALL-CLOCK OPTIMIZER"
    sockets = socket_titles(program) if any(s.get("socket") or s.get("socket_title") for s in sessions) else {}
    d = build_digest(res, program, since, until, parents, _meta_now(program), sockets=sockets)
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

PROGRAMS = STATE / "programs"         # one wallclock-state/2 JSON per program: its last pass, its assessed work, skips
FLEET_DIR = STATE / "fleet"           # the once-over's run folders, FO-‹stamp›/
ROW = "ANALYST.wallclock"             # the clock pass's stamp row (oc_stamp.ROWS): the one clock-pass projection reads it
TOWER_ROW = "ANALYST.tower"           # the Tower's own birth row: never a clock pass, never a due anchor
STATE_SCHEMA = "wallclock-state/2"    # the pass state this module writes
LEGACY_SCHEMA = "wallclock-state/1"   # read in place until the next write upgrades it
HISTORY_CAP = 20                      # clock-pass starts kept in `history`, and Tower session IDs in `tower_history`
HOT_SCHEMA = "wallclock-hotlist/1"    # the 🏎️ Wall-clock hot list's YAML header schema (backfill's one source)
LADDER = "wallclock_optimizers"       # the seat ladders page's ladder for this role ([ap:UM3CSW])
DEFAULT_LADDER = {"preferred": ["sol61-xhigh", "opus55-xhigh"], "acceptable": ["sol61-max", "opus55-max"],
                  "last_resort": ["neon-xhigh"]}  # design §4 + Neon (Dan, 2026-12-11), used only when the page has no such ladder
TIERS = ("preferred", "acceptable", "last_resort")
MODES = ("clock", "tower", "veto")
MANUAL = "[ap:3XGMY1]"
VETO_ROW = "ANALYST.veto"             # the side-channel veto seat's own birth row: never a clock pass, never a Tower
VETO_LADDER = "side_channel_veto"     # its seat ladder on the ladders page, when the page names one
DEFAULT_VETO_LADDER = {"preferred": ["neon-xhigh"], "acceptable": ["opus55-xhigh"],
                       "last_resort": []}  # Neon at xhigh (Dan, 2026-12-13), else Opus at xhigh, never cheaper
VETO_PAGE = "[ap:QBVKQP]"             # 🛑 SIDE-CHANNEL VETO: the seat's page, which its short prompt points at
FIRST_PASS_AFTER_S = 2 * 3600         # a program's first pass is due once it has run this long
NO_DONE_NEXT_S = 2 * 3600             # a pass that ended without `done` (its seat died): the next is due this long after
NEXT_RANGE_S = (3600, 12 * 3600)      # `done --next` takes 1h–12h, or none
LIVE_PASS_STATES = ("starting", "open")   # clock_passes.passes[].state is the session lifecycle state
BAND_RANK = {"cold": 0, "on line": 1, "unknown": 2, "hot": 3}
META_READ_S = 60                      # Program Core's index read, bounded
WORKFLOWY_READ_S = 60                 # the root, its children, Working notes and the StageConfiguration, bounded
SEAT_START_S = 600                    # oc_seat.sh quick --no-wait returns once the seat has its first message
SEAT_SCRIPT = stable_entry("scripts/oc_seat.sh", origin=__file__)
WORKING_NOTES = re.compile(r"^\s*(?:\[ap:[A-Z0-9]+\]\s*)?📁\s*Working notes\b")
HOT_LIST = re.compile(r"^\s*(?:\[ap:[A-Z0-9]+\]\s*)?(?:🏎️?\s*Wall-clock hot list|🔥\s*Test hot list)\b", re.I)
AP_IN = re.compile(r"\[ap:([A-Z0-9]{6})\]")
SID = re.compile(r"\b(ses_[0-9A-Za-z]{10,40}|(?:cc|agy)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b")


def is_pass_session(session: dict, target: dict | None = None) -> bool:
    """A session that is one of the optimizer's own: its typed launch row is ANALYST.wallclock (a clock pass) or
    ANALYST.tower (a Tower flight); both are support in the digest, and only the first is in `clock_passes`."""
    import oc_stamp
    for source in (session, target, (session or {}).get("record") if isinstance(session, dict) else None,
                   (target or {}).get("record") if isinstance(target, dict) else None):
        if not isinstance(source, dict):
            continue
        if source.get("row") in (ROW, TOWER_ROW):
            return True
        if (oc_stamp.read_launch_stamp(source) or {}).get("row") in (ROW, TOWER_ROW):
            return True
    return False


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


def _core(program: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", str(program or "").replace("[ap:", "")) or "program"


def state_file(program: str) -> Path:
    return PROGRAMS / f"{_core(program)}.json"


def lock_file(program: str) -> Path:
    """The per-program state lock `mutate_state` holds (never the state file itself)."""
    return PROGRAMS / f"{_core(program)}.lock"


def _number(value) -> float | None:
    """A stored epoch as a float, else None: never a string, a bool or a NaN handed to timestamp math."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _text(value) -> str | None:
    text = value.strip() if isinstance(value, str) else ""
    return text or None


def _start_state(start) -> dict | None:
    """One clock-pass start as `wallclock-state/2` keeps it (a legacy /1 entry reads the same)."""
    if not isinstance(start, dict) or not _text(start.get("session")):
        return None
    ids = start.get("assessed_work_ids")
    return {"at": _number(start.get("at")), "session": _text(start.get("session")),
            "socket": _text(start.get("socket")), "agent": _text(start.get("agent")),
            "digest": _text(start.get("digest")), "mode": "clock",
            "assessed_work_ids": [str(x) for x in ids] if isinstance(ids, list) else None,
            "assessed_coverage": "complete" if start.get("assessed_coverage") == "complete" else "unknown"}


def _done_state(done) -> dict | None:
    """One finished pass as `wallclock-state/2` keeps it. A legacy /1 string `next` is normalized here, never compared:
    a case-insensitive "none" reads none=True with next=None; any other non-numeric value reads next=None. `next` is
    always a float or None, so no string ever reaches timestamp math."""
    if not isinstance(done, dict) or not any(k in done for k in ("at", "session", "hot_list", "next", "none")):
        return None
    raw_next, next_at = done.get("next"), _number(done.get("next"))
    none = done.get("none") is True or (isinstance(raw_next, str) and raw_next.strip().casefold() == "none")
    if none:
        next_at = None   # Suppressed none wins over any stale numeric next in a legacy record.
    ids = done.get("assessed_work_ids")
    return {"at": _number(done.get("at")), "session": _text(done.get("session")),
            "next": next_at, "none": none, "why": _text(done.get("why")),
            "hot_list": _text(done.get("hot_list")),
            "assessed_work_ids": [str(x) for x in ids] if isinstance(ids, list) else None,
            "assessed_coverage": "complete" if done.get("assessed_coverage") == "complete" else "unknown"}


def _tower_id(entry) -> str | None:
    """One `tower_history` entry: /2 keeps bare session IDs; a legacy /1 dict ({at, session, socket, agent}) reads."""
    return _text(entry.get("session")) if isinstance(entry, dict) else _text(entry)


def normalize_state(program: str, st: dict) -> dict:
    """One state file as `wallclock-state/2`, upgrading any legacy /1 shape in memory before it is written."""
    st = st if isinstance(st, dict) else {}
    starts = [s for s in (_start_state(x) for x in st.get("history") or ()) if s]
    releases = {}
    for sid, record in (st.get("releases") or {}).items() if isinstance(st.get("releases"), dict) else ():
        if isinstance(record, dict):
            releases[str(sid)] = {"at": _number(record.get("at")), "why": _text(record.get("why")) or "",
                                  "read": bool(record.get("read"))}
    towers = list(dict.fromkeys(t for t in (_tower_id(x) for x in st.get("tower_history") or ()) if t))
    skip = st.get("skip") if isinstance(st.get("skip"), dict) else None
    if skip:
        skip = {"at": _number(skip.get("at")), "until": _number(skip.get("until")),
                "until_done": skip.get("until_done") is True, "why": _text(skip.get("why")),
                "session": _text(skip.get("session"))}
    reminders = st.get("reminders") if isinstance(st.get("reminders"), dict) else {}
    return {"schema": STATE_SCHEMA, "program": program, "updated": _now(),
            "last_start": _start_state(st.get("last_start")), "last_done": _done_state(st.get("last_done")),
            "history": starts[:HISTORY_CAP], "tower_history": towers[:HISTORY_CAP],
            "skip": skip, "releases": releases, "reminders": reminders}


def load_state(program: str) -> dict:
    """The program's stored state exactly as written (a legacy /1 file reads as it is; every writer normalizes)."""
    try:
        st = json.loads(state_file(program).read_text(encoding="utf-8"))
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(path: Path, st: dict) -> None:
    """Write one state file whole, through a temporary file beside it (never half written)."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save_state(program: str, st: dict) -> Path:
    """Seed one normalized `wallclock-state/2` file through the same locked writer (tests and one-shot writers; every
    command uses `mutate_state`). The current file's contents are replaced, never merged."""
    mutate_state(program, lambda _current: dict(st))
    return state_file(program)


# @beacon[
#   id=oc-optimizer@mutate_state,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=The one serialized pass-state writer: fn(state) under an exclusive fcntl.flock on PROGRAMS/‹core›.lock, then one atomic os.replace of wallclock-state/2. fn returns the state to write or None to decline. Two passes can never lose one another's update; legacy /1 is normalized in the same write.,
# ]
def mutate_state(program: str, fn):
    """Run `fn(state)` under the per-program flock and write the state it returns (normalized /2), or write nothing
    when it returns None. Returns the written state, else None. Every state writer uses this."""
    import fcntl
    path = state_file(program)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_file(program), "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            out = fn(load_state(program))
            if out is None:
                return None
            written = normalize_state(program, out)
            _write_state(path, written)
            return written
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


FINISHED = ("done", "halted", "sealed")   # a program's own record says it has stopped: never rung, never counted


# @beacon[
#   id=oc-optimizer@declared_status,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Read declared status through the sole program_status rule with turn_live=False and open_legs=False, retaining Room's paused answer and authored lifecycle/card/quick records. Leftover live sessions never hide terminal declarations; unread records remain None.,
# ]
def declared_status(facts: dict) -> str | None:
    """The program's own record's status from Room's data (lifecycle + records), its sessions' liveness aside →
    sealed · paused · done · halted · running · UNKNOWN; None while the root is unread. No Meta read and no YAML."""
    if facts.get("status") == "paused" or facts.get("paused"):
        return "paused"
    records = facts.get("records") if isinstance(facts.get("records"), dict) else None
    lifecycle = facts.get("lifecycle") if isinstance(facts.get("lifecycle"), dict) else None
    if records is None and not (lifecycle or {}).get("sealed"):
        return None
    from engine.meta import rules
    records = records or {}
    quick = records.get("quick") if isinstance(records.get("quick"), dict) else {}
    return rules.program_status(lifecycle, turn_live=False, open_legs=False,
                                card=records.get("card"), quick_state=quick.get("state"))


def finished_reason(facts: dict) -> str | None:
    """Why the program is finished by its own record (done, halted or sealed), even while Program Core reads it running
    from leftover sessions; None when it is not, or its record is unread or says nothing (today's reading stands)."""
    status, declared = facts.get("status"), facts.get("declared")
    if status in FINISHED:
        return f"finished: status {status}"
    if declared in FINISHED:
        return (f"finished: its own record says {declared} (the seal, its card's current Result or quick_state), "
                f"though Program Core reads it {status or 'unknown'} from its sessions")
    return None


def pass_sessions(st: dict) -> list[str]:
    """The pass sessions this program's state file recorded (its last start, then its start history), newest first:
    start's own record of what it started, whatever role Program Core gives those sessions."""
    starts = [st.get("last_start") or {}, *(st.get("history") or [])]
    return list(dict.fromkeys(s.get("session") for s in starts if isinstance(s, dict) and s.get("session")))


def _room_program(program: str) -> dict:
    """Room.program(P)'s nine-key envelope, opened strictly through Room's read-only store: no Meta object, no YAML."""
    from engine.room import Room
    room = Room.open()
    try:
        return room.program(program, index_only=True)
    finally:
        room.store.close()


def _pass_live(row: dict) -> bool:
    """Whether one projected pass row reads live, by the producer's own rule: lifecycle starting/open and a live card
    phase (`session_card.LIVE_PHASES` is the sole live-phase set)."""
    import session_card
    return row.get("state") in LIVE_PASS_STATES and row.get("phase") in session_card.LIVE_PHASES


def _pass_rows(clock: dict) -> list[dict]:
    """`clock_passes.passes` as the timing code reads them, newest first. The producer already excluded every Tower:
    nothing here reclassifies a session."""
    rows = []
    for p in (clock or {}).get("passes") or ():
        if not isinstance(p, dict) or not p.get("session"):
            continue
        rows.append({"sid": p["session"], "started": _number(p.get("started_at")), "at": _number(p.get("ended_at")),
                     "state": p.get("state"), "phase": p.get("phase"), "socket": p.get("socket"),
                     "mode": p.get("mode") or "clock"})
    rows.sort(key=lambda r: (-(r["started"] or float("-inf")), r["sid"]))
    return rows


# @beacon[
#   id=oc-optimizer@program_facts,
#   slice_labels=opc-optimizer-clock,opc-basic,opc-room-api,
#   kind=ast,
#   comment=One Room.program(P) call, and every fact from it: accepted work_facts, the single clock_passes projection (Tower flights excluded there), the SQLite allocator (None with its reason when unreadable), Room's coverage and the program's own-record status at open_work=False (declared). There is no private Meta read, no state-file pass scan, no native-pass reclassification and no engine-down fallback: an unreadable answer is `error`, never a guess. The conductor projection also carries Room's holder unknown_reason.,
# ]
def program_facts(program: str) -> dict:
    """Room.program(P) once → {handle, kind, name, status, declared, paused, conductor, last_active,
    active_qualifying, work_facts, clock_passes, allocator, allocator_error, coverage, passes, error}. The conductor
    carries Room's holder status/state/phase and unknown_reason; `passes` is the clock projection only."""
    try:
        answer = _room_program(program)
    except Exception as error:
        answer = {"ok": False, "data": None, "coverage": {"store": "silent"}, "stale": [],
                  "error": {"code": "unknown_coverage", "message": str(error)}}
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    work = data.get("work_facts") if isinstance(data.get("work_facts"), dict) else {}
    clock = data.get("clock_passes") if isinstance(data.get("clock_passes"), dict) else {}
    allocator = data.get("allocator") if isinstance(data.get("allocator"), dict) else None
    holder = data.get("holder") if isinstance(data.get("holder"), dict) else None
    error = None
    if isinstance(answer.get("error"), dict):
        error = f"{answer['error'].get('code')}: {answer['error'].get('message')}".strip(": ")
    elif not data:
        error = "Room returned no program data"
    allocator_error = next((str(s) for s in answer.get("stale") or () if str(s).startswith("allocator:")), None)
    if allocator is None and error is None:
        error = allocator_error or "allocator authority is unreadable"
    facts = {"handle": data.get("program") or program, "kind": data.get("kind"), "name": data.get("name"),
             "status": data.get("status"), "paused": bool(data.get("paused")),
             "conductor": ({"session": holder.get("session"), "number": holder.get("number"),
                            "status": holder.get("status"), "state": holder.get("state"),
                            "phase": holder.get("phase"), "turn_live": holder.get("turn_live"),
                            "unknown_reason": holder.get("unknown_reason")}
                           if holder and holder.get("session") else None),
             "last_active": _number(work.get("latest_at")),
             "active_qualifying": work.get("active_qualifying") is True,
             "work_facts": work, "clock_passes": clock, "allocator": allocator,
             "allocator_error": allocator_error, "coverage": answer.get("coverage") or {},
             "records": data.get("records"), "lifecycle": data.get("lifecycle"),
             "passes": _pass_rows(clock), "error": error}
    facts["declared"] = None if error else declared_status(facts)
    return facts


# @beacon[
#   id=oc-optimizer@pass_timing,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Project clock timing in contractual precedence: unknown facts, paused policy, actual running clock, finished program, then skip. Suppressed none re-arms from complete accepted work at one stable first-uncovered anchor; otherwise preserve explicit numeric next and sourced ended-pass cadence. Towers never select last or due, and missing source times stay unknown.,
# ]
def pass_timing(st: dict, facts: dict, now: float) -> dict:
    """→ {state, due_at, last, why, running, released, hot_list}: state is paused · running · finished · skipped · none ·
    due · later · unknown. Suppressed `none` re-arms from accepted work; an explicit numeric `done.next`
    keeps its requested schedule. `last` is the newest clock pass on record ({session, started, ended, hot_list, source}),
    the state file's start, else `clock_passes.latest`. `released`: operator releases from the state file that name a
    projected pass. `hot_list`: the newest finished pass's ({handle, done_at, session}), kept when a newer start never
    finished."""
    work = facts.get("work_facts") if isinstance(facts.get("work_facts"), dict) else {}
    clock = facts.get("clock_passes") if isinstance(facts.get("clock_passes"), dict) else {}
    units = [u for u in work.get("qualifying_units") or ()
             if isinstance(u, dict) and _text(u.get("id")) and _number(u.get("at")) is not None]
    coverage = work.get("coverage") if work.get("coverage") in ("complete", "partial", "unknown") else "unknown"
    passes = facts.get("passes") or _pass_rows(clock)
    releases = st.get("releases") if isinstance(st.get("releases"), dict) else {}
    released = [{**rel, "session": sid, "by": "operator"} for sid, rel in releases.items()
                if isinstance(rel, dict) and any(p.get("sid") == sid for p in passes)]
    free = {r["session"] for r in released}
    running = None
    row = clock.get("running") if isinstance(clock.get("running"), dict) else None
    if row and row.get("session") and row["session"] not in free:
        running = {"sid": row["session"], "state": row.get("state"), "phase": row.get("phase")}
    if running is None:
        running = next((p for p in passes if p.get("sid") not in free and _pass_live(p)), None)
    start, done = _start_state(st.get("last_start")), _done_state(st.get("last_done"))
    newest = passes[0] if passes else None
    last = None
    if start:
        last = {"session": start["session"], "started": start["at"], "socket": start.get("socket"),
                "agent": start.get("agent"), "source": "state"}
    if newest and (not last or newest["sid"] != last["session"]):
        if not last or (newest.get("started") or 0) > (last.get("started") or 0):
            last = {"session": newest["sid"], "started": newest.get("started"), "socket": newest.get("socket"),
                    "source": "clock pass"}
    if last and newest and newest["sid"] == last.get("session") and not _pass_live(newest):
        last["ended"] = newest.get("at")
    finished = bool(done) and (
        not last or done.get("session") and done.get("session") == last.get("session")
        or done.get("at") is not None and done["at"] >= ((last or {}).get("started") or 0))
    if finished:
        last = {**(last or {}), "ended": done.get("at"), "hot_list": done.get("hot_list")}
    hot = ({"handle": done["hot_list"], "done_at": done.get("at"), "session": done.get("session")}
           if done and done.get("hot_list") else None)
    out = {"last": last, "running": running and running["sid"], "released": released, "hot_list": hot}
    if facts.get("error") or facts.get("status") in (None, "UNKNOWN"):
        return {**out, "state": "unknown", "due_at": None,
                "why": f"the program's facts are unreadable ({facts.get('error') or 'status UNKNOWN'})"}
    policy_pause = paused_by_line(facts.get("allocator"))
    if facts.get("status") == "paused" or facts.get("paused") or policy_pause:
        return {**out, "state": "paused", "due_at": None,
                "why": (policy_pause or "Program Core reads paused") + "; the schedule is kept until unpause"}
    if running:
        return {**out, "state": "running", "due_at": None,
                "why": f"pass {running['sid']} is {running.get('state')}"}
    if stopped := finished_reason(facts):
        return {**out, "state": "finished", "due_at": None, "why": stopped}
    skip = st.get("skip") if isinstance(st.get("skip"), dict) else {}
    skip_until = _number(skip.get("until"))
    if skip and ((skip.get("until_done") and facts.get("status") not in FINISHED) or (skip_until or 0) > now):
        until = "the program is done" if skip.get("until_done") else _iso(skip_until)
        return {**out, "state": "skipped", "due_at": skip_until, "why": f"skipped until {until}: {skip.get('why')}"}
    if finished and done.get("none") is True:
        # C21: a suppressed clock re-arms from accepted work, before considering explicit next or no-done cadence.
        if coverage != "complete" or (done.get("assessed_work_ids") is None and not done.get("at")):
            return {**out, "state": "unknown", "due_at": None,
                    "why": f"work coverage is {coverage} or the last pass recorded no assessed work and no end; "
                           "the re-arm cannot be computed"}
        assessed = done.get("assessed_work_ids")
        if assessed is not None:
            seen = set(assessed)
            uncovered = [u for u in units if u["id"] not in seen]
        else:
            uncovered = [u for u in units if (u.get("at") or 0) > (done.get("at") or 0)]
        if not uncovered:
            extra = f": {done.get('why')}" if done.get("none") and done.get("why") else ""
            return {**out, "state": "none", "due_at": None,
                    "why": f"nothing uncovered since the pass at {_iso(done.get('at'))}{extra}"}
        anchor = min(u["at"] for u in uncovered)
        due = anchor + FIRST_PASS_AFTER_S
        return {**out, "state": "due" if due <= now else "later", "due_at": due,
                "why": f"{len(uncovered)} accepted work unit(s) the pass did not assess; due 2 h after the earliest "
                       f"({_iso(anchor)})"}
    if finished and done.get("next") is not None:
        due, why = done["next"], f"set by the last pass's done ({_iso(done.get('at'))})"
    elif last:
        ended = last.get("ended") or last.get("started")
        if ended is None:
            return {**out, "state": "unknown", "due_at": None, "why": "the clock pass has no sourced timing"}
        due, why = ended + NO_DONE_NEXT_S, "the last pass ended without done: 2 h after it"
    elif coverage == "complete" and units:
        due, why = min(u["at"] for u in units) + FIRST_PASS_AFTER_S, \
            "no pass yet: 2 h after the earliest accepted qualifying work"
    elif coverage == "complete":
        return {**out, "state": "unknown", "due_at": None, "why": "no accepted qualifying work yet"}
    else:
        return {**out, "state": "unknown", "due_at": None,
                "why": f"no pass and no complete work facts (work coverage {coverage})"}
    return {**out, "state": "due" if due <= now else "later", "due_at": due, "why": why}


# --------------------------------------------------------------------------------------------- the pass's seat

def ladder_rungs(ladders: dict | None, *, name: str = LADDER,
                 default: dict | None = None) -> tuple[list[tuple[str, str]], bool]:
    """[(tier, seat)] of the named ladder (wallclock_optimizers unless told otherwise) in tier order, and whether it
    came from the page (else the built-in default: DEFAULT_LADDER unless told otherwise). A tier may be one seat."""
    ladder = (ladders or {}).get(name)
    from_page = isinstance(ladder, dict)
    rungs = []
    for tier in TIERS:
        listed = (ladder if from_page else (default or DEFAULT_LADDER)).get(tier) or []
        listed = [listed] if isinstance(listed, str) else listed if isinstance(listed, (list, tuple)) else []
        rungs += [(tier, s.strip()) for s in listed if isinstance(s, str) and s.strip()]
    return rungs, from_page


# @beacon[
#   id=oc-optimizer@choose_seat,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Choose a wall-clock optimizer (clock pass, Tower or once-over) or a side-channel veto seat from registered quick agents or native quick aliases within each tier of its ladder (wallclock_optimizers, or side_channel_veto with its built-in Neon-then-Opus default) by room; unknown quota is not cold or a wall, closed families stay closed, Neon rungs skip whenever the H2 Neon start gate is closed, and page order breaks ties. No launchable rung returns None.,
# ]
def choose_seat(ladders: dict | None, bands: dict | None, closed, families: dict[str, str], *,
                agents: Path | None = None, ladder: str = LADDER,
                default: dict | None = None) -> tuple[dict | None, list[str]]:
    """Choose a registered file or native quick alias; return the seat and every rung passed over."""
    from background_seat_policy import is_neon
    from oc_seat_posture import AGENTS, family_of, model_of_agent, neon_gate_closed
    agents = agents or AGENTS
    rungs, _ = ladder_rungs(ladders, name=ladder, default=default)
    closed, passed = set(closed or ()), []
    gate_checked, gate_closed = False, None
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
            neon = is_neon(agent=agent, model=model)
            if neon and not gate_checked:
                gate_closed = neon_gate_closed()
                gate_checked = True
            why = ("no quick agent file" if not model else "family unknown" if not family
                   else f"{family} closed by the program's allocator line" if family in closed
                   else gate_closed if neon and gate_closed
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

# @beacon[
#   id=oc-optimizer@_records,
#   slice_labels=opc-optimizer-clock,opc-room-api,
#   kind=ast,
#   comment=One Workflowy pass over a program's own records for its name, plan state, Working notes and hot list, with authoritative kind, policy, stage handle, tests and maps from Room.policy(P) and the SkyView handle from Room.program(P)'s typed skyview_ap (an unreadable answer leaves it unknown, never guessed); no root policy block, no seed StageConfiguration and no quick_policy fallback.,
# ]
async def _records(program: str) -> dict:
    import asyncio
    import html
    from engine.room import Room
    from oc_common import WorkflowyHTTP, cached_children, extract_yaml_block

    def read_room():
        room = Room.open()
        try:
            policy_answer = room.policy(program)
            try:
                program_answer = room.program(program, index_only=True)
            except Exception as error:  # noqa: BLE001 — an unreadable program answer leaves the SkyView unknown
                program_answer = {"ok": False, "error": str(error)}
            return policy_answer, program_answer
        finally:
            room.store.close()
    pol_ans, prog_ans = await asyncio.to_thread(read_room)
    prog_data = (prog_ans.get("data") or {}) if (isinstance(prog_ans, dict) and prog_ans.get("ok")
                                                 and not prog_ans.get("error")) else None
    pdata = (pol_ans.get("data") or {}) if isinstance(pol_ans, dict) else {}
    is_quick = pdata.get("kind") == "quick"
    policy = pdata.get("policy") if isinstance(pdata.get("policy"), dict) else {}
    stage_handle = pdata.get("stage_config_handle")
    async with WorkflowyHTTP() as wf:
        name, note = await wf.read_note(program)
        note = html.unescape(note or "")
        interface = (extract_yaml_block(note, "program_interface") or {}).get("program_interface") or {}
        _, kids = await cached_children(wf, program)
        working = next((k for k in kids if WORKING_NOTES.match(k.get("name") or "")), None)
        found = [k for k in kids if HOT_LIST.match(k.get("name") or "")]
        if working:
            found += [k for k in (await cached_children(wf, working["uuid"]))[1] if HOT_LIST.match(k.get("name") or "")]
    found.sort(key=lambda k: "Test hot list" in (k.get("name") or ""))      # a 🏎️ page before an older 🔥 one
    hot = found[0] if found else None
    tests = policy.get("tests") or {}
    if not tests and stage_handle:
        try:
            _, stage_note = await wf.read_note(str(stage_handle))
        except Exception:  # noqa: BLE001 — an unreadable stage note leaves policy's answer as it is
            stage_note = ""
        stage = (extract_yaml_block(html.unescape(stage_note or ""), "stage_configuration") or {}).get(
            "stage_configuration") or {}
        if isinstance(stage, dict) and isinstance(stage.get("tests"), dict):
            tests = stage["tests"]
    maps = policy.get("maps") or ([policy["map"]] if policy.get("map") else [])
    return {"name": re.sub(r"^\[name:[^\]]*\]\s*", "", name or "").strip(), "quick": is_quick,
            "policy": policy, "plan": policy.get("job") if is_quick else interface.get("state"),
            "working": working and {"uuid": working["uuid"], "name": working.get("name")},
            "hot_list": hot and {"handle": _node_handle(hot), "name": hot.get("name"),
                                 "older": "Test hot list" in (hot.get("name") or "")},
            "maps": [str(m) for m in maps] if isinstance(maps, list) else [str(maps)],
            "stage": stage_handle, "tests": tests if isinstance(tests, dict) else {"protocol": str(tests)},
            "skyview": prog_data.get("skyview_ap") if prog_data is not None else None,
            "skyview_known": prog_data is not None}


def _node_handle(row: dict) -> str:
    m = AP_IN.search(row.get("name") or "")
    return f"[ap:{m[1]}]" if m else str(row.get("uuid") or "")[:8]


def program_records(program: str) -> dict:
    """One bounded Workflowy pass over the program's own records: its root (name, plan state), its 📁 Working notes
    and its hot list (a 🏎️ Wall-clock hot list, else an older 🔥 Test hot list), with kind, policy, stage handle,
    tests and maps from Room.policy."""
    from oc_common import run_bounded
    return run_bounded(lambda: _records(program), WORKFLOWY_READ_S)


def _allocator_line(allocator: dict | None, closed) -> str:
    """The allocator line the prompt shows, from Room.allocator alone: its typed state, lines cap and display-only
    summary plus the effective closed families. `line_summary` is never parsed by code."""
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


def _title(name: str) -> str:
    text = AP_IN.sub("", name or "")
    text = re.sub(r"(?:\s+#[\w-]+)+\s*$", "", text)
    return re.sub(r"^\s*(?:⚡\s*QUICK PROGRAM|PROGRAM)\s*·\s*", "", text).strip()


def socket_title(since: float, agent: str, *, mode: str = "clock") -> str:
    """The seat's socket title: clock mode (design §9), Tower mode (design [ap:MYMMK5] §4) or the side-channel veto
    seat (its page VETO_PAGE)."""
    stamp = time.strftime("%H:%M", time.gmtime(since))
    if mode == "tower":
        return f"⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · {stamp} UTC · {agent}"
    if mode == "veto":
        return f"⚡ QUICK · SIDE-CHANNEL VETO · {stamp} UTC · {agent}"
    return f"⚡ QUICK · WALL-CLOCK OPTIMIZER · since {stamp} UTC · {agent}"


def _skyview_line(records: dict, plan: str | None, *, read: str, ask: str) -> str:
    """The `SkyView:` line from the program's engine record, never guessed: recorded; unknown when the record could
    not be read; a quick program's job standing in; or none recorded. `read` and `ask` say when the seat reads it in
    full or asks the Conductor for it."""
    skyview = records.get("skyview")
    if skyview:
        return f"{skyview} (the program's engine record): {read}"
    if records.get("skyview_known") is False:
        return f"unknown: the engine's program record could not be read; ask the Conductor for it {ask}"
    if records.get("quick") and plan:
        return f"none recorded; this quick program's job {plan} stands in: read it in full {ask}"
    return f"none recorded in the engine: ask the Conductor for it {ask}"


# @beacon[
#   id=oc-optimizer@compose_prompt,
#   slice_labels=opc-optimizer-clock,opc-basic,opc-addressing,
#   kind=ast,
#   comment=Composes the clock-mode, Tower-mode or side-channel veto prompt from Room's allocator projection and the program's records, emitting canonical scripts/oc.sh commands via published_source.stable_entry; the Tower prompt states correct architecture as the Tower's absolute first priority (never cleared on a weak or brittle architecture without the human's approval, nor on a delta that cuts a feature to reach it) and asks for a clearance ruling, never for optimizer done; the veto prompt is a few lines pointing at its page VETO_PAGE and asks only for pass or fail on side channels, inferred or guessed state, brittle made-up algorithms and features cut instead of supported on first-class facts (each fail naming the feature and its route, or no clean fit), never correctness or fit. Both name the program's SkyView from its engine record (a quick program's job when none; otherwise none recorded or unknown, ask the Conductor).,
# ]
def compose_prompt(*, program: str, records: dict, since: float | None = None, until: float | None = None,
                   digest_path: str | None = None, previous: dict | None = None,
                   allocator: dict | None = None, closed, note: str | None, mode: str = "clock") -> str:
    """The seat's socket note: clock mode ([ap:65EZ1F] §7 + specific doubts), Tower mode ([ap:MYMMK5] §4) or the
    side-channel veto seat (a few lines; its page VETO_PAGE carries the rest)."""
    plan = records.get("plan")
    plan_line = (f"the job {plan}" if records.get("quick") else f"ConductorState {plan}") if plan else "none recorded"
    maps = ", ".join(records.get("maps") or []) or (f"see the StageConfiguration {records['stage']}"
                                                     if records.get("stage") else "none recorded")
    alloc = _allocator_line(allocator, closed)
    title = _title(records.get("name") or "")
    note_text = note.strip() if note and note.strip() else "nothing"
    if mode == "veto":
        skyview_line = _skyview_line(records, plan, read="read it in full before you rule", ask="before you rule")
        return "\n".join([
            "session_role: SIDE_CHANNEL_VETO",
            (f"You are this program's side-channel veto seat. Read your page first, in full: {VETO_PAGE}. "
             "Your one job is to rule `pass` or `fail` on the draft named below, on one question only: does it rest on "
             "side channels, inferred or guessed state, or brittle, made-up algorithms that do not use the ground truth "
             "at the core of the data model, or does it cut a feature instead of supporting it on first-class facts? "
             "A cut fails like a side channel, and so does a side channel kept to save a feature; never rule on "
             "correctness or fit. You edit nothing but this socket."),
            "",
            f"Program: {program} · {'quick' if records.get('quick') else 'full'} · {title}",
            f"SkyView: {skyview_line}",
            f"From the Conductor: {note_text}",
            "",
            f"Run every oc_* command as bash {stable_entry('scripts/oc.sh', origin=__file__)} ‹name›.",
            "End with `pass` or `fail` in `## Result` of this socket; each `fail` names the mechanism and where it "
            "sits, the feature it touches, and the first-class route that keeps it or `no clean fit`, nothing else.",
        ]) + "\n"
    if mode == "tower":
        skyview_line = _skyview_line(records, plan,
                                     read="read it in full before your first round, reread it before you rule",
                                     ask="before your first round")
        return "\n".join([
            "session_role: WALLCLOCK_OPTIMIZER",
            (f"You are this program's wall-clock optimizer in **Tower mode** (one combined flight by default, or optional takeoff and landing when chosen by the caller — never your choice to split). Read your manual first: {MANUAL} (§6). "
             "You sit outside the program as a control tower: not an audit, no code or specification edits, and no design proposals of your own. "
             "Grill the specification author in `grill-me` frontier rounds using `CODEBASE-DESIGN.md` vocabulary (checking committed ground truth first and pressing the deletion test on the Architecture delta), "
             "and write your clearance ruling (`cleared` or `not cleared`, with unanswered questions and any curation pass ordered or started) in `## Result` of this socket."),
            "",
            ("**🏛️ Your primary purpose is correct architecture: your absolute first priority, with no exceptions** (every flight, and both halves of a dual Tower). "
             "Never rule `cleared` on a weak or brittle architecture unless the human has specifically approved it (a recorded ruling, cited by handle): "
             "no side channel or second path to a fact, no inferred, guessed or pieced-together state, no brittle heuristics (timeouts, scans, leftovers, events that must arrive), "
             "no unnecessary non-first-class rows or data types. Nor clear a delta that cuts a feature to reach that bar: \"Don't remove features. Instead, ask whether or not the feature can be supported or not.\" (Dan; manual §6). "
             "And never hold clearance for an edge case Dan would not care about (never happened in the records, tiny, or only he could cause by hand): "
             "the simple behavior stands with one line under Tolerated (Dan: \"Veto the vetoes. If they're addressing unnecessary, irrelevant edge cases that I don't care a whit about, just say no.\"; manual §6). "
             "The program's SkyView (the `SkyView:` line below), read in full first, says what correct architecture means for this program."),
            "",
            f"Program: {program} · {'quick' if records.get('quick') else 'full'} · {title}",
            f"SkyView: {skyview_line}",
            f"Plan: {plan_line}",
            f"Project Maps: {maps}",
            f"Allocator line: {alloc}",
            f"From the Conductor: {note_text}",
            "",
            f"Run every oc_* command as bash {stable_entry('scripts/oc.sh', origin=__file__)} ‹name›.",
            "End with your clearance ruling (`cleared` or `not cleared`) in `## Result` of this socket, opening with one line confirming in writing that you read the SkyView in full and held architecturally correct design above every other decision; never overwrite the clock-mode `🏎️ Wall-clock hot list` and never call `oc.sh optimizer done`.",
        ]) + "\n"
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
    tests = records.get("tests") or {}
    tests_line = (" · ".join(f"{k} {tests[k]}" for k in ("protocol", "cadence", "run_from") if tests.get(k))
                  or "none recorded")
    return "\n".join([
        "session_role: WALLCLOCK_OPTIMIZER",
        (f"You are this program's wall-clock optimizer (clock mode). Read your manual first: {MANUAL}. "
         "Press its specific doubts against Dan's L1/L2 words in the memory, weigh every non-L1/L2 rule by level "
         "(ordering ruled-out records deleted from Workflowy), and propose program-shape cuts viciously: Dan's shape "
         "words are often casual guesses, so make clear reward-to-risk cuts as Act-now rulings and send real "
         "quality/risk trade-offs on his shape words to the Desk through the inbox "
         "(`oc.sh steer --manager --asks --file F`; encouraged, never required; best effort). "
         "Substantive product and safety words stay protected."),
        "",
        f"Program: {program} · {'quick' if records.get('quick') else 'full'} · {title}",
        f"Window: since {_iso(since) or 'the first worker'} (the last pass, or the first worker's start) until {_iso(until)}",
        f"Digest: {digest_path} (JSON beside it). Read it first.",
        f"Hot list: {hot_line}",
        f"Previous pass: {prev}",
        f"Plan: {plan_line}",
        f"Project Maps (the test must-read is there; their standing rules, like every rule an agent set, are yours to question: manual §0): {maps}",
        f"Tests: {tests_line}",
        f"Allocator line: {alloc}",
        f"From the Conductor: {note_text}",
        "",
        f"Run every oc_* command as bash {stable_entry('scripts/oc.sh', origin=__file__)} ‹name›.",
        f"End with: oc.sh optimizer done \"{program}\" --hot-list \"{hot['handle'] if hot else '[ap:H]'}\" "
        "--next ‹duration|none›",
    ]) + "\n"


async def _capture(parent: str, name: str, content: str, tags=("prog-recon",)) -> str:
    from oc_common import WorkflowyHTTP, note_json
    async with WorkflowyHTTP() as wf:
        reply = await wf.call("anchor", "point.capture", {"parent_handle": parent, "name": name, "content": content,
                                                          "ap_id": "auto", "tags": list(tags)})
    j = note_json(reply) or {}
    ap = (j.get("detail") or {}).get("ap_id") or j.get("ap_id")
    if j.get("success") is False or not re.fullmatch(r"\[ap:[A-Z0-9]+\]", str(ap or "")):
        raise RuntimeError(f"the capture returned no AP-ID: {reply[:200]}")
    return ap


def write_socket(parent: str, name: str, content: str, tags=("prog-recon",)) -> str:
    from oc_common import run_bounded
    return run_bounded(lambda: _capture(parent, name, content, tags), WORKFLOWY_READ_S)


def seat_command(agent: str, socket: str, program: str | None, *, row: str = ROW,
                 script: Path | None = None) -> list[str]:
    """The one start of an optimizer seat: oc_seat.sh quick --row ‹row› --no-wait --json, with --program for a
    program's pass or Tower and without it for the once-over, which belongs to no program. A Tower flight is born with
    the distinct `ANALYST.tower` row so the clock-pass projection can never mistake it for clock cadence."""
    return ["bash", str(script or SEAT_SCRIPT), "quick", "--agent", agent, "--socket", socket,
            *(["--program", program] if program else []), "--row", row, "--no-wait", "--json"]


def start_seat(agent: str, socket: str, program: str | None, *, row: str = ROW) -> tuple[str | None, str, int]:
    """oc_seat.sh quick … --row ‹row› --no-wait --json → (its session id, its output, its exit code).

    The seat's Contract C receipt arrives through the caller-owned --receipt-file, authoritative even when stdout
    carries contradictory JSON or trailing human progress; a corrupt or absent file is None, never a prose guess."""
    from oc_receipt import read_receipt_file
    with tempfile.TemporaryDirectory() as temporary:
        receipt_path = Path(temporary) / "receipt.json"
        done = subprocess.run([*seat_command(agent, socket, program, row=row, script=HERE / "oc_seat.sh"),
                               "--receipt-file", str(receipt_path)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=SEAT_START_S)
        out = (done.stdout or "") + (done.stderr or "")
        try:
            receipt = read_receipt_file(receipt_path)
        except ValueError:
            receipt = None
    session = receipt.get("session") if isinstance(receipt, dict) else None
    return (session if isinstance(session, str) and session else None), out, done.returncode


def resume_command(session: str, socket: str, *, row: str, script: Path | None = None) -> list[str]:
    """The one warm resume of a Tower or veto seat: oc_seat.sh resume ‹session› --socket … --row ‹row› --no-wait
    (any backend: ses_, cc- or agy-), the row a send stamp."""
    return ["bash", str(script or SEAT_SCRIPT), "resume", session, "--socket", socket, "--row", row, "--no-wait"]


def resume_seat(session: str, socket: str, *, row: str) -> tuple[int, str]:
    """oc_seat.sh resume … --no-wait → (its exit code, its output); exit 3 means the seat's context is full."""
    done = subprocess.run(resume_command(session, socket, row=row, script=HERE / "oc_seat.sh"),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SEAT_START_S)
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def wait_line(sid: str) -> str:
    return f"bash {SEAT_SCRIPT} wait {sid} --max 3000"


def _read_text(path: str | None) -> str | None:
    if not path:
        return None
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


# @beacon[
#   id=oc-optimizer@require_conductor_hold,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=The C22 fence every program mutation calls first: a bound Conductor or its fork must still hold the program through index-only Room.holds, and a refusal or unreadable answer exits 5 before any Workflowy, host or state effect; Managers, Desk, workers, helpers and operators pass at once.,
# ]
def _require_conductor_hold(program: str) -> None:
    """The C22 fence every program mutation calls first: a bound Conductor (or its fork) must still hold the program
    through index-only Room.holds; a refusal or an unreadable answer exits 5 before any Workflowy, host or state effect.
    A non-Conductor (Manager, Desk, worker, helper, operator) passes at once."""
    from conductor_fence import require_conductor_hold
    require_conductor_hold(program)


# @beacon[
#   id=oc-optimizer@cmd_start,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Start a clock optimizer or a Tower through the wallclock_optimizers frontier ladder, or the side-channel veto seat through its side_channel_veto ladder (built-in default Neon xhigh, then Opus 5.5 xhigh, never cheaper), each with Neon behind the H2 start gate and explicit --agent overrides. Facts, passes and closure are Room's (work_facts, clock_passes, allocator); unreadable facts or allocator authority refuse. Clock mode snapshots the pass's assessed work IDs and coverage at start, preserves its single-pass digest cadence and clears skip/reminders under mutate_state; Tower mode births with the ANALYST.tower row, records only tower_history and leaves the hot list untouched; veto mode needs the draft named in its note, births with the ANALYST.veto row and writes no optimizer state. Dry runs read only.,
# ]
def cmd_start(program: str, *, agent: str | None = None, note: str | None = None, dry_run: bool = False,
              mode: str = "clock") -> int:
    if mode not in MODES:
        print(f"❌ --mode {mode!r}: choose clock, tower or veto")
        return 2
    tower, veto = mode == "tower", mode == "veto"
    if veto and not (note and note.strip()):
        print("❌ --mode veto rules on one specification draft or remediation revision: name it in --note-file "
              "(its handle and rev, its author's session id, and on a remediation round the `fail` it answers). "
              "Nothing started.")
        return 2
    _require_conductor_hold(program)
    row = TOWER_ROW if tower else VETO_ROW if veto else ROW
    ladder_name, ladder_default = (VETO_LADDER, DEFAULT_VETO_LADDER) if veto else (LADDER, DEFAULT_LADDER)
    now = _now()
    st = load_state(program)
    facts = program_facts(program)
    if facts.get("error"):
        print(f"❌ {program}'s program facts could not be read ({facts['error']}); nothing started")
        return 1
    timing = None
    if mode == "clock":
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
    try:
        from oc_seat_posture import call_families, closed_families, read_bands, read_ladders
        closure = closed_families(program)
    except Exception as e:  # noqa: BLE001 — unreadable closure authority refuses admission
        print(f"❌ {program}'s allocator authority could not be read ({' '.join(str(e).split())[:200] or
                                                                       type(e).__name__}); nothing started")
        return 1
    ladders, source = read_ladders()
    bands, at, band_error = read_bands()
    if agent:
        from background_seat_policy import is_neon
        from oc_seat_posture import neon_gate_closed
        explicit = agent if agent.startswith("quick-") else f"quick-{agent}"
        gate_closed = neon_gate_closed() if is_neon(agent=explicit) else None
        if gate_closed:
            print(f"⚠️ Explicit {'veto seat' if veto else 'optimizer'} {explicit} skipped: {gate_closed}; "
                  "using the next open rung.")
            seat, passed = choose_seat(ladders, bands, closure.families, call_families(), ladder=ladder_name,
                                       default=ladder_default)
        else:
            seat = {"agent": explicit, "seat": agent, "tier": "--agent"}
            passed = []
    else:
        seat, passed = choose_seat(ladders, bands, closure.families, call_families(), ladder=ladder_name,
                                   default=ladder_default)
    kind = 'quick' if records['quick'] else 'full'
    if tower:
        print(f"🗼 The Tower · wall-clock optimizer · {program} · {kind} · {_title(records['name'])[:90]}")
    elif veto:
        print(f"🛑 The side-channel veto seat · {program} · {kind} · {_title(records['name'])[:90]}")
    else:
        print(f"🏎️ Wall-clock optimizer · {program} · {kind} · {_title(records['name'])[:90]}")
        print(f"   last pass: {timing['last'] and timing['last'].get('session') or 'none'} · {timing['why']}")
    posture = at or "unreadable"
    if band_error:
        posture += f" ({band_error})"
    from_page = ladder_rungs(ladders, name=ladder_name, default=ladder_default)[1]
    print(f"   posture {posture} · ladder "
          f"{ladder_name} from {source if from_page else 'the built-in default'} · allocator "
          f"{_allocator_line(facts.get('allocator'), closure.families)}")
    if not seat:
        retry = ("retry once `oc.sh posture` shows Neon's start gate or Claude open" if veto else
                 "retry at the next doorbell (30 min) or once `oc.sh posture` shows ChatGPT, Claude or Neon open")
        print(f"⏳ no rung of {ladder_name} is open: {'; '.join(passed) or 'the ladder is empty'}. Nothing below "
              f"frontier runs{'' if veto else ' this pass'}: {retry}, or name another frontier seat with --agent. "
              "Nothing started.")
        return 3
    print(f"   seat: {seat['agent']} ({seat['tier']}" + (f", {seat['family']} {seat['band']}" if seat.get('family') else "")
          + ")" + (f" · passed over: {'; '.join(passed)}" if passed else ""))
    parent = records["working"]["uuid"] if records.get("working") else program
    work = facts.get("work_facts") if isinstance(facts.get("work_facts"), dict) else {}
    digest_path, window_since = None, None
    if tower or veto:
        title = socket_title(now, seat["agent"], mode=mode)
        prompt = compose_prompt(program=program, records=records, allocator=facts.get("allocator"),
                                closed=closure.families, note=note, mode=mode)
    else:
        previous = timing["last"]
        since = (previous or {}).get("started")
        if dry_run:
            first_work = min((_number(u.get("at")) for u in work.get("qualifying_units") or ()
                              if isinstance(u, dict) and _number(u.get("at")) is not None), default=None)
            digest_path, window_since = f"{STATE}/{_core(program)}/‹stamp›/digest.md", since or first_work
        else:
            path, d = digest(program, int(since * 1000) if since else None)
            digest_path, window_since = str(path), (d["window"]["since"] or 0) / 1000 or since
            print(f"   digest: {digest_path}")
        title = socket_title(window_since or now, seat["agent"])
        prompt = compose_prompt(program=program, records=records, since=window_since, until=now,
                                digest_path=digest_path, previous=previous, allocator=facts.get("allocator"),
                                closed=closure.families, note=note)
    if dry_run:
        print(f"   socket (not written): {title} #prog-recon beneath {parent}")
        print("   its prompt:\n" + "\n".join("     │ " + line for line in prompt.rstrip("\n").splitlines()))
        print("   would run: " + " ".join(seat_command(seat["agent"], "[ap:‹socket›]", program, row=row)))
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
        sid, out, code = start_seat(seat["agent"], socket, program, row=row)
    except (OSError, subprocess.SubprocessError) as e:
        sid, out, code = None, f"{type(e).__name__}: {e}", 1
    if not sid:
        tail = "\n".join(out.strip().splitlines()[-6:])
        print(f"❌ the seat did not start (exit {code}); the socket {socket} is written. Start it by hand:\n   "
              + " ".join(seat_command(seat["agent"], socket, program, row=row)) + f"\n{tail}")
        return 1
    import oc_doorbell
    bg = oc_doorbell.background_how(oc_doorbell.nearest_runtime(os.environ))
    if veto:
        print(f"🚀 Veto seat started: {sid} · {seat['agent']} · socket {socket}")
        print(f"🛎️ Collect it beside your wait, {bg}; exit 2 = still running, start the same wait again:\n   {wait_line(sid)}")
        print(f"   Record it as support (quick_state.support, or ConductorState in_flight): the side-channel veto seat · "
              f"{socket} · {sid}. Its Result is `pass` or `fail`; a `fail` sends the draft to a remediation revision "
              "that quotes its failed lines, removes what failed and keeps each feature on the route the `fail` names "
              "(never deleting the feature; a `no clean fit` goes up as a finding: inbox, Desk, Manager, Dan), and the "
              "veto seat runs again on that revision.")
        return 0
    if tower:
        def remember(state):
            state["tower_history"] = [sid, *(t for t in state.get("tower_history") or () if t != sid)][:HISTORY_CAP]
            return state
        mutate_state(program, remember)
        print(f"🚀 Tower started: {sid} · {seat['agent']} · socket {socket}")
        print(f"🛎️ Collect it beside your wait, {bg}; exit 2 = still running, start the same wait again:\n   {wait_line(sid)}")
        print(f"   Record it as support (quick_state.support, or ConductorState in_flight): the Tower · "
              f"{socket} · {sid}. Its Result carries its clearance ruling (cleared or not cleared); "
              "it leaves the clock-mode hot list and `oc.sh optimizer done` untouched.")
        return 0
    assessed = work.get("coverage") == "complete"
    entry = {"at": now, "session": sid, "socket": socket, "agent": seat["agent"], "digest": digest_path,
             "since": window_since, "mode": "clock",
             "assessed_work_ids": ([str(u["id"]) for u in work.get("qualifying_units") or ()
                                    if isinstance(u, dict) and u.get("id")] if assessed else None),
             "assessed_coverage": "complete" if assessed else "unknown"}

    def opened(state):
        state["last_start"] = dict(entry)
        state["history"] = ([dict(entry)] + list(state.get("history") or []))[:HISTORY_CAP]
        state.pop("skip", None)
        state.pop("reminders", None)
        return state
    mutate_state(program, opened)
    print(f"🚀 pass started: {sid} · {seat['agent']} · socket {socket}")
    print(f"🛎️ Collect it beside your wait, {bg}; exit 2 = still running, start the same wait again:\n   {wait_line(sid)}")
    print(f"   Record it as support (quick_state.support, or ConductorState in_flight): wall-clock optimizer · "
          f"{socket} · {sid}. Its Result's Act-now items are yours to adopt, adapt or decline, one line each.")
    return 0


# @beacon[
#   id=oc-optimizer@cmd_resume,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=Resume a Tower flight or a side-channel veto seat warm on a new socket whose prompt compose_prompt writes exactly as a start does (the Tower's architecture paragraph and the SkyView line from the engine record included, never a Conductor's copy), then oc_seat.sh resume --no-wait on any backend with the mode's send-stamp row (resume_seat). Conductor hold first; a clock pass is never resumed; veto mode needs the draft in its note; exit 3 when the seat's context is full (start a fresh one). A Tower's session moves to the front of tower_history; nothing else of optimizer state changes. Dry runs read only.,
# ]
def cmd_resume(program: str, session: str, *, mode: str, note: str | None = None, dry_run: bool = False) -> int:
    if mode not in ("tower", "veto"):
        print(f"❌ --mode {mode!r}: resume takes tower or veto; a clock pass is started fresh. Nothing resumed.")
        return 2
    veto = mode == "veto"
    if veto and not (note and note.strip()):
        print("❌ --mode veto rules on one specification draft or remediation revision: name it in --note-file "
              "(its handle and rev, its author's session id, and the `fail` it answers). Nothing resumed.")
        return 2
    if not SID.fullmatch(session or ""):
        print(f"❌ {session!r} is not a session id (ses_…, cc-… or agy-…). Nothing resumed.")
        return 2
    _require_conductor_hold(program)
    row = VETO_ROW if veto else TOWER_ROW
    facts = program_facts(program)
    if facts.get("error"):
        print(f"❌ {program}'s program facts could not be read ({facts['error']}); nothing resumed")
        return 1
    try:
        records = program_records(program)
    except Exception as e:  # noqa: BLE001
        print(f"❌ {program}'s records could not be read ({' '.join(str(e).split())[:200] or type(e).__name__}); "
              "nothing resumed")
        return 1
    try:
        from oc_seat_posture import closed_families
        closure = closed_families(program)
    except Exception as e:  # noqa: BLE001 — unreadable closure authority refuses, as a start does
        print(f"❌ {program}'s allocator authority could not be read ({' '.join(str(e).split())[:200] or
                                                                       type(e).__name__}); nothing resumed")
        return 1
    who = "the side-channel veto seat" if veto else "the Tower"
    print(f"{'🛑' if veto else '🗼'} Warm resume of {who} · {session} · {program} · "
          f"{'quick' if records['quick'] else 'full'} · {_title(records['name'])[:90]}")
    parent = records["working"]["uuid"] if records.get("working") else program
    title = socket_title(_now(), f"warm {session}", mode=mode)
    prompt = compose_prompt(program=program, records=records, allocator=facts.get("allocator"),
                            closed=closure.families, note=note, mode=mode)
    if dry_run:
        print(f"   socket (not written): {title} #prog-recon beneath {parent}")
        print("   its prompt:\n" + "\n".join("     │ " + line for line in prompt.rstrip("\n").splitlines()))
        print("   would run: " + " ".join(resume_command(session, "[ap:‹socket›]", row=row)))
        print("🧪 dry run: nothing written, nothing sent.")
        return 0
    try:
        socket = write_socket(parent, title, prompt)
    except Exception as e:  # noqa: BLE001
        print(f"❌ the socket could not be written beneath {parent} ({' '.join(str(e).split())[:200]}); nothing resumed")
        return 1
    print(f"   socket: {socket}")
    try:
        code, out = resume_seat(session, socket, row=row)
    except (OSError, subprocess.SubprocessError) as e:
        code, out = 1, f"{type(e).__name__}: {e}"
    tail = "\n".join(out.strip().splitlines()[-6:])
    if code == 3:
        print(f"⏳ {session}'s context is full: start a fresh seat with `oc.sh optimizer start \"{program}\" --mode "
              f"{mode} --note-file F` (it writes its own socket; complete the unused socket {socket}).\n{tail}")
        return 3
    if code != 0:
        print(f"❌ the resume did not send (exit {code}); the socket {socket} is written. Resume it by hand:\n   "
              + " ".join(resume_command(session, socket, row=row)) + f"\n{tail}")
        return 1
    if not veto:
        def remember(state):
            state["tower_history"] = [session, *(t for t in state.get("tower_history") or () if t != session)][
                :HISTORY_CAP]
            return state
        mutate_state(program, remember)
    import oc_doorbell
    bg = oc_doorbell.background_how(oc_doorbell.nearest_runtime(os.environ))
    print(f"🚀 {who[0].upper() + who[1:]} resumed warm: {session} · socket {socket}")
    print(f"🛎️ Collect it beside your wait, {bg}; exit 2 = still running, start the same wait again:\n   "
          f"{wait_line(session)}")
    return 0


def _caller() -> str | None:
    """The session this command runs in, across the three runtimes (engine.meta's one reading), or None for an operator."""
    from engine.meta import calling_session
    return calling_session()


def _done_target(st: dict, caller: str | None) -> tuple[dict | None, str | None]:
    """The recorded start this `done` completes, or why it must not write (the pass-session CAS): the caller's own
    last start; else a history start the caller owns that no newer start has superseded; an operator with no calling
    session completes the newest recorded start. Any start is also superseded by a skip recorded after it."""
    start = _start_state(st.get("last_start"))
    history = [s for s in (_start_state(x) for x in st.get("history") or ()) if s]
    if caller and start and start.get("session") == caller:
        target = start
    elif caller:
        target = next((s for s in history if s.get("session") == caller), None)
        if target is None:
            return None, f"{caller} is not a pass this program's state file recorded"
        if start and start.get("session") != target.get("session"):
            return None, (f"a newer pass ({start.get('session')}) started at {_iso(start.get('at'))} after that one; "
                          "its done cannot be written")
    elif start:
        target = start
    else:
        return None, "no pass is on record to complete"
    skip = st.get("skip") if isinstance(st.get("skip"), dict) else {}
    if (_number(skip.get("at")) or 0) > (target.get("at") or 0):
        return None, "a skip was recorded after that pass started; its done cannot be written"
    return target, None


# @beacon[
#   id=oc-optimizer@cmd_done,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer done "[ap:ROOT]" --hot-list "[ap:H]" --next 1h–12h|none [--why-file F]: a clock pass's last act. Under mutate_state it checks the pass-session CAS (the caller's own start, or a history start no newer start or skip superseded), then records last_done in wallclock-state/2 with the start's assessed work IDs and coverage, its typed next/none/why and the hot list, and clears the doorbell's reminders. Refuses (exit 2, no write) when the CAS fails. Nothing stored is a string "none".,
# ]
def cmd_done(program: str, hot_list: str, next_text: str, why: str | None) -> int:
    _require_conductor_hold(program)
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
    caller = _caller()
    refusal = {}

    def finish(state):
        target, why_not = _done_target(state, caller)
        if target is None:
            refusal["why"] = why_not
            return None
        state["last_done"] = {"at": now, "session": target.get("session"), "next": next_at,
                              "none": next_at is None, "why": (why or "").strip() or None, "hot_list": hot,
                              "assessed_work_ids": target.get("assessed_work_ids"),
                              "assessed_coverage": target.get("assessed_coverage") or "unknown"}
        state.pop("reminders", None)
        return state

    written = mutate_state(program, finish)
    if written is None:
        print(f"❌ {program}: {refusal.get('why') or 'the pass state changed'}; nothing recorded")
        return 2
    done = written.get("last_done") or {}
    print(f"✅ pass recorded for {program}: ended {_iso(now)} · hot list {hot} · next "
          + (f"due {_iso(next_at)} (in {_span(next_at - now)})" if next_at else f"none: {done.get('why')}"))
    return 0


# @beacon[
#   id=oc-optimizer@cmd_skip,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer skip "[ap:ROOT]" --until UTC|duration|done --why-file F, or --clear: the Conductor's recorded exception (Dan: a truly short program, very high confidence it is not needed, or another reason). Silences the doorbell until then; a clock start clears it. Written through mutate_state, so a concurrent start or done never loses it.,
# ]
def cmd_skip(program: str, until: str | None, why: str | None, clear: bool) -> int:
    _require_conductor_hold(program)
    now = _now()
    if clear:
        seen = {}

        def clear_skip(state):
            seen["record"] = state.pop("skip", None)
            return state
        mutate_state(program, clear_skip)
        print(f"✅ skip cleared for {program}" if seen.get("record") else f"✅ {program} had no skip")
        return 0
    if not until or not (why or "").strip():
        print("❌ skip needs --until ‹UTC time|duration|done› and --why-file F (or --clear)")
        return 2
    if until.strip().lower() == "done":
        skip = {"at": now, "until": None, "until_done": True, "why": why.strip(), "session": _caller()}
    else:
        when = parse_time(until, now)
        if when is None or when <= now:
            print(f"❌ --until {until!r}: give a future UTC time (2026-12-05T03:00Z), a duration (4h) or done")
            return 2
        skip = {"at": now, "until": when, "until_done": False, "why": why.strip(), "session": _caller()}
    mutate_state(program, lambda state: {**state, "skip": dict(skip)})
    print(f"✅ {program}: no wall-clock optimizer pass until "
          + ("the program is done" if skip["until_done"] else _iso(skip["until"]))
          + f" ({skip['why'][:160]}). Add one line to your next DECISION (or quick_state's notes).")
    return 0


# @beacon[
#   id=oc-optimizer@cmd_release,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer release "[ap:ROOT]" --session ID --why-file F: the operator's recorded word that one pass this program's state file recorded holds its slot no longer (a seat that cannot settle). Reads the pass from Room's clock projection now; when it still reads busy or waiting it says so plainly and records the release all the same, so a new pass may run beside it. Written through mutate_state; status names the release, its time, its reason and that reading.,
# ]
def cmd_release(program: str, session: str, why: str | None) -> int:
    _require_conductor_hold(program)
    now = _now()
    session, why = (session or "").strip(), (why or "").strip()
    if not session or not why:
        print("❌ release needs --session ‹the pass's session id› and --why-file F (the reason status shows)")
        return 2
    st = load_state(program)
    known = pass_sessions(st)
    if session not in known:
        print(f"❌ {session} is not a pass {program}'s state file recorded ("
              + (f"its starts: {', '.join(known)}" if known else "it records no start") + "); nothing recorded")
        return 2
    facts = program_facts(program)
    row = next((p for p in facts.get("passes") or [] if p.get("sid") == session), None)
    if facts.get("error"):
        read = f"Room could not be read ({facts['error']})"
    elif row:
        read = f"Room read it {row.get('state') or 'unknown'} · phase {row.get('phase') or 'unknown'}"
    else:
        read = "Room's clock passes list no such session"
    running_sid = ((facts.get("clock_passes") or {}).get("running") or {}).get("session")
    if running_sid == session:
        print(f"⚠️ Room reads {session} running now: it may still be working, and a new pass may run beside it. "
              "Released on your word all the same.")

    def release(state):
        releases = state.get("releases") if isinstance(state.get("releases"), dict) else {}
        state["releases"] = {**releases, session: {"at": now, "why": why, "read": bool(row)}}
        return state
    mutate_state(program, release)
    print(f"✅ {program}: pass {session} released at {_iso(now)} ({why[:160]}). It no longer counts as running, so "
          f"the next pass may start. At release, {read}. Add one line to your next DECISION (or quick_state's notes).")
    return 0


# @beacon[
#   id=oc-optimizer@running_programs,
#   slice_labels=opc-optimizer-clock,opc-room-api,
#   kind=ast,
#   comment=Room.programs(running=True) over every page on the calling thread, so a local SQLite read is never handed to a worker thread; ([], why) when unreadable.,
# ]
def running_programs() -> tuple[list[str], str | None]:
    """Room.programs(running=True), every page of it, or ([], why). Leftover sessions can make a finished program read
    running here, so every consumer (sweep's doorbell and its active count, status, fleet's brief) judges each one again
    by its own record: facts' declared status, read by finished_reason."""
    def ask():
        from engine.room import Room
        room = Room.open()
        handles, cursor = [], None
        try:
            while True:
                answer = room.programs(running=True, limit=100, cursor=cursor)
                if answer.get("ok") is False or answer.get("error") or (
                        (answer.get("coverage") or {}).get("index") in ("absent", "silent", "unknown", "not_indexed")):
                    raise RuntimeError(((answer.get("error") or {}).get("message") or "programs unreadable"))
                for row in answer.get("items") or ():
                    handle = row.get("program") if isinstance(row, dict) else None
                    if handle and handle not in handles:
                        handles.append(handle)
                if not answer.get("has_more") or not answer.get("next_cursor"):
                    break
                cursor = answer["next_cursor"]
        finally:
            room.store.close()
        return handles
    try:
        return ask(), None
    except Exception as e:  # noqa: BLE001
        return [], " ".join(str(e).split())[:160] or type(e).__name__


def program_status(program: str, now: float) -> dict:
    st = load_state(program)
    facts = program_facts(program)
    timing = pass_timing(st, facts, now)
    return {"program": program, "name": facts.get("name"), "status": facts.get("status"), "kind": facts.get("kind"),
            "declared": facts.get("declared"), "finished": finished_reason(facts),
            "timing": timing, "skip": st.get("skip"), "reminders": st.get("reminders"),
            "last_done": st.get("last_done"), "error": facts.get("error")}


def hot_list_header(note: str) -> dict | None:
    """The `wallclock-hotlist/1` YAML header a hot list's note carries (fenced), or None."""
    import yaml
    for block in re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", note or "", flags=re.S):
        try:
            parsed = yaml.safe_load(block)
        except Exception:  # noqa: BLE001 — a malformed block is not this header
            continue
        if isinstance(parsed, dict) and str(parsed.get("schema") or "") == HOT_SCHEMA:
            return parsed
    return None


def _hot_time(value) -> float | None:
    """A UTC epoch from an ISO timestamp or a positive epoch number, else None (a duration is not a timestamp here)."""
    from datetime import datetime, timezone
    if isinstance(value, datetime):
        value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
        return _number(value.timestamp())
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        at = _number(value)
        return at if at is not None and at > 0 else None
    text = _text(value)
    if not text or not re.match(r"^\d{4}-\d{2}-\d{2}([T ]|$)", text):
        return None
    return parse_time(text, 0.0)


def _next_check(header: dict) -> dict:
    """The hot list's typed `next_check` (C21): case-insensitive "none" → next=None, none=True, why=<its reason>; a
    valid ISO/epoch timestamp → next=float, none=False; absent, null or unparseable → next=None, none=False, why=None.
    Never the string "none" in `next`, never an invented due."""
    raw = header.get("next_check")
    reason = _text(header.get("reason")) or _text(header.get("why"))
    if isinstance(raw, str) and raw.strip().casefold() == "none":
        return {"next": None, "none": True, "why": reason}
    at = _hot_time(raw)
    return {"next": at, "none": False, "why": None} if at is not None else {"next": None, "none": False, "why": None}


def _hot_done(header: dict, clock_sessions: set, hot_list: str) -> dict | None:
    """The `wallclock-state/2` last_done the hot list's header proves, matched against Room's clock passes: its `pass`
    must be one, and its end is `window.until`, else `window.as_of`, else the header's `as_of`."""
    pass_id = _text(header.get("pass"))
    if not pass_id or pass_id not in clock_sessions:
        return None
    window = header.get("window") if isinstance(header.get("window"), dict) else {}
    at = _hot_time(window.get("until")) or _hot_time(window.get("as_of")) or _hot_time(header.get("as_of"))
    if at is None:
        return None
    return {"at": at, "session": pass_id, "hot_list": hot_list,
            "assessed_work_ids": None, "assessed_coverage": "unknown", **_next_check(header)}


def hot_list_note(handle: str) -> str:
    """The hot list node's live note, bounded: backfill's one Workflowy read."""
    from oc_common import run_bounded

    async def read() -> str:
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as wf:
            return (await wf.read_note(handle))[1] or ""
    return run_bounded(read, WORKFLOWY_READ_S)


# @beacon[
#   id=oc-optimizer@backfill_state,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=One-time idempotent wallclock-state/2 cutover: for each running program with no state file, seed last_start only from a running clock pass, tower_history only from Room's excluded_towers (bounded 20), and last_done only from the 🏎️ Wall-clock hot list's wallclock-hotlist/1 header when its pass matches a clock pass — typed next_check (case-insensitive none → next=None, none=True, why; ISO/epoch → float; else nothing) and no invented due. A present file, or a pass that appears mid-write, is never overwritten; --dry-run reads only.,
# ]
def backfill_state(*, dry_run: bool = True, programs: list[str] | None = None) -> dict:
    """Seed missing state files once → {schema, dry_run, at, programs: [{program, action, why, towers, last_done}],
    unread}. `programs`, when given, limits the set; the default is Room's running programs, every page."""
    now = _now()
    listed, unread = (list(programs), None) if programs is not None else running_programs()
    report = {"schema": "wallclock-backfill/1", "dry_run": dry_run, "at": _iso(now), "programs": [], "unread": unread}
    for program in listed:
        row = {"program": program, "action": "skipped", "why": None, "towers": 0, "last_done": None}
        if state_file(program).exists():
            row["why"] = "a state file is already present"
            report["programs"].append(row)
            continue
        facts = program_facts(program)
        if facts.get("error"):
            row.update(action="error", why=facts["error"])
            report["programs"].append(row)
            continue
        clock = facts.get("clock_passes") if isinstance(facts.get("clock_passes"), dict) else {}
        sessions = {p.get("session") for p in clock.get("passes") or () if isinstance(p, dict) and p.get("session")}
        seed = {"tower_history": [str(s) for s in clock.get("excluded_towers") or () if s][:HISTORY_CAP], "history": []}
        running = clock.get("running") if isinstance(clock.get("running"), dict) else None
        if running and running.get("session"):
            seed["last_start"] = {"at": _number(running.get("started_at")), "session": running.get("session"),
                                  "socket": running.get("socket"), "agent": None, "digest": None, "mode": "clock",
                                  "assessed_work_ids": None, "assessed_coverage": "unknown"}
            seed["history"] = [dict(seed["last_start"])]
        try:
            records = program_records(program)
            hot = records.get("hot_list") if isinstance(records, dict) else None
        except Exception as e:  # noqa: BLE001 — no records read: last_done stays empty, nothing invented
            hot = None
            row["why"] = f"its hot list could not be read ({' '.join(str(e).split())[:120]})"
        if hot and hot.get("handle"):
            try:
                header = hot_list_header(hot_list_note(str(hot["handle"])))
            except Exception:  # noqa: BLE001 — an unreadable hot list leaves last_done empty
                header = None
            done = _hot_done(header, sessions, str(hot["handle"])) if header else None
            if done:
                seed["last_done"] = done
                row["last_done"] = {"session": done["session"], "at": _iso(done["at"]),
                                    "next": _iso(done["next"]) if done["next"] else None,
                                    "none": done["none"], "why": done.get("why")}
        row["towers"] = len(seed["tower_history"])
        row["action"] = "would write" if dry_run else "written"
        if not dry_run:
            seen = {}

            def seed_file(state, seed=seed, seen=seen):
                if state_file(program).exists():
                    seen["why"] = "a pass state appeared while backfilling"
                    return None
                return {**state, **seed}
            if mutate_state(program, seed_file) is None:
                row["action"] = "skipped"
                row["why"] = seen.get("why") or "the state changed"
        report["programs"].append(row)
    return report


def cmd_backfill(*, dry_run: bool, programs: list[str] | None = None) -> int:
    report = backfill_state(dry_run=dry_run, programs=programs)
    print(f"🏎️ wallclock-state/2 backfill · {report['at']} · "
          + ("dry run: nothing written" if dry_run else "apply"))
    if report.get("unread"):
        print(f"   ⚠️ running programs unread: {report['unread']}")
    for row in report["programs"]:
        extra = ""
        if row.get("last_done"):
            d = row["last_done"]
            extra = (f" · last_done {d['session']} at {d['at']}"
                     + (" none" if d["none"] else f" next {d['next']}") + (f" ({d['why']})" if d.get("why") else ""))
        print(f" {row['action']:12} {row['program']} · towers {row['towers']}{extra}"
              + (f" · {row['why']}" if row.get("why") else ""))
    if not report["programs"]:
        print("   no running program lacks a state file")
    return 1 if any(r["action"] == "error" for r in report["programs"]) else 0


def hot_list_text(timing: dict) -> str | None:
    """The newest finished pass's hot list as status and the once-over's brief print it: the last pass's own when that
    pass finished, else labelled with the done that recorded it (a newer start never finished); None when none did."""
    last, hot = timing.get("last") or {}, timing.get("hot_list") or {}
    if last.get("hot_list"):
        return f"hot list {last['hot_list']}"
    if hot.get("handle"):
        return f"hot list {hot['handle']} from the pass done at {_iso(hot.get('done_at')) or '—'}"
    return None


def _clip_line(text: str, limit: int = 160) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: max(limit - 1, 1)].rstrip() + "…"


def render_status(row: dict, now: float, *, compact: bool = False) -> list[str]:
    t, last = row["timing"], row["timing"].get("last") or {}
    when = {"due": lambda: f"DUE since {_iso(t['due_at'])} ({_span(now - t['due_at'])} ago)",
            "later": lambda: f"next due {_iso(t['due_at'])} (in {_span(t['due_at'] - now)})",
            "running": lambda: f"RUNNING · {t['running']}", "skipped": lambda: "skipped",
            "finished": lambda: "finished: no pass due", "none": lambda: "no further pass",
            "paused": lambda: "paused: schedule kept until unpause",
            "unknown": lambda: "unknown"}[t["state"]]()
    status = row.get("status") or "?"
    if row.get("declared") in FINISHED and row.get("declared") != status:
        status = f"{row['declared']} by its record (Program Core reads {status})"
    hot = f" · {text}" if (text := hot_list_text(t)) else ""
    why = _clip_line(t["why"], 160) if compact else t["why"]
    out = [f"{row['program']} · {(_title(row.get('name') or '') or '—')[:70]} · {row.get('kind') or '?'} · "
           f"{status} · {when}",
           f"   why: {why}",
           "   last pass: " + (f"{last.get('session') or '—'} started {_iso(last.get('started')) or '—'}"
                               f" · ended {_iso(last.get('ended')) or '—'}" + hot
                               + (" (from Room's clock passes: no state file)" if last.get("source") == "clock pass" else "")
                               if last else "none" + hot)]
    for r in t.get("released") or []:
        out.append(f"   released: {r.get('session')} · " + (
            f"by the operator at {_iso(r.get('at')) or '—'}: {str(r.get('why') or '—')[:160]}"
            + (f" (at release, {r['read']})" if r.get("read") else "")
            if r.get("by") == "operator" else str(r.get("why") or "—")))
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
#   comment=oc.sh optimizer status ["[ap:ROOT]"] [--all] [--json]: for one program (always full), or every active/due/paused/skipped program across the fleet with finished/done/sealed programs collapsed to one oc_common.cap_line count unless --all is passed. Reports last pass, newest finished hot list, next due, skips, reminders, running/released passes and the fleet once-over. Writes nothing.,
# ]
def cmd_status(program: str | None, as_json: bool = False, show_all: bool = False) -> int:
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
    if program or show_all:
        shown, omitted = rows, 0
    else:
        shown = [r for r in rows if r["timing"]["state"] != "finished"]
        omitted = len(rows) - len(shown)
    compact = (not program) and (not show_all)
    for row in shown:
        print("\n".join(render_status(row, now, compact=compact)))
    if not rows:
        print("   no running program and no state file")
    elif not shown and omitted:
        print("   no active program")
    if omitted:
        from oc_common import cap_line
        if tail := cap_line(omitted, flag="--all", noun="finished"):
            print(tail)
    print("Fleet once-over: " + (f"newest {fleet['run']} · report {fleet['report'] or 'not written'}" if fleet
                                 else "none yet"))
    return 0


# ------------------------------------------------------------------------------------- the doorbell: sweep

GRACE_S = 30 * 60                     # a due pass is rung 30 minutes after it fell due
REMIND_EVERY_S = 2 * 3600             # a due period: one reminder in each; the third period tells the inbox instead
ACTIVE_WITHIN_S = 30 * 60             # a program rung must have run work this recently
REMINDERS_BEFORE_INBOX = 2
DOORBELL = "Wall-clock doorbell"      # the sender label of the sweep's steers: a script's, never Dan's or a Manager's
AUTHORITY = "[ap:P7G3HA]"             # ⚖️ Authority, §🏎️ The wall-clock optimizer
PAUSED_STATES = frozenset({"paused", "pause", "stopped", "stop", "halted", "halt"})


def paused_by_line(allocator: dict | None) -> str | None:
    """Why Room.allocator(P) keeps the program from starting anything (typed `state` paused/stopped/halted or
    `lines_cap == 0`), else None. Room's allocator is the only source; `line_summary` is display-only, never parsed."""
    if not isinstance(allocator, dict):
        return None
    state = str(allocator.get("state") or "").strip().lower()
    if state in PAUSED_STATES:
        return f"its allocator state is {state}"
    if _number(allocator.get("lines_cap")) == 0:
        return "its allocator allows 0 lines"
    return None


# @beacon[
#   id=oc-optimizer@doorbell,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=The doorbell's decision for one program (design §5), pure: ring its Conductor, tell the inbox, or nothing and why. Nothing for a program done, halted or sealed by its own record (finished_reason(), whatever its leftover sessions read); otherwise nothing unless Room reads it running with a live Conductor (holder status live, known phase) and accepted qualifying work in the last 30 minutes, no pass runs, it is not skipped or none, its pass is due and 30 minutes past due, and Room's allocator authority is readable and not paused/stopped/halted at 0 lines. One reminder per 2-hour due period; after two reminders with no pass and no skip, one notice to the inbox, then silence until a pass, a skip or a new due.,
# ]
def doorbell(st: dict, facts: dict, now: float) -> tuple[str, str, dict]:
    """→ (action: ring · inbox · none, why, the reminders record this period would carry)."""
    rem = st.get("reminders") or {}
    if facts.get("error"):
        return "none", f"Room unreadable for the program ({facts['error']})", rem
    if stopped := finished_reason(facts):
        return "none", stopped, rem
    if facts.get("status") != "running":
        return "none", f"status {facts.get('status') or 'unknown'}", rem
    conductor = facts.get("conductor") or {}
    if (not conductor or conductor.get("status") != "live"
            or conductor.get("phase") in (None, "ended", "unknown")):
        return "none", "no live Conductor", rem
    if (facts.get("last_active") or 0) < now - ACTIVE_WITHIN_S and not facts.get("active_qualifying"):
        return "none", "no work in the last 30 minutes", rem
    timing = pass_timing(st, facts, now)
    if timing["state"] != "due":
        return "none", f"{timing['state']}: {timing['why']}", rem
    if facts.get("allocator") is None:
        return "none", ("allocator authority unreadable: "
                        + str(facts.get("allocator_error") or "unknown coverage")), rem
    due = timing["due_at"]
    if now < due + GRACE_S:
        return "none", f"due {_iso(due)}, inside the 30-minute grace", rem
    if rem.get("due") != due:
        rem = {"due": due, "sent": [], "inbox": None}
    sent = list(rem.get("sent") or [])
    if rem.get("inbox"):
        return "none", f"the inbox was told {_iso(rem['inbox'])}; quiet until a pass, a skip or a new due", rem
    if sent and now < sent[-1] + REMIND_EVERY_S:
        return "none", f"reminded {_iso(sent[-1])}; once per due period", rem
    if len(sent) >= REMINDERS_BEFORE_INBOX:
        return "inbox", f"{len(sent)} reminders since {_iso(due)} brought no pass and no skip", rem
    return "ring", f"due since {_iso(due)} ({_span(now - due)}), reminder {len(sent) + 1}", rem


# @beacon[
#   id=oc-optimizer@ring_text,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Formats the wall-clock optimizer doorbell text for Conductors and the Manager, resolving scripts/oc.sh via published_source.stable_entry.,
# ]
def ring_text(program: str, name: str | None, timing: dict) -> str:
    last = timing.get("last") or {}
    when = _iso(last.get("ended") or last.get("started")) or "never"
    oc = stable_entry("scripts/oc.sh", origin=__file__)
    return (f"🏎️ Wall-clock optimizer due · {program} · last pass {when} (a script's reminder, not Dan's or the "
            f"Manager's). Run it now, beside your wait: `bash {oc} optimizer start \"{program}\"` (it picks the seat and "
            f"prints the background wait). Not needed now: `bash {oc} optimizer skip \"{program}\" --until ‹when› "
            f"--why-file F`. Dan: \"a near requirement … in general, always do it.\" The rule: ⚖️ Authority "
            f"{AUTHORITY} §🏎️.")


def inbox_text(program: str, name: str | None, rem: dict) -> str:
    sent = ", ".join(_iso(t) for t in rem.get("sent") or [])
    return (f"🏎️ Wall-clock optimizer overdue · {program} · {_title(name or '')[:90]}: its pass has been due since "
            f"{_iso(rem.get('due'))}, and two doorbells to its Conductor ({sent}) brought no pass and no skip. The rule "
            f"is ⚖️ Authority {AUTHORITY} §🏎️; the Conductor may run `oc.sh optimizer start \"{program}\"` or record a "
            "skip. (A script's notice from `oc.sh optimizer sweep`: one per due period, nothing else follows.)")


def _who() -> dict:
    return {"kind": "session", "label": DOORBELL, "reply": None, "fork": False, "manager": False, "stamp": None,
            "program": None, "socket": None}


def _quiet_async(work) -> tuple[int, str]:
    """asyncio.run(work()) with its printing kept → (exit code, the last line it printed)."""
    import asyncio
    import contextlib
    import io
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            code = asyncio.run(work())
    except (Exception, SystemExit) as e:  # noqa: BLE001 — a send path's SystemExit too
        return 1, f"{type(e).__name__}: {' '.join(str(e).split())[:200]}"
    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    return (code if isinstance(code, int) else 1), (lines[-1][:200] if lines else "")


# @beacon[
#   id=oc-optimizer@ring_conductor,
#   slice_labels=opc-basic,opc-addressing,opc-mail,
#   kind=ast,
#   comment=The wall-clock doorbell as one Mail notice to the program's Conductor: fail-closed on Mail.require_live (exit 75 pre-cutover, nothing queued), one closed envelope (system authority · engine actor · system_notice, when now, wake_landed false) → (exit, "M-<n>"); no native dispatch, no second authority and no queue fallback.,
# ]
def ring_conductor(program: str, text: str) -> tuple[int, str]:
    """One notice to the program's Conductor through the mailbox, from the engine's own doorbell. The doorbell changes
    nothing by itself: a pre-cutover mailbox refuses it (exit 75) with nothing queued, and every other failure is
    reported as a line, never raised into the sweep that rang it."""
    from engine.msg import Mail, MailNotLive
    from engine.seats import Seats
    from engine.store import Store
    p = (program or "").strip()
    if p.lower().startswith("program:"):
        p = p.split(":", 1)[1].strip()
    if p.lower().startswith("[ap:") and p.endswith("]"):
        p = f"[ap:{p[4:-1].upper()}]"
    try:
        with Store.open() as store:
            Mail.ensure(store)
            mail = Mail(store, Seats(store))
            mail.require_live()
            row = mail.send(key=f"optimizer:ring:{p}:{uuid.uuid4().hex[:12]}", kind="notice", when="now",
                            sender="engine", recipient=f"program:{p}", program=p, body=text,
                            authority="system", sender_actor="engine", sender_class="system",
                            author_kind="system_notice", wake_landed=False)
        return 0, f"M-{row['id']}"
    except MailNotLive as err:
        return 75, str(err)
    except Exception as e:  # noqa: BLE001 — a doorbell's failure is reported, never raised into its caller
        return 1, f"{type(e).__name__}: {' '.join(str(e).split())[:200]}"


def tell_inbox(text: str) -> tuple[int, str]:
    """One notice to the Manager on duty or the inbox (it rides the batch as every other script's notice), through
    oc_steer.run_manager with this script's sender, as the engine's check and the daily archive send theirs."""
    async def work() -> int:
        import oc_managers
        import oc_steer
        from oc_archive_schedule import local_duty
        who = _who()
        state = local_duty(await oc_managers.manager_state(who=who, env={}))
        args = oc_steer.build_parser().parse_args(["--manager", "--asks", "--file", "-"])
        return await oc_steer.run_manager(args, text, args.manager, who=who, state=state)
    return _quiet_async(work)


def halted() -> str | None:
    """The tripwire's one halt check (oc_tripwire.halt_in_force): a line while its halt stands, else None."""
    try:
        import oc_tripwire
        return oc_tripwire.halt_in_force()
    except Exception:  # noqa: BLE001 — no tripwire, no halt
        return None


class _Lock:
    """One holder at a time (fcntl.flock, non-blocking): `held` is False when another process has it."""

    def __init__(self, path: Path):
        self.path, self.handle, self.held = path, None, False

    def __enter__(self):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+", encoding="utf-8")
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.held = True
        except OSError:
            self.held = False
        return self

    def __exit__(self, *exc):
        self.handle.close()


# @beacon[
#   id=oc-optimizer@sweep,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer sweep [--dry-run], the oc-optimizer.timer's job every 30 minutes: for each program Room.programs(running=True) lists, the doorbell's decision (a program done, halted or sealed by its own record is never rung and never counted active) from Room's work_facts and clock_passes, then its Room.allocator pause (paused/stopped/halted or 0 lines rings nothing); rings the Conductor with one steer labelled Wall-clock doorbell (ring_conductor) or tells the inbox once (tell_inbox), recording each send through mutate_state; then starts the once-over (fleet) when two or more programs are active and the last once-over is six hours old, unless --no-fleet. Starts nothing inside a program; does nothing while the tripwire's halt stands; one sweep at a time (a lock). --dry-run decides and sends nothing.,
# ]
def sweep(now: float | None = None, *, dry_run: bool = False, ring=None, inbox=None, start_fleet=None,
          no_fleet: bool = False) -> dict:
    """→ {state: swept · halted · busy, programs: [{program, action, why, sent}], fleet: {...} | None}. `ring`,
    `inbox` and `start_fleet` (tests) stand in for ring_conductor, tell_inbox and fleet. `no_fleet`: the doorbell only;
    the once-over is never started (its row says so)."""
    now = _now() if now is None else now
    if halt := halted():
        return {"state": "halted", "why": f"{halt}: the doorbell rings nothing while it stands", "programs": []}
    ring, inbox = ring or ring_conductor, inbox or tell_inbox
    with _Lock(STATE / "sweep.lock") as lock:
        if not lock.held:
            return {"state": "busy", "why": "another sweep is running", "programs": []}
        programs, unread = running_programs()
        rows, active = [], []
        for program in programs:
            st = load_state(program)
            facts = program_facts(program)
            if (facts.get("status") == "running"
                    and (facts.get("active_qualifying") or (facts.get("last_active") or 0) >= now - ACTIVE_WITHIN_S)
                    and facts.get("conductor") and not finished_reason(facts)):
                active.append(program)
            action, why, rem = doorbell(st, facts, now)
            row = {"program": program, "name": facts.get("name"), "action": action, "why": why, "sent": None}
            if action != "none" and (pause := paused_by_line(facts.get("allocator"))):
                row.update(action="none", why=f"{pause}: no reminder while it holds")
            elif action != "none" and not dry_run:
                timing = pass_timing(st, facts, now)
                code, said = (ring(program, ring_text(program, facts.get("name"), timing)) if action == "ring"
                              else inbox(inbox_text(program, facts.get("name"), rem)))
                row["sent"] = {"code": code, "said": said}
                if code == 0:
                    def remember(state, action=action, rem=rem):
                        current = state.get("reminders") if isinstance(state.get("reminders"), dict) else {}
                        base = current if current.get("due") == rem.get("due") else rem
                        if action == "ring":
                            state["reminders"] = {**base, "due": rem.get("due"),
                                                  "sent": [*(base.get("sent") or []), now],
                                                  "inbox": base.get("inbox")}
                        else:
                            state["reminders"] = {**base, "due": rem.get("due"), "inbox": now}
                        return state
                    mutate_state(program, remember)
            rows.append(row)
        fleet_row = None
        last = fleet_newest()
        last_at = (last or {}).get("started_at") or 0
        if no_fleet:
            fleet_row = {"action": "none", "why": "switched off (--no-fleet)", "active": active}
        elif len(active) >= 2 and now - last_at >= FLEET_EVERY_S:
            fleet_row = {"action": "would start" if dry_run else "start", "active": active}
            if not dry_run:
                fleet_row["result"] = (start_fleet or fleet)(now)
        elif len(active) >= 2:
            fleet_row = {"action": "none", "why": f"the last once-over {last.get('run')} is under six hours old",
                         "active": active}
        else:
            fleet_row = {"action": "none", "why": f"{len(active)} active program(s): the once-over runs at two or more",
                         "active": active}
    return {"state": "swept", "programs": rows, "fleet": fleet_row, "unread": unread}


# ------------------------------------------------------------------------------- the once-over across programs

FLEET_KIND = "fleet-optimizer"       # its doctrine, agents/memory/fleet-optimizer.md, opens the socket's prompt
FLEET_DOCTRINE = HERE.parent / "agents" / "memory" / f"{FLEET_KIND}.md"
_DEFAULT_FLEET_DOCTRINE = FLEET_DOCTRINE
FLEET_EVERY_S = 6 * 3600


def fleet_runs() -> list[dict]:
    """Every once-over on record, newest first: its run.json with its folder and report (report.md, once written)."""
    out = []
    for path in sorted(FLEET_DIR.glob("FO-*/run.json"), reverse=True) if FLEET_DIR.is_dir() else []:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        report = path.parent / "report.md"
        out.append({**record, "folder": str(path.parent), "report": str(report) if report.exists() else None})
    return out


def fleet_newest() -> dict | None:
    """The newest once-over: {run, folder, report, state, session, started_at}, or None."""
    runs = fleet_runs()
    return runs[0] if runs else None


# @beacon[
#   id=oc-optimizer@fleet_brief,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Composes the fleet once-over brief for the optimizer agent, resolving scripts/oc.sh via published_source.stable_entry.,
# ]
def fleet_brief(run: str, folder: Path, now: float, rows: list[dict], previous: dict | None) -> str:
    """The once-over's brief: its run, the running programs (each one's last pass, hot list and next due, from status),
    where to look, and what the previous once-over reported. fleet_prompt puts its doctrine above it in the socket."""
    oc = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
    before = ("This is the first once-over." if not previous else
              f"The previous once-over: {previous.get('run')}, started {_iso(previous.get('started_at'))}; "
              + (f"its report: {previous['report']}." if previous.get("report")
                 else f"it wrote no report (it was {previous.get('state')})."))
    lines = [f"Once-over {run} · run folder {folder}", f"Now {_iso(now)}. {before}",
             f"Run every oc_* command as {oc} ‹name›; never python on a script.", "",
             "## The running programs (oc.sh optimizer status)"]
    for row in rows:
        t, last = row["timing"], row["timing"].get("last") or {}
        lines.append(f"- {row['program']} · {(_title(row.get('name') or '') or '—')[:100]} · {row.get('kind') or '?'} · "
                     f"pass {t['state']}" + (f" (due {_iso(t['due_at'])})" if t.get("due_at") else "")
                     + f" · last pass {last.get('session') or 'none'}"
                     + f" · {hot_list_text(t) or 'no hot list on record'}")
    lines += ["", "## Where to look",
              f"1. Each program's 🏎️ Wall-clock hot list: its YAML header (schema wallclock-hotlist/1: lines, minutes, "
              "next_check) and its top items.",
              f"2. What runs where: {oc} view --running --records; {oc} meta program \"[ap:ROOT]\" --now; the git "
              "worktrees of the repositories they change (git worktree list, git diff --stat main...HEAD).",
              f"3. What they said to each other: {oc} search, {oc} peek, and their 💬 Q&A and 📨 Steer records.",
              f"4. The passes themselves: {oc} optimizer status (doorbells sent, passes skipped, items unanswered).",
              f"5. Stalled decisions and owed acts are the Docket's: if `{oc} docket list --stalled` exists, read it and "
              "never repeat what it owns.", "",
              f"Write {folder / 'report.md'}; then a short `## Result` in this socket naming it, and end your turn. "
              "Your doctrine, above, says when to tell the inbox."]
    return "\n".join(lines)


# @beacon[
#   id=oc-optimizer@_fleet_busy,
#   slice_labels=opc-optimizer-clock,opc-room-api,
#   kind=ast,
#   comment=Whether the previous once-over still works, from Room's fresh session projection on a daemon thread bounded by META_READ_S; a blocked host read times out without holding Python atexit open.,
# ]
def _fleet_busy(session: str) -> bool:
    """Whether the previous once-over still works, from Room's fresh session projection: starting/open with a live
    phase. No host adapter and no second liveness oracle."""
    def ask() -> bool:
        import session_card
        from engine.room import Room
        room = Room.open()
        try:
            answer = room.session(session, fresh=True)
        finally:
            room.store.close()
        data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
        return data.get("state") in ("starting", "open") and data.get("phase") in session_card.LIVE_PHASES
    from oc_common import call_bounded
    return call_bounded(ask, META_READ_S)


def fleet_home() -> str | None:
    """Where the once-over's socket goes: the current primary Manager Session Dock, the home of every Manager-direct
    quick job (oc_seat.receipt_dock: certain only when the config's primary stamp is the newest session Dock), so no
    standing container is created and the socket is archived with its session. None when it is not certain."""
    import oc_seat
    from oc_common import WorkflowyHTTP, run_bounded

    async def find() -> str | None:
        async with WorkflowyHTTP() as wf:
            return await oc_seat.receipt_dock(wf, oc_seat.manager_session(), deliberate=False)
    try:
        return run_bounded(find, WORKFLOWY_READ_S)
    except Exception:  # noqa: BLE001 — not certain: the once-over waits for the next sweep
        return None


def fleet_prompt(brief: str) -> str:
    """The once-over seat's socket note: its doctrine (agents/memory/fleet-optimizer.md), then its brief."""
    doctrine_path = (
        FLEET_DOCTRINE
        if FLEET_DOCTRINE != _DEFAULT_FLEET_DOCTRINE
        else latest_published_root(__file__) / "agents" / "memory" / f"{FLEET_KIND}.md"
    )
    return ("session_role: WALLCLOCK_OPTIMIZER\n\n" + doctrine_path.read_text(encoding="utf-8").rstrip()
            + "\n\n---\n\n" + brief.rstrip() + "\n")


def fleet_seat(ladders=None, bands=None) -> tuple[dict | None, list[str], str]:
    """The once-over's seat, chosen as a program's pass chooses its own (choose_seat over the wallclock_optimizers
    ladder by the posture's room; no program, so no allocator line closes a family) → (seat or None, passed, posture)."""
    from oc_seat_posture import call_families, read_bands, read_ladders
    if ladders is None:
        ladders = read_ladders()[0]
    at = None
    if bands is None:
        bands, at, _error = read_bands()
    seat, passed = choose_seat(ladders, bands, set(), call_families())
    return seat, passed, at or "now"


# @beacon[
#   id=oc-optimizer@fleet,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer fleet [--dry-run], also started by the sweep every six hours while two or more programs are active (unless sweep --no-fleet): the once-over across programs (design §7). Picks its seat as a program's pass does (fleet_seat → choose_seat over the wallclock_optimizers ladder by room: Sol on a tie, a family at its wall skipped, nothing below frontier: it waits), writes a run folder FO-‹UTC stamp› (run.json, brief.md listing the running programs, never one done, halted or sealed by its own record; the seat writes report.md) under the optimizer's state folder, writes its socket (its doctrine agents/memory/fleet-optimizer.md, then fleet_brief) in the current primary Manager Session Dock (fleet_home; not certain: it waits), and starts the seat through oc_seat.sh quick --row ANALYST.wallclock --no-wait with no program (seat_command / start_seat). Starts nothing while the tripwire's halt stands, another start holds the lock or the previous once-over still runs; a seat that cannot start is its record's failure. --dry-run prints the seat it would choose and the brief.,
# ]
def fleet(now: float | None = None, *, dry_run: bool = False, busy=None, rows=None, ladders=None, bands=None,
          home=None, write=None, start=None) -> dict:
    """One once-over → {state (started · dry run · halted · busy · skipped · waiting · failed), code, reason, run,
    folder, session, seat, brief (a dry run's)}. `busy`, `rows`, `ladders`, `bands`, `home`, `write` and `start`
    (tests) stand in for the previous seat's reading, the programs' status rows, the ladder, the posture, fleet_home,
    write_socket and start_seat."""
    from datetime import datetime, timezone
    now = _now() if now is None else now
    previous = fleet_newest()
    if rows is None:
        running, _why = running_programs()
        rows = [row for row in (program_status(p, now) for p in running) if not row.get("finished")]

    def stamp(at: float) -> str:
        return datetime.fromtimestamp(at, timezone.utc).strftime("FO-%Y%m%d-%H%M%S")
    seat, passed, posture = fleet_seat(ladders, bands)
    chosen = (f"{seat['agent']} ({seat['tier']}, {seat['family']} {seat['band']}; posture {posture})" if seat else None)
    if dry_run:
        folder = FLEET_DIR / stamp(now)
        halt = halted()
        return {"state": "dry run", "code": 0, "run": None, "folder": str(folder), "session": None, "seat": chosen,
                "brief": fleet_brief("FO-… (dry run)", folder, now, rows, previous),
                "reason": (f"would start {chosen}" if seat else f"no rung open ({'; '.join(passed)}): it would wait")
                + (f" · passed over: {'; '.join(passed)}" if seat and passed else "")
                + "; nothing started, nothing written" + (f"; a real run starts nothing now: {halt}" if halt else "")}
    if halt := halted():
        return {"state": "halted", "code": 0, "reason": f"{halt}: no once-over while it stands"}
    if not seat:
        return {"state": "waiting", "code": 0, "reason": f"no rung of {LADDER} is open ({'; '.join(passed)}): the "
                                                         "once-over waits (nothing below frontier)"}
    with _Lock(FLEET_DIR / ".lock") as lock:
        if not lock.held:
            return {"state": "busy", "code": 0, "reason": "another once-over is being started now: nothing started"}
        if previous and previous.get("state") == "running" and previous.get("session"):
            try:
                working = (busy or _fleet_busy)(previous["session"])
            except Exception:  # noqa: BLE001 — unreadable (the host down, the seat gone): the start below says which
                working = False
            if working:
                return {"state": "skipped", "code": 0, "run": previous["run"], "session": previous["session"],
                        "reason": f"the previous once-over {previous['run']} ({previous['session']}) is still "
                                  "working: nothing started"}
        parent = (home or fleet_home)()
        if not parent:
            return {"state": "waiting", "code": 0, "reason": "no certain Manager-Session Dock for its socket (the "
                                                             "config's primary stamp is not the newest session Dock): "
                                                             "the once-over waits for the next sweep"}
        at = now
        while (FLEET_DIR / stamp(at)).exists():
            at += 1
        run = stamp(at)
        folder = FLEET_DIR / run
        folder.mkdir(parents=True, mode=0o700)
        record = {"format": "fleet-optimizer/2", "run": run, "state": "starting", "session": None, "socket": None,
                  "started_at": now, "agent": seat["agent"], "family": seat["family"], "band": seat["band"]}

        def remember() -> None:
            (folder / "run.json").write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        remember()
        brief = fleet_brief(run, folder, now, rows, previous)
        (folder / "brief.md").write_text(brief + "\n", encoding="utf-8")
        try:
            record["socket"] = (write or write_socket)(
                parent, f"🌐 WALL-CLOCK ONCE-OVER · {run} · {seat['agent']}", fleet_prompt(brief), ())
            remember()
            sid, out, code = (start or start_seat)(seat["agent"], record["socket"], None)
        except Exception as error:  # noqa: BLE001 — said in its record and its exit code, never retried
            sid, out, code = None, f"{type(error).__name__}: {' '.join(str(error).split())[:300]}", 1
        if not sid:
            tail = " ".join(" ".join(out.strip().splitlines()[-3:]).split())[:300]
            record.update(state="failed", why=f"the seat did not start (exit {code}): {tail}")
            remember()
            return {"state": "failed", "code": code or 1, "run": run, "folder": str(folder), "session": None,
                    "seat": chosen, "reason": record["why"]}
        record.update(state="running", session=sid)
        remember()
    return {"state": "started", "code": 0, "run": run, "folder": str(folder), "session": sid, "seat": chosen,
            "reason": f"a fresh {seat['agent']} seat, socket {record['socket']}"}


# ------------------------------------------------------------------------------------------------ install

UNITS = ("oc-optimizer.service", "oc-optimizer.timer")   # what install writes, in this order
UNIT_DIR = Path("/etc/systemd/system")


def unit_text(name: str, *, user: str | None = None, home: str | None = None) -> str:
    """One of the optimizer's units as it is installed: the repository's file (scripts/systemd/‹name›) with this user,
    home and launcher filled in, as oc_engine.unit_text fills the engine's (the launcher and repository path are the
    canonical stable entries, never this snapshot's own path)."""
    import pwd
    entry = pwd.getpwuid(os.getuid())
    user, home = user or entry.pw_name, home or entry.pw_dir
    return ((HERE / "systemd" / name).read_text(encoding="utf-8")
            .replace("@OC_SH@", str(stable_entry("scripts/oc.sh", origin=__file__)))
            .replace("@USER@", user).replace("@HOME@", home)
            .replace("@REPO@", str(stable_entry("", origin=__file__))))


def install_commands(unit_dir: Path = UNIT_DIR) -> list[list[str]]:
    """What `install` runs, in order, each through sudo -n: write each unit (tee, chmod 0644), reload, then enable and
    start the timer."""
    commands = []
    for name in UNITS:
        target = unit_dir / name
        commands += [["sudo", "-n", "tee", str(target)], ["sudo", "-n", "chmod", "0644", str(target)]]
    return commands + [["sudo", "-n", "systemctl", "daemon-reload"],
                       ["sudo", "-n", "systemctl", "enable", "--now", "oc-optimizer.timer"]]


# @beacon[
#   id=oc-optimizer@install,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer install [--dry-run]: writes oc-optimizer.service and .timer (the repository's templates in scripts/systemd/, filled with this user, home and launcher) into /etc/systemd/system through sudo -n, reloads, and enables --now the timer (every 30 minutes: oc.sh optimizer sweep), as oc.sh engine install does for the engine's units. A new standing job on Dan's machine: run only on the Manager's or the Desk's word. --dry-run prints the commands and the unit text.,
# ]
def install(*, dry_run: bool = False, run=None) -> int:
    texts = {name: unit_text(name) for name in UNITS}
    commands = install_commands()
    if dry_run:
        for name, text in texts.items():
            print(f"# {UNIT_DIR / name}\n{text}")
        print("would run:\n" + "\n".join("  " + " ".join(c) for c in commands))
        return 0
    run = run or subprocess.run
    for command in commands:
        name = Path(command[-1]).name if command[2] == "tee" else None
        done = run(command, input=texts[name] if name else None, capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            print(f"❌ {' '.join(command)} failed (exit {done.returncode}): "
                  f"{' '.join((done.stderr or done.stdout or '').split())[:300]}")
            return 1
    print("✅ oc-optimizer.timer installed and started: oc.sh optimizer sweep every 30 minutes "
          "(systemctl list-timers oc-optimizer.timer)")
    return 0


def cmd_sweep(*, dry_run: bool = False, as_json: bool = False, no_fleet: bool = False) -> int:
    result = sweep(dry_run=dry_run, no_fleet=no_fleet)
    if as_json:
        print(json.dumps(result, ensure_ascii=False, default=str))
        return 0
    print(f"🏎️ Wall-clock doorbell · {_iso(_now())} · {result['state']}" + (" · dry run: nothing sent" if dry_run else "")
          + (f" · {result['why']}" if result.get("why") else "")
          + (f" · ⚠️ running programs unread: {result['unread']}" if result.get("unread") else ""))
    for row in result["programs"]:
        mark = {"ring": "🔔", "inbox": "📥", "none": "·"}[row["action"]]
        sent = row.get("sent")
        print(f" {mark} {row['program']} · {(_title(row.get('name') or '') or '—')[:60]} · {row['action']} · {row['why']}"
              + (f" · sent: exit {sent['code']} {sent['said']}" if sent else ""))
    fl = result.get("fleet")
    if fl:
        res = fl.get("result") or {}
        print(f" 🌐 once-over: {fl['action']}" + (f" · {fl['why']}" if fl.get("why") else "")
              + (f" · {res.get('state')} {res.get('run') or ''} {res.get('reason') or ''}" if res else "")
              + f" · active: {', '.join(fl.get('active') or []) or 'none'}")
    return 0


def _since_default(program: str) -> int | None:
    """The digest's default --since: the last pass's start in the state file, else None (the first worker's)."""
    start = _start_state(load_state(program).get("last_start"))
    at = start.get("at") if start else None
    return int(at * 1000) if at else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh optimizer", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("start", help="start a wall-clock optimizer pass (clock mode, default: digest, seat, socket, "
                                     "--no-wait start; exit 2 a pass runs, 3 no rung open) or a Tower clearance seat "
                                     "(--mode tower: one combined flight by default, or optional takeoff/landing; no digest, leaves clock state untouched) "
                                     "or the side-channel veto seat (--mode veto: pass or fail on one draft; writes no optimizer state)")
    s.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    s.add_argument("--mode", choices=MODES, default="clock",
                   help="clock (default: wall-clock pass with digest and hot list), tower (specification clearance — one combined flight by default, or optional takeoff/landing; no digest or hot list) "
                        "or veto (the side-channel veto seat on one specification draft or remediation revision, named in --note-file)")
    s.add_argument("--note-file", help="what only the Conductor knows (what comes next, a suspicion), passed verbatim "
                                       "into the prompt; - reads stdin")
    s.add_argument("--agent", help="another frontier seat (a quick-* agent), as a StageConfiguration "
                                   "wallclock_optimizer row or a Brief line names it")
    s.add_argument("--dry-run", action="store_true", help="read and choose only: print the seat, socket and prompt")
    rs = sub.add_parser("resume", help="resume a Tower flight or a side-channel veto seat warm on a new socket whose "
                                       "prompt is composed as a start's (architecture paragraph and SkyView line "
                                       "included); exit 3 when its context is full")
    rs.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    rs.add_argument("--session", required=True, help="the Tower's or veto seat's session id (ses_…, cc-… or agy-…)")
    rs.add_argument("--mode", choices=("tower", "veto"), required=True, help="tower or veto")
    rs.add_argument("--note-file", help="the revised draft by handle and rev, what changed, its author's session id "
                                        "(veto: required, with the `fail` it answers); - reads stdin")
    rs.add_argument("--dry-run", action="store_true", help="print the socket and prompt; write and send nothing")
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
    rl = sub.add_parser("release", help="the operator's recorded word: a pass this program started holds its slot no "
                                        "longer (a seat that cannot settle, as a native pass that died)")
    rl.add_argument("program")
    rl.add_argument("--session", required=True, help="the pass's session id, as status prints it")
    rl.add_argument("--why-file", help="the reason, which status shows; - reads stdin")
    st = sub.add_parser("status", help="each active/due program's last pass, next due, skip and reminders; the fleet's newest run")
    st.add_argument("program", nargs="?")
    st.add_argument("--all", action="store_true", help="include finished, done and sealed programs")
    st.add_argument("--json", action="store_true")
    sw = sub.add_parser("sweep", help="the timer's job: ring an overdue pass's Conductor (two unanswered: the inbox), "
                                      "start the once-over every six hours while two or more programs run")
    sw.add_argument("--dry-run", action="store_true", help="decide and print; send and start nothing")
    sw.add_argument("--json", action="store_true")
    sw.add_argument("--no-fleet", action="store_true", help="the doorbell only: never start the once-over (the "
                                                             "installed unit passes it while the once-over is off)")
    fl = sub.add_parser("fleet", help="start the once-over across programs now (one fresh frontier seat)")
    fl.add_argument("--dry-run", action="store_true", help="print its brief; start and write nothing")
    ins = sub.add_parser("install", help="write and enable oc-optimizer.service and .timer (sudo -n): only on the "
                                         "Manager's or the Desk's word")
    ins.add_argument("--dry-run", action="store_true", help="print the units and the commands; run nothing")
    d = sub.add_parser("digest", help="build the one-file digest a wall-clock optimizer pass reads first")
    d.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    d.add_argument("--since", help="ISO timestamp: steps whose request started at or after it (default: the last "
                                   "pass's start, else the first worker's)")
    d.add_argument("--until", help="ISO timestamp: steps whose request started before it")
    d.add_argument("--out", help="write digest.md/digest.json into this folder instead of the state folder")
    d.add_argument("--json", action="store_true", help="print the digest's JSON instead of its path")
    d.add_argument("--no-cache", action="store_true", help="read every message again (telemetry's cache untouched)")
    bk = sub.add_parser("backfill-state", help="one-time idempotent wallclock-state/2 seed for running programs that "
                                               "lack a state file (Room's clock passes + the hot list header)")
    bk.add_argument("--apply", action="store_true", help="write the seeded files (default: dry run)")
    bk.add_argument("--dry-run", action="store_true", help="read and print only (the default)")
    bk.add_argument("--program", action="append", help='limit to this program handle (repeatable), e.g. "[ap:P]"')
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.verb == "start":
        return cmd_start(_handle(args.program), agent=args.agent, note=_read_text(args.note_file),
                         dry_run=args.dry_run, mode=args.mode)
    if args.verb == "resume":
        return cmd_resume(_handle(args.program), args.session, mode=args.mode, note=_read_text(args.note_file),
                          dry_run=args.dry_run)
    if args.verb == "done":
        return cmd_done(_handle(args.program), args.hot_list, args.next, _read_text(args.why_file))
    if args.verb == "skip":
        return cmd_skip(_handle(args.program), args.until, _read_text(args.why_file), args.clear)
    if args.verb == "release":
        return cmd_release(_handle(args.program), args.session, _read_text(args.why_file))
    if args.verb == "status":
        return cmd_status(_handle(args.program) if args.program else None, args.json, show_all=args.all)
    if args.verb == "sweep":
        return cmd_sweep(dry_run=args.dry_run, as_json=args.json, no_fleet=args.no_fleet)
    if args.verb == "fleet":
        result = fleet(dry_run=args.dry_run)
        if result.get("brief"):
            print(result["brief"] + "\n")
        print(f"🏎️ once-over: {result['state']} · {result.get('run') or '—'} · {result.get('session') or '—'} · "
              f"{result.get('reason')}")
        return int(result.get("code") or 0)
    if args.verb == "install":
        return install(dry_run=args.dry_run)
    if args.verb == "backfill-state":
        if args.apply and args.dry_run:
            ap.error("choose --apply or --dry-run, not both")
        return cmd_backfill(dry_run=not args.apply,
                            programs=[_handle(p) for p in args.program] if args.program else None)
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
