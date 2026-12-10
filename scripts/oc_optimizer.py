#!/usr/bin/env python3
"""oc_optimizer.py — the wall-clock optimizer's scripts: the digest, and the pass's start, end, skip and status.

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh optimizer start "[ap:ROOT]" [--mode clock|tower] [--note-file F] [--agent A] [--dry-run]
    bash …/oc.sh optimizer done "[ap:ROOT]" --hot-list "[ap:H]" --next 3h|none [--why-file F]
    bash …/oc.sh optimizer skip "[ap:ROOT]" --until 2026-12-05T03:00Z|4h|done --why-file F   ·   --clear
    bash …/oc.sh optimizer release "[ap:ROOT]" --session ID --why-file F
    bash …/oc.sh optimizer status ["[ap:ROOT]"] [--json]
    bash …/oc.sh optimizer digest "[ap:ROOT]" [--since 2026-12-03T16:45Z] [--until 2026-12-04T13:40Z] [--json] [--out DIR]
    bash …/oc.sh optimizer sweep [--dry-run] · fleet [--dry-run] · install [--dry-run]

The wall-clock optimizer (design [ap:G6ZET3], [ap:MYMMK5]; manual [ap:3XGMY1]) is a frontier seat the Conductor starts
in two modes: `clock` (default, every few hours to find any way the program could finish sooner) and `tower` (control
tower outside the program clearing mapped-source specifications in one combined flight by default, or optional takeoff
and landing). `start` is the one command: in
clock mode it refuses while a pass runs (exit 2), builds the digest, picks the seat from the `wallclock_optimizers`
ladder (exit 3 when no rung is open), writes the socket and its prompt, starts the seat --no-wait and prints the
background wait. With `--mode tower` it uses the same frontier ladder and `--row ANALYST.wallclock` support stamp,
builds no digest, writes a Tower clearance prompt, leaves clock-mode pass state (`last_start`, `last_done`, `skip`,
`reminders`) and the hot list untouched, and never calls `done` (recorded under `tower_history` so `pass_timing` keeps
clock cadence isolated). Clock passes end with `done`, which says when the next is due; `skip` is the Conductor's
recorded exception; `release` is the operator's word that a pass which cannot settle holds its slot no longer (a native
pass the host shows never ran is released without it); `status` says what is due where. `sweep` is the
oc-optimizer.timer's doorbell (every 30 minutes, installed by `install` on the Manager's or the Desk's word): it reminds
an overdue program's Conductor, tells the inbox after two unanswered reminders, and starts `fleet`, the once-over across
programs, every six hours while two or more programs run. It starts nothing inside a program.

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

from published_source import latest_published_root, stable_entry  # noqa: E402 — after the path line above

STATE = Path(os.environ.get("OC_OPTIMIZER_DIR") or Path.home() / ".local/state/opencode-companion/optimizer")
LAUNCHER = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
KEEP_DIGESTS = 6                      # per program; older digest folders are pruned at each build
GAP_MS = 10 * 60 * 1000               # a primary-idle interval shorter than this is ordinary turn-taking
REPEAT_SESSIONS = 3                   # read or run by at least this many sessions = worth preparing once
# A program's primary sockets: a leg's or unit's RESULT socket (the Toolkit tags each one #prog-result; a quick
# program's root, where its first leg reports, carries the tag too), classified from the current Workflowy cache
# title and tags when resolved (falling back to telemetry's socket_title), never a SUPPORT socket.
PRIMARY_RULE = ("Primary = no parent seat, not on a SUPPORT socket, and an IMPL row (Program Core's `doing` group), "
                "or a RESEARCH or PROSE row (the allocator's other `implementers`) or no known row on a leg or unit "
                "RESULT socket (current Workflowy cache `#prog-result`, else telemetry fallback); every other row is support.")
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


def _is_support_title(heading: str) -> bool:
    """Whether a socket's heading names a SUPPORT socket (e.g. `🔎 SUPPORT · …` or `⚡ QUICK · SUPPORT · …`),
    never matching ordinary prose like `authorized support fix` or `Support native quick aliases`."""
    segments = [re.sub(r"^[^\w]+", "", seg).strip() for seg in heading.split("·")]
    segments = [seg for seg in segments if seg]
    if not segments:
        return False
    first = segments[0]
    candidates = [first]
    if first.casefold() in ("quick", "dispatched", "result", "partial") and len(segments) > 1:
        candidates.append(segments[1])
    for seg in candidates:
        lead = re.split(r"[:—–]|\s+-\s+", seg, maxsplit=1)[0].strip()
        if lead.casefold() in ("support", "support dispatch") or re.match(r"^SUPPORT\b", lead):
            return True
    return False


def primary_socket(session: dict, sockets: dict[str, str] | None = None) -> bool:
    """Whether the session's own socket is one of the program's primary sockets: classifies from the current Workflowy
    cache title and tags in `sockets` when resolved (never trusting a missing or stale telemetry `socket_title`), else
    falls back to telemetry's `socket_title`. Excludes SUPPORT sockets and `#prog-recon`; requires `#prog-result`."""
    heading, tags = _socket_parts(_socket_title(session, sockets))
    if _is_support_title(heading):
        return False
    has_result = any(t in ("prog-result", "prog-result--expand") for t in tags)
    has_recon = any(t == "prog-recon" or t.startswith("prog-recon--") for t in tags)
    return has_result and not has_recon


# @beacon[
#   id=oc-optimizer@primary_reason,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Decides a primary worker from what the session is, never by elimination: no parent seat; never on a SUPPORT socket (checked against the current Workflowy cache title when resolved, else telemetry's socket_title); its codebook row (the launch stamp's, else Program Core's one derived reading of its role words, rules.role_reading) in Program Core's doing group (IMPL) is primary; a RESEARCH or PROSE row (the allocator's other implementers block) or no known row is primary only on a leg or unit RESULT socket (current Workflowy cache #prog-result, not #prog-recon, else telemetry fallback); every other row is support. → (primary, why).,
# ]
def primary_reason(session: dict, parent: str | None, sockets: dict[str, str] | None = None) -> tuple[bool, str]:
    """(primary, why) for one digest session: Program Core's tables (oc_stamp's codebook rows, rules.role_group's doing
    group and rules.role_block's implementers block), using current Workflowy socket titles/tags when resolved."""
    if parent:
        return False, "helper (has a parent seat)"
    from engine.meta.rules import role_block, role_group, role_reading
    role = session.get("role")
    row, derived = role_reading(session.get("row"), None if role in (None, "", "UNKNOWN") else role)
    seen = f"{row}{' (from its role words)' if derived and row != 'unknown' else ''}"
    if role_block(row) != "implementers" and row != "unknown":
        return False, f"support row {seen}"
    heading, _tags = _socket_parts(_socket_title(session, sockets))
    if _is_support_title(heading):
        return False, f"row {seen} on a SUPPORT socket"
    if role_group(row) == "doing":
        return True, f"row {seen}"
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

PROGRAMS = STATE / "programs"         # one small JSON per program: its last pass, the next due, a skip, reminders
FLEET_DIR = STATE / "fleet"           # the once-over's run folders, FO-‹stamp›/
ROW = "ANALYST.wallclock"             # the pass's stamp row (oc_stamp.ROWS): Program Core files it as support
LADDER = "wallclock_optimizers"       # the seat ladders page's ladder for this role ([ap:UM3CSW])
DEFAULT_LADDER = {"preferred": ["sol61-xhigh", "opus55-xhigh"], "acceptable": ["sol61-max", "opus55-max"],
                  "last_resort": []}  # design §4, used only when the page has no such ladder
TIERS = ("preferred", "acceptable", "last_resort")
MODES = ("clock", "tower")
MANUAL = "[ap:3XGMY1]"
FIRST_PASS_AFTER_S = 2 * 3600         # a program's first pass is due once it has run this long
NO_DONE_NEXT_S = 2 * 3600             # a pass that ended without `done` (its seat died): the next is due this long after
NEXT_RANGE_S = (3600, 12 * 3600)      # `done --next` takes 1h–12h, or none
RUNNING_STATES = ("busy", "waiting")  # Program Core's session readings that mean a pass still runs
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
    """A session that is one of the optimizer's own passes: its typed launch row is ANALYST.wallclock."""
    import oc_stamp
    for source in (session, target, (session or {}).get("record") if isinstance(session, dict) else None,
                   (target or {}).get("record") if isinstance(target, dict) else None):
        if not isinstance(source, dict):
            continue
        if source.get("row") == ROW:
            return True
        if (oc_stamp.read_launch_stamp(source) or {}).get("row") == ROW:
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


FINISHED = ("done", "halted", "sealed")   # a program's own record says it has stopped: never rung, never counted


# @beacon[
#   id=oc-optimizer@declared_status,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=A program's own record's status, its sessions' liveness aside: retain Program Core's paused answer before considering its underlying records; otherwise use Program Core's one status rule (engine.meta.rules.program_status) over the view's lifecycle (seal records, program_interface.seal), its 📇 card's current Result and its root's quick_state with no open work, as oc_seal_status.record_finished reads "the record says finished". The doorbell, status and the once-over read it through finished_reason(), so leftover LIVE sessions never make a done, halted or sealed program look running. None while the root is unread and Core has no pause answer.,
# ]
def declared_status(view) -> str | None:
    """The program's own record's status, its sessions' liveness aside: Program Core's one status rule
    (engine.meta.rules.program_status) over the view's lifecycle (the seal records, program_interface.seal), its 📇
    card's current Result and its root's quick_state, with no open work, as oc_seal_status.record_finished reads "the
    record says finished" → sealed · paused · done · halted · running · UNKNOWN. Program Core's paused status wins
    over the underlying record, without re-reading or deciding its pause here; None when the root is not read yet."""
    if getattr(view, "status", None) == "paused":
        return "paused"
    from engine.meta import rules
    records, lifecycle = getattr(view, "records", None), getattr(view, "lifecycle", None)
    if not isinstance(records, dict) and not (lifecycle or {}).get("sealed"):
        return None
    records = records if isinstance(records, dict) else {}
    quick = records.get("quick") if isinstance(records.get("quick"), dict) else {}
    return rules.program_status(lifecycle, open_work=False, card=records.get("card"), quick_state=quick.get("state"))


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


def never_started(record: dict) -> str | None:
    """Why a native pass provably never ran, or None. The host knows its owner gone (no live process: an observed exit,
    or no process witness and no owner lock; known only on a durability-verified record, as oc_agy.socket_occupied
    reads ownership) and its hook counts show SessionStart exactly 0: it never reached its first turn. A missing or
    non-integer count, any other owner or an unverified record is unknown, and the pass stays occupied."""
    coverage = record.get("hook_coverage")
    counts = coverage.get("counts") if isinstance(coverage, dict) else None
    session_start = counts.get("SessionStart") if isinstance(counts, dict) else None
    if (record.get("owner") == "gone" and record.get("durability") == "verified"
            and type(session_start) is int and session_start == 0):
        return "owner gone, never reached SessionStart"
    return None


# @beacon[
#   id=oc-optimizer@native_pass,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Read a recorded native optimizer pass through the existing host adapter until Meta supports that backend. Reuse its socket occupancy owner so attention or unavailable release never hides a live pass; the one exception is a pass that provably never ran (never_started: the host knows its owner gone and SessionStart is 0), released with its reason. Start no recovery or replacement.,
# ]
def native_pass(session: str) -> dict | None:
    """A native pass's host observation, or None for a session owned by Meta's existing backends. `released` says why
    a socket the adapter still reads occupied holds no slot: the pass never ran (never_started)."""
    import oc_agy
    import oc_backend
    if not oc_backend.is_agy_handle(session):
        return None
    row = {"sid": session, "started": None, "state": "unknown", "at": None, "occupied": True}
    try:
        record = oc_agy.state(oc_agy.connect(wait=False), session)
    except oc_backend.SeatError as error:
        return {**row, "error": str(error)}
    if record is None:
        return {**row, "error": "native host has no matched record; release is unknown"}
    occupied = oc_agy.socket_occupied(record)
    released = never_started(record) if occupied else None
    phase = record.get("phase") or "unknown"
    return {**row, "started": record.get("created_at"), "at": record.get("updated_at"), "state": phase,
            "owner": record.get("owner"), "occupied": occupied and not released,
            **({"released": released} if released else {})}


# @beacon[
#   id=oc-optimizer@program_facts,
#   slice_labels=opc-basic,opc-room-api,
#   kind=ast,
#   comment=Acquire canonical program membership, holder and pass session states through Room (room.program, room.holder and room.session) while retaining rich Meta declared_status, activity, lifecycle, timing and native_pass occupancy inputs.,
# ]
def program_facts(program: str, *, fresh: bool = True, known=()) -> dict:
    """Canonical program membership, holder and pass states via Room plus rich Meta declared/activity/lifecycle/timing
    and ``native_pass`` occupancy inputs → {handle, kind, name, status, declared, activity, conductor, lifecycle,
    first_started, last_active, passes: [{sid, started, state, at}] newest first}, or {error, passes: []}."""
    def ask() -> dict:
        import oc_meta
        from engine.meta.rules import program_handle

        def _opt_state(room, data: dict) -> str:
            if not isinstance(data, dict):
                return "unknown"
            r_state, r_phase = data.get("state"), data.get("phase")
            if r_state == "ended" or r_phase == "gone":
                return "ended"
            if r_state not in ("starting", "open", "closed") or r_phase in (None, "unknown"):
                return "unknown"
            if r_phase in ("starting", "running", "recovering"):
                return "busy"
            if r_phase == "waiting":
                return "waiting"
            if r_phase == "attention":
                return "attention"
            if r_phase == "done" and oc_meta._room_watch_wait(room, data):
                return "waiting"
            return "idle"

        native = [row for sid in known if (row := native_pass(sid)) is not None]
        native_ids = {row["sid"] for row in native}
        handle = program_handle(program) or program
        with oc_meta.open_room() as room:
            prog_rows, prog_pages = oc_meta._room_pages(
                lambda cursor: room.program(handle, sessions=True, fresh=fresh, index_only=False, cursor=cursor)
            )
            bad = next(
                (p["error"] for p in prog_pages if p.get("error") and p["error"].get("code") != "unknown_coverage"),
                None,
            )
            if bad is not None:
                raise RuntimeError(bad.get("message") or str(bad))
            prog_data = (prog_pages[0].get("data") or {}) if prog_pages else {}
            canonical = prog_data.get("program") or handle

            holder_ans = room.holder(f"program:{canonical}", fresh=fresh, index_only=False)
            h_err = holder_ans.get("error") or {}
            h_data = holder_ans.get("data") or {}
            if (not h_err and h_data.get("status") == "live" and h_data.get("session")
                    and h_data.get("state") in ("starting", "open", "closed")):
                conductor = {
                    "session": h_data["session"],
                    "number": h_data.get("number"),
                    "state": _opt_state(room, h_data),
                    "phase": h_data.get("phase"),
                    "since": h_data.get("since"),
                    "page": h_data.get("page"),
                }
            else:
                conductor = None

            try:
                rich_view = room.meta.program(canonical)
            except Exception:  # noqa: BLE001 — fall back to compact Room program fields when rich view is absent
                rich_view = None

            member_rows = {r["id"]: r for r in prog_rows if r.get("id") and r["id"] not in native_ids}
            ids = list(dict.fromkeys([
                *(sid for sid, r in member_rows.items() if (r.get("role") or "") == ROW),
                *(k for k in known or () if k and k not in native_ids),
            ]))
            pass_rows = []
            for sid in ids:
                ans = room.session(sid, fresh=fresh, index_only=False)
                err = ans.get("error") or {}
                data = ans.get("data")
                if err.get("code") == "not_found" or not isinstance(data, dict):
                    data = member_rows.get(sid)
                if isinstance(data, dict):
                    st_val = _opt_state(room, data)
                    at_val = (
                        data.get("recency") if data.get("recency") is not None else
                        data.get("state_at") if data.get("state_at") is not None else data.get("created")
                    )
                    pass_rows.append({"sid": data["id"], "started": data.get("created"), "state": st_val, "at": at_val})

            started = [r["created"] for r in member_rows.values() if r.get("created")]
            clock = time.time()
            active = [
                clock if _opt_state(room, r) == "busy" else (
                    r.get("state_at") if r.get("state_at") is not None else (r.get("recency") or r.get("created"))
                )
                for r in member_rows.values()
            ]
            try:
                declared = declared_status(rich_view) if rich_view is not None else None
            except Exception:  # noqa: BLE001 — an unreadable record leaves today's reading in force
                declared = None

            return {
                "handle": getattr(rich_view, "handle", None) or canonical,
                "kind": getattr(rich_view, "kind", None) or prog_data.get("kind"),
                "name": getattr(rich_view, "name", None) or prog_data.get("name"),
                "status": getattr(rich_view, "status", None) or prog_data.get("status"),
                "declared": declared,
                "activity": getattr(rich_view, "activity", None),
                "conductor": conductor,
                "lifecycle": getattr(rich_view, "lifecycle", None),
                "first_started": min(started) if started else None,
                "last_active": max((a for a in active if a), default=None),
                "passes": sorted([*native, *pass_rows], key=lambda p: -(p["started"] or 0)),
            }
    try:
        return _bounded(ask, META_READ_S)
    except Exception as e:  # noqa: BLE001 — an unreadable Program Core is a reading, never a crash
        return {"error": " ".join(str(e).split())[:200] or type(e).__name__,
                "passes": [{"sid": sid, "started": None, "state": "unknown", "at": None, "occupied": True}
                           for sid in known if str(sid).startswith("agy-")]}


# @beacon[
#   id=oc-optimizer@pass_timing,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Share pass timing between status and the doorbell: Program Core's paused status suspends due reporting without changing any stored schedule; otherwise a busy or waiting session or an unreleased native socket keeps the current pass, unless that pass is released (the host shows it never ran, or the operator's release record in the state file names it); finished records never become due. Excludes recorded Tower-mode sessions (tower_history) so Tower passes never block or reset clock cadence. Otherwise honor skip and next settings or the existing two hour first and ended-pass cadence. Carries the newest finished pass's hot list even when a newer start never finished.,
# ]
def pass_timing(st: dict, facts: dict, now: float) -> dict:
    """→ {state, due_at, last, why, running, released, hot_list}: state is paused · running · finished · skipped · none ·
    due · later · unknown. Paused is Program Core's answer; the stored schedule is untouched for unpause.
    `last` is the newest pass on record ({session, started, ended, hot_list, source}), the state
    file's, else Program Core's. `released`: the passes that hold no slot though their reading would, one the host
    shows never ran ({session, by: host, why}; native_pass) or one the operator released ({session, by: operator, at,
    why, read}; cmd_release). `hot_list`: the newest finished pass's ({handle, done_at, session}), kept when a newer
    start never finished."""
    tower = {s.get("session") for s in (st.get("tower_history") or []) if isinstance(s, dict) and s.get("session")}
    passes = [p for p in (facts.get("passes") or []) if p.get("sid") not in tower]
    releases = st.get("releases") if isinstance(st.get("releases"), dict) else {}
    released = []
    for p in passes:
        if isinstance(releases.get(p["sid"]), dict):
            released.append({**releases[p["sid"]], "session": p["sid"], "by": "operator"})
        elif p.get("released"):
            released.append({"session": p["sid"], "by": "host", "why": p["released"]})
    free = {r["session"] for r in released}
    running = next((p for p in passes if p["sid"] not in free
                    and (p.get("state") in RUNNING_STATES or p.get("occupied"))), None)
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
    hot = ({"handle": done["hot_list"], "done_at": done.get("at"), "session": done.get("session")}
           if done.get("hot_list") else None)
    out = {"last": last, "running": running and running["sid"], "released": released, "hot_list": hot}
    if facts.get("status") == "paused":
        return {**out, "state": "paused", "due_at": None,
                "why": "Program Core reads paused; the optimizer schedule is kept until unpause"}
    if running:
        return {**out, "state": "running", "due_at": None,
                "why": f"pass {running['sid']} is {running['state']}"
                + ("; native socket release is not verified" if running.get("occupied") else "")}
    if stopped := finished_reason(facts):
        return {**out, "state": "finished", "due_at": None, "why": stopped}
    skip = st.get("skip") or {}
    if skip and ((skip.get("until_done") and facts.get("status") not in FINISHED)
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
#   comment=Choose a non-Neon wall-clock optimizer within each ladder tier by room; Neon is always excluded even if an editable or cached ladder names it. Unknown quota is not cold or a wall, closed families stay closed, and page order breaks ties. No launchable rung returns None.,
# ]
def choose_seat(ladders: dict | None, bands: dict | None, closed, families: dict[str, str], *,
                agents: Path | None = None) -> tuple[dict | None, list[str]]:
    """Choose a non-Neon seat; return the choice and every rung passed over."""
    from background_seat_policy import is_neon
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
            why = ("Neon forbidden for standing or background work" if is_neon(agent=agent, model=model)
                   else "no quick agent file" if not model else "family unknown" if not family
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


def socket_title(since: float, agent: str, *, mode: str = "clock") -> str:
    """The pass's socket title: clock mode (design §9) or Tower mode (design [ap:MYMMK5] §4)."""
    stamp = time.strftime("%H:%M", time.gmtime(since))
    if mode == "tower":
        return f"⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · {stamp} UTC · {agent}"
    return f"⚡ QUICK · WALL-CLOCK OPTIMIZER · since {stamp} UTC · {agent}"


# @beacon[
#   id=oc-optimizer@compose_prompt,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Composes the Tower-mode or clock-mode optimizer prompt, emitting canonical scripts/oc.sh commands via published_source.stable_entry.,
# ]
def compose_prompt(*, program: str, records: dict, since: float | None = None, until: float | None = None,
                   digest_path: str | None = None, previous: dict | None = None, blocks: list,
                   line_error: str | None, closed, note: str | None, mode: str = "clock") -> str:
    """The pass's socket note: clock mode ([ap:65EZ1F] §7 + specific doubts) or Tower mode ([ap:MYMMK5] §4)."""
    plan = records.get("plan")
    plan_line = (f"the job {plan}" if records.get("quick") else f"ConductorState {plan}") if plan else "none recorded"
    maps = ", ".join(records.get("maps") or []) or (f"see the StageConfiguration {records['stage']}"
                                                     if records.get("stage") else "none recorded")
    newest = next(((where, b) for where, b in reversed(blocks) if isinstance(b, dict)), None)
    if newest:
        line = " ".join(str(newest[1].get("last_line") or json.dumps(newest[1], ensure_ascii=False)).split())[:300]
        alloc = f"{line} (from {newest[0]})"
    else:
        alloc = f"none recorded{f' (unreadable: {line_error})' if line_error else ''}"
    alloc += f" · closed: {', '.join(sorted(closed)) or 'none'}"
    title = _title(records.get("name") or "")
    note_text = note.strip() if note and note.strip() else "nothing"
    if mode == "tower":
        return "\n".join([
            "session_role: WALLCLOCK_OPTIMIZER",
            (f"You are this program's wall-clock optimizer in **Tower mode** (one combined flight by default, or optional takeoff and landing when chosen by the caller — never your choice to split). Read your manual first: {MANUAL} (§6). "
             "You sit outside the program as a control tower: not an audit, no code or specification edits, and no design proposals of your own. "
             "Grill the specification author in `grill-me` frontier rounds using `CODEBASE-DESIGN.md` vocabulary (checking committed ground truth first and pressing the deletion test on the Architecture delta), "
             "and write your clearance ruling (`cleared` or `not cleared`, with unanswered questions and any curation pass ordered or started) in `## Result` of this socket."),
            "",
            f"Program: {program} · {'quick' if records.get('quick') else 'full'} · {title}",
            f"Plan: {plan_line}",
            f"Project Maps: {maps}",
            f"Allocator line: {alloc}",
            f"From the Conductor: {note_text}",
            "",
            f"Run every oc_* command as bash {stable_entry('scripts/oc.sh', origin=__file__)} ‹name›.",
            "End with your clearance ruling (`cleared` or `not cleared`) in `## Result` of this socket; never overwrite the clock-mode `🏎️ Wall-clock hot list` and never call `oc.sh optimizer done`.",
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
                                                          "ap_id": "auto", "tags": list(tags), "record_kind": "socket"})
    j = note_json(reply) or {}
    ap = (j.get("detail") or {}).get("ap_id") or j.get("ap_id")
    if j.get("success") is False or not re.fullmatch(r"\[ap:[A-Z0-9]+\]", str(ap or "")):
        raise RuntimeError(f"the capture returned no AP-ID: {reply[:200]}")
    return ap


def write_socket(parent: str, name: str, content: str, tags=("prog-recon",)) -> str:
    from oc_common import run_bounded
    return run_bounded(lambda: _capture(parent, name, content, tags), WORKFLOWY_READ_S)


def seat_command(agent: str, socket: str, program: str | None, *, script: Path | None = None) -> list[str]:
    """The one start of an optimizer seat: oc_seat.sh quick --row ANALYST.wallclock --no-wait --json, with --program for a
    program's pass and without it for the once-over, which belongs to no program."""
    from background_seat_policy import check_launch
    check_launch(agent=agent, row=ROW)
    return ["bash", str(script or SEAT_SCRIPT), "quick", "--agent", agent, "--socket", socket,
            *(["--program", program] if program else []), "--row", ROW, "--no-wait", "--json"]


def start_seat(agent: str, socket: str, program: str | None) -> tuple[str | None, str, int]:
    """oc_seat.sh quick … --row ANALYST.wallclock --no-wait --json → (its session id, its output, its exit code)."""
    from oc_receipt import split_receipt
    done = subprocess.run(seat_command(agent, socket, program, script=HERE / "oc_seat.sh"), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=SEAT_START_S)
    display, receipt = split_receipt(done.stdout or "")
    out = display + (done.stderr or "")
    session = receipt.get("session") if isinstance(receipt, dict) else None
    return (session if isinstance(session, str) and session else None), out, done.returncode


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
#   comment=Start a clock optimizer or Tower through the same non-Neon frontier ladder; explicit Neon overrides refuse before record reads or writes. Clock mode preserves its single-pass gate digest and cadence; Tower mode records only tower_history and leaves the hot list untouched. Both retain ANALYST.wallclock and dry-run reads only.,
# ]
def cmd_start(program: str, *, agent: str | None = None, note: str | None = None, dry_run: bool = False,
              mode: str = "clock") -> int:
    if mode not in MODES:
        print(f"❌ --mode {mode!r}: choose clock or tower")
        return 2
    from background_seat_policy import check_launch
    try:
        check_launch(agent=agent if not agent or agent.startswith("quick-") else f"quick-{agent}", row=ROW)
    except ValueError as error:
        print(f"❌ {error}")
        return 3
    tower = mode == "tower"
    now = _now()
    st = load_state(program)
    facts, timing = None, None
    if not tower:
        facts = program_facts(program, known=pass_sessions(st))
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
    if tower:
        print(f"🗼 The Tower · wall-clock optimizer · {program} · {'quick' if records['quick'] else 'full'} · "
              f"{_title(records['name'])[:90]}")
    else:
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
    parent = records["working"]["uuid"] if records.get("working") else program
    digest_path, window_since = None, None
    if tower:
        title = socket_title(now, seat["agent"], mode="tower")
        prompt = compose_prompt(program=program, records=records, blocks=blocks, line_error=line_error,
                                closed=closure.families, note=note, mode="tower")
    else:
        previous = timing["last"]
        since = (previous or {}).get("started")
        if dry_run:
            core = re.sub(r"[^0-9A-Za-z]", "", program.replace("[ap:", ""))
            digest_path, window_since = f"{STATE}/{core}/‹stamp›/digest.md", since or facts.get("first_started")
        else:
            path, d = digest(program, int(since * 1000) if since else None)
            digest_path, window_since = str(path), (d["window"]["since"] or 0) / 1000 or since
            print(f"   digest: {digest_path}")
        title = socket_title(window_since or now, seat["agent"])
        prompt = compose_prompt(program=program, records=records, since=window_since, until=now,
                                digest_path=digest_path, previous=previous, blocks=blocks, line_error=line_error,
                                closed=closure.families, note=note)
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
    import oc_doorbell
    bg = oc_doorbell.background_how(oc_doorbell.nearest_runtime(os.environ))
    if tower:
        entry = {"at": now, "session": sid, "socket": socket, "agent": seat["agent"]}
        st["tower_history"] = ([entry] + list(st.get("tower_history") or []))[:20]
        save_state(program, st)
        print(f"🚀 Tower started: {sid} · {seat['agent']} · socket {socket}")
        print(f"🛎️ Collect it beside your wait, {bg}; exit 2 = still running, start the same wait again:\n   {wait_line(sid)}")
        print(f"   Record it as support (quick_state.support, or ConductorState in_flight): the Tower · "
              f"{socket} · {sid}. Its Result carries its clearance ruling (cleared or not cleared); "
              "it leaves the clock-mode hot list and `oc.sh optimizer done` untouched.")
        return 0
    st["last_start"] = {"at": now, "session": sid, "socket": socket, "agent": seat["agent"], "digest": digest_path,
                        "since": window_since}
    st["history"] = ([st["last_start"]] + list(st.get("history") or []))[:20]
    st.pop("skip", None)
    st.pop("reminders", None)
    save_state(program, st)
    print(f"🚀 pass started: {sid} · {seat['agent']} · socket {socket}")
    print(f"🛎️ Collect it beside your wait, {bg}; exit 2 = still running, start the same wait again:\n   {wait_line(sid)}")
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


# @beacon[
#   id=oc-optimizer@cmd_release,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer release "[ap:ROOT]" --session ID --why-file F: the operator's recorded word that one pass this program's state file recorded holds its slot no longer (a seat that cannot settle, as a native pass that died with none of the idle facts its host needs). Reads the pass now; when the host reads it owned (or Program Core busy or waiting) it says so plainly and records the release all the same, so a new pass may run beside it. Writes only the program's state file; status names the release, its time, its reason and that reading.,
# ]
def cmd_release(program: str, session: str, why: str | None) -> int:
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
    facts = program_facts(program, known=known)
    row = next((p for p in facts.get("passes") or [] if p.get("sid") == session), None)
    native = bool(row) and "owner" in row
    if row and row.get("error"):
        read = f"the host could not be read ({row['error']})"
    elif native:
        read = (f"the host read owner {row.get('owner') or 'unknown'} · phase {row.get('state') or 'unknown'}"
                + (f" · {row['released']}" if row.get("released") else " · socket occupied" if row.get("occupied")
                   else ""))
    elif row and not facts.get("error"):
        read = f"Program Core read it {row.get('state') or 'unknown'}"
    else:
        read = f"no reading of it now ({facts.get('error') or 'Program Core lists no such session'})"
    if native and row.get("owner") == "owned":
        print(f"⚠️ the host reads {session} owned now: its native process may still be live, and a new pass may run "
              "beside it. Released on your word all the same.")
    elif row and not native and row.get("state") in RUNNING_STATES:
        print(f"⚠️ Program Core reads {session} {row['state']} now: it may still be working, and a new pass may run "
              "beside it. Released on your word all the same.")
    releases = st.get("releases") if isinstance(st.get("releases"), dict) else {}
    st["releases"] = {sid: record for sid, record in {**releases, session: {"at": now, "why": why, "read": read}}.items()
                      if sid in known}
    save_state(program, st)
    print(f"✅ {program}: pass {session} released at {_iso(now)} ({why[:160]}). It no longer counts as running, so "
          f"the next pass may start. At release, {read}. Add one line to your next DECISION (or quick_state's notes).")
    return 0


def running_programs() -> tuple[list[str], str | None]:
    """The programs Program Core's index reads as running (overview(): no fresh read), or ([], why). Leftover sessions
    can make a finished program read running here, so every consumer (sweep's doorbell and its active count, status,
    fleet's brief) judges each one again by its own record: program_facts' declared status, read by finished_reason."""
    def ask():
        import oc_meta
        return [c.handle for c in oc_meta.open_meta().overview().programs if c.status == "running"]
    try:
        return _bounded(ask, META_READ_S), None
    except Exception as e:  # noqa: BLE001
        return [], " ".join(str(e).split())[:160] or type(e).__name__


def program_status(program: str, now: float) -> dict:
    st = load_state(program)
    facts = program_facts(program, known=pass_sessions(st))
    timing = pass_timing(st, facts, now)
    return {"program": program, "name": facts.get("name"), "status": facts.get("status"), "kind": facts.get("kind"),
            "declared": facts.get("declared"), "finished": finished_reason(facts),
            "timing": timing, "skip": st.get("skip"), "reminders": st.get("reminders"),
            "last_done": st.get("last_done"), "error": facts.get("error")}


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
                               + (" (from Program Core: no state file)" if last.get("source") == "program core" else "")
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


def paused_by_line(blocks: list) -> str | None:
    """Why the program's recorded allocator block keeps it from starting anything (typed ``state`` paused/stopped/halted
    or typed ``lines == 0``), else None. The newest block decides; prose ``last_line`` is never parsed."""
    newest = next((b for _where, b in reversed(blocks or []) if isinstance(b, dict)), None)
    if not newest:
        return None
    state = str(newest.get("state") or "").strip().lower()
    if state in PAUSED_STATES:
        return f"its allocator line's state is {state}"
    lines_val = newest.get("lines")
    if (isinstance(lines_val, int) and not isinstance(lines_val, bool) and lines_val == 0) or str(lines_val) == "0":
        return "its allocator line allows 0 lines"
    return None


# @beacon[
#   id=oc-optimizer@doorbell,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The doorbell's decision for one program (design §5), pure: ring its Conductor, tell the inbox, or nothing and why. Nothing for a program done, halted or sealed by its own record (finished_reason(): the seal, its card's current Result or quick_state, whatever its leftover sessions read); otherwise nothing unless Program Core reads it running with a live Conductor and work in the last 30 minutes, no pass runs, it is not skipped or set to none, and its pass is due and 30 minutes past due. One reminder per 2-hour due period; after two reminders with no pass and no skip, one notice to the inbox, then silence until a pass, a skip or a new due. The allocator-line pause is checked by the sweep after this (a Workflowy read, only for programs this would ring).,
# ]
def doorbell(st: dict, facts: dict, now: float) -> tuple[str, str, dict]:
    """→ (action: ring · inbox · none, why, the reminders record this period would carry)."""
    rem = st.get("reminders") or {}
    if facts.get("error"):
        return "none", f"Program Core unreadable ({facts['error']})", rem
    if stopped := finished_reason(facts):
        return "none", stopped, rem
    if facts.get("status") != "running":
        return "none", f"status {facts.get('status') or 'unknown'}", rem
    conductor = facts.get("conductor") or {}
    if not conductor or conductor.get("state") in (None, "ended", "UNKNOWN") \
            or facts.get("activity") in ("no live Conductor", "UNKNOWN"):
        return "none", "no live Conductor", rem
    if (facts.get("last_active") or 0) < now - ACTIVE_WITHIN_S:
        return "none", "no work in the last 30 minutes", rem
    timing = pass_timing(st, facts, now)
    if timing["state"] != "due":
        return "none", f"{timing['state']}: {timing['why']}", rem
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
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Sends a wall-clock doorbell steer to a program's live Conductor across Claude (run_claude), Antigravity/Neon (run_agy), and OpenCode (run_opencode) via 3-backend dispatch.,
# ]
def ring_conductor(program: str, text: str) -> tuple[int, str]:
    """One steer to the program's live Conductor, labelled `Wall-clock doorbell writes: … (from Wall-clock doorbell,
    not Dan)`: oc_steer's own resolve and send across all three backends, with this script's sender (as the engine's
    check sends with its own)."""
    async def work() -> int:
        import oc_steer
        from engine.meta.rules import backend_of
        from oc_common import oc_sessions
        args = oc_steer.build_parser().parse_args([program, "--asks", "--file", "-"])
        try:
            sessions, error = oc_sessions(), None
        except Exception as e:  # noqa: BLE001 — a Claude or Antigravity Conductor is still steered
            sessions, error = None, str(e)
        session, _root, short, row = await oc_steer.resolve_conductor(program, None, sessions, error)
        backend = session.get("backend") or backend_of(session.get("id"))
        if backend == "claude":
            return await oc_steer.run_claude(args, session, short, row, text, None, who=_who())
        if backend == "antigravity":
            return await oc_steer.run_agy(args, session, short, row, text, None, who=_who())
        return await oc_steer.run_opencode(args, session, short, row, text, None, who=_who())
    return _quiet_async(work)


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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh optimizer sweep [--dry-run], the oc-optimizer.timer's job every 30 minutes: for each program Program Core reads as running, the doorbell's decision (doorbell: a program done, halted or sealed by its own record is never rung and never counted active), then for one it would ring a check of its recorded allocator line (a pause, halt, stop or lines 0 rings nothing); rings the Conductor with one steer labelled Wall-clock doorbell (ring_conductor) or tells the inbox once (tell_inbox), recording each send in the program's state file; then starts the once-over (fleet) when two or more programs are active and the last once-over is six hours old, unless --no-fleet (the installed unit passes it until the once-over can start on the ladder's room check). Starts nothing inside a program; does nothing while the tripwire's halt stands; one sweep at a time (a lock). --dry-run decides and sends nothing.,
# ]
def sweep(now: float | None = None, *, dry_run: bool = False, ring=None, inbox=None, start_fleet=None,
          lines=None, no_fleet: bool = False) -> dict:
    """→ {state: swept · halted · busy, programs: [{program, action, why, sent}], fleet: {...} | None}. `ring`,
    `inbox`, `start_fleet` and `lines` (tests) stand in for ring_conductor, tell_inbox, fleet and allocator_line.
    `no_fleet`: the doorbell only; the once-over is never started (its row says so)."""
    now = _now() if now is None else now
    if halt := halted():
        return {"state": "halted", "why": f"{halt}: the doorbell rings nothing while it stands", "programs": []}
    ring, inbox, lines = ring or ring_conductor, inbox or tell_inbox, lines or allocator_line
    with _Lock(STATE / "sweep.lock") as lock:
        if not lock.held:
            return {"state": "busy", "why": "another sweep is running", "programs": []}
        programs, unread = running_programs()
        rows, active = [], []
        for program in programs:
            st = load_state(program)
            facts = program_facts(program, known=pass_sessions(st))
            if facts.get("status") == "running" and (facts.get("last_active") or 0) >= now - ACTIVE_WITHIN_S \
                    and facts.get("conductor") and not finished_reason(facts):
                active.append(program)
            action, why, rem = doorbell(st, facts, now)
            row = {"program": program, "name": facts.get("name"), "action": action, "why": why, "sent": None}
            if action != "none" and (pause := paused_by_line(lines(program)[0])):
                row.update(action="none", why=f"{pause}: no reminder while it holds")
            elif action != "none" and not dry_run:
                timing = pass_timing(st, facts, now)
                code, said = (ring(program, ring_text(program, facts.get("name"), timing)) if action == "ring"
                              else inbox(inbox_text(program, facts.get("name"), rem)))
                row["sent"] = {"code": code, "said": said}
                if code == 0:
                    if action == "ring":
                        rem = {**rem, "sent": [*(rem.get("sent") or []), now]}
                    else:
                        rem = {**rem, "inbox": now}
                    st["reminders"] = rem
                    save_state(program, st)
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


def _fleet_busy(session: str) -> bool:
    """Whether the previous pass is still occupied: the native host owner (released only for a pass that provably
    never ran, as native_pass reads it), otherwise Program Core."""
    def ask() -> bool:
        if native := native_pass(session):
            return native["occupied"]
        import oc_meta
        view = oc_meta.open_meta().sessions([session], fresh=True).get(session)
        return bool(view and view.state.value in RUNNING_STATES)
    return _bounded(ask, META_READ_S)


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
    at = (load_state(program).get("last_start") or {}).get("at")
    return int(at * 1000) if at else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh optimizer", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("start", help="start a wall-clock optimizer pass (clock mode, default: digest, seat, socket, "
                                     "--no-wait start; exit 2 a pass runs, 3 no rung open) or a Tower clearance seat "
                                     "(--mode tower: one combined flight by default, or optional takeoff/landing; no digest, leaves clock state untouched)")
    s.add_argument("program", help='program root handle, e.g. "[ap:BJZ5G4]"')
    s.add_argument("--mode", choices=MODES, default="clock",
                   help="clock (default: wall-clock pass with digest and hot list) or tower (specification clearance — one combined flight by default, or optional takeoff/landing; no digest or hot list)")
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
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.verb == "start":
        return cmd_start(_handle(args.program), agent=args.agent, note=_read_text(args.note_file),
                         dry_run=args.dry_run, mode=args.mode)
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
