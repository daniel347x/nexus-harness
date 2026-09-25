#!/usr/bin/env python3
"""oc_sessions.py — the managed-sessions snapshot ([ap:HXRRRB]): every OpenCode session, grouped by program.

    python -X utf8 scripts\\oc_sessions.py                      # text view in the console; writes nothing
    python -X utf8 scripts\\oc_sessions.py --to-dock            # + write a fresh snapshot into 📡 OpenCode MANAGED SESSIONS
    python -X utf8 scripts\\oc_sessions.py --program "[ap:B6900D]" [--to-dock]
    python -X utf8 scripts\\oc_sessions.py --to-dock --dry-run  # show what would be written/deleted; write nothing

The shape (program → conductor -NNN → what that conductor started):

    📸 Snapshot · 2026-09-25 07:45 · 4 programs · 227 sessions · 0 busy
    ├─ 🟢 Export/Import [ap:B6900D] · current -001 · 61 sessions · idle · $…
    │  └─ 🎼 -001 · conductor · idle · 2h ago · $… (+$… below)
    │     ├─ 🔧 COMPARATOR A vs B · worker @astra · idle · 3h ago · $…
    │     └─ 🪑 … · seat · …
    └─ ❔ Unattributed · 143 sessions   (counts by name in the note; recent/busy ones as children)

How a session finds its place, in order:
  1. CONDUCTOR — its id is in a program root's `sessions` registry (authoritative); fallback: a top-level
     title `[ap:PROG]-NNN …`.
  2. WORKER    — an OpenCode task child: its parentID chain leads to a conductor. It stays under the conductor
     that started it, even if that conductor has since handed off.
  3. SEAT/WARM — a top-level fork: `metadata.program` + `metadata.conductor_n` (or `conductor_sid`), or a title
     `[ap:PROG]-NNN ▸ seat|warm · …`. Program known but conductor not → under the program, "conductor unknown".
  4. UNATTRIBUTED — everything else: counted by name prefix; busy or recently active ones listed.

--to-dock writes the new snapshot FIRST, then deletes every previous snapshot (direct children of the Dock whose
title starts `📸 Snapshot ·`). Snapshots are transitory — deleted, never completed (Dan, Manager-Session-055).
Nothing else in the Dock is touched. Never hand-edit a snapshot; regenerate it.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (  # noqa: E402
    Workflowy,
    ago,
    ap_core,
    find_yaml_key,
    note_json,
    oc_sessions,
    oc_status,
    program_short_name,
    registry_from_note,
)

MANAGED_DOCK = "f5e26e71-70b4-45b0-9f78-43350f4d850a"   # 📡 OpenCode MANAGED SESSIONS
SNAPSHOT_PREFIX = "📸 Snapshot ·"
SEAT_TITLE_RE = re.compile(r"^\s*\[ap:([A-Z0-9]+)\]-(\d{3})\s*▸\s*(seat|warm)\b", re.I)
CONDUCTOR_TITLE_RE = re.compile(r"^\s*\[ap:([A-Z0-9]+)\]-(\d{3})(?!\s*▸)\b")
SUBAGENT_SUFFIX_RE = re.compile(r"\s*\(@[\w.\-]+ subagent\)\s*$")
RECENT_UNATTRIBUTED_S = 24 * 3600
MAX_UNATTRIBUTED_LISTED = 10
KIND_EMOJI = {"conductor": "🎼", "worker": "🔧", "seat": "🪑", "warm": "🔥", "session": "💬"}


# ----------------------------------------------------------------------------- small helpers


def _t(s: dict, key: str) -> int:
    return int((s.get("time") or {}).get(key) or 0)


def _cost(s: dict) -> float:
    try:
        return float(s.get("cost") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _model(s: dict) -> str:
    m = s.get("model")
    if isinstance(m, dict):
        pid, mid = m.get("providerID"), m.get("id") or m.get("modelID")
        return f"{pid}/{mid}" if pid and mid else (mid or pid or "?")
    return str(m or "?")


def _status(sid: str, status: dict[str, str]) -> str:
    return status.get(sid, "idle")


def _clean_title(title: str) -> str:
    t = SUBAGENT_SUFFIX_RE.sub("", title or "(untitled)").strip()
    return t[:90] + ("…" if len(t) > 90 else "")


def _prefix_key(title: str) -> str:
    """The first word, cut before a numbered segment: 'cache-test-S3' / 'cache-test-T4-use-opus55' → 'cache-test' ·
    'pkg-warm · exportimport · d286…' → 'pkg-warm' · 'D-use  real …' → 'D-use'."""
    first = (title or "(untitled)").strip().split()[0] if (title or "").strip() else "(untitled)"
    head = re.split(r"-[A-Z]?\d", first, maxsplit=1)[0].rstrip("-_·")
    return (head or first)[:40]


def _md_core(v: Any) -> str | None:
    if not v:
        return None
    s = str(v)
    return ap_core(s) or (s if re.fullmatch(r"[A-Z0-9]{6}", s) else None)


# ----------------------------------------------------------------------------- the model


class Node:
    """One session in the view."""

    def __init__(self, s: dict, kind: str):
        self.s = s
        self.kind = kind
        self.children: list[Node] = []

    @property
    def sid(self) -> str:
        return self.s["id"]

    def subtree_cost(self) -> float:
        return sum(c.subtree_cost() + _cost(c.s) for c in self.children)

    def count(self) -> int:
        return 1 + sum(c.count() for c in self.children)

    def busy(self, status: dict[str, str]) -> int:
        return int(_status(self.sid, status) != "idle") + sum(c.busy(status) for c in self.children)

    def last(self) -> int:
        return max([_t(self.s, "updated")] + [c.last() for c in self.children])


class Program:
    def __init__(self, core: str):
        self.core = core
        self.name = f"[ap:{core}]"
        self.sealed = False
        self.registry: dict[str, int] = {}          # sid -> conductor number
        self.max_n = 0
        self.conductors: dict[int, Node] = {}       # number -> conductor node
        self.orphans: list[Node] = []               # seats/warms whose conductor is unknown
        self.read_error = ""

    def nodes(self) -> list[Node]:
        return [self.conductors[n] for n in sorted(self.conductors)] + self.orphans

    def count(self) -> int:
        return sum(n.count() for n in self.nodes())

    def cost(self) -> float:
        return sum(_cost(n.s) + n.subtree_cost() for n in self.nodes())

    def busy(self, status: dict[str, str]) -> int:
        return sum(n.busy(status) for n in self.nodes())

    def last(self) -> int:
        return max([n.last() for n in self.nodes()] or [0])


# @beacon[
#   id=oc_sessions@build_view,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Classify every OpenCode session: conductor (registry) → worker (parentID chain) → seat/warm (metadata or [ap:PROG]-NNN ▸ title) → unattributed.,
# ]
async def build_view(sessions: list[dict], only_program: str | None = None) -> tuple[list[Program], list[dict]]:
    """→ (programs with their session trees, unattributed sessions). Reads each program root once."""
    by_id = {s["id"]: s for s in sessions}

    # which programs? every AP core named by a conductor title, a seat/warm title, or metadata.program
    cores: set[str] = set()
    for s in sessions:
        title = s.get("title") or ""
        m = SEAT_TITLE_RE.match(title) or CONDUCTOR_TITLE_RE.match(title)
        if m:
            cores.add(m.group(1))
        c = _md_core((s.get("metadata") or {}).get("program"))
        if c:
            cores.add(c)
    if only_program:
        want = ap_core(only_program) or only_program
        cores = {c for c in cores if c == want} or {want}

    programs: dict[str, Program] = {c: Program(c) for c in sorted(cores)}
    async with Workflowy() as wf:
        for core, p in programs.items():
            try:
                name_line, note = await wf.read_note(f"[ap:{core}]")
                p.name = program_short_name(name_line, f"[ap:{core}]")
                iface, rows = registry_from_note(note)
                p.sealed = bool((iface or {}).get("seal"))
                for r in rows:
                    n = int(r.get("number") or 0)
                    p.max_n = max(p.max_n, n)
                    if r.get("opencode_session_id"):
                        p.registry[str(r["opencode_session_id"])] = n
            except Exception as e:  # noqa: BLE001
                p.read_error = str(e)[:120]

    # 1 · conductors: registry first, then a top-level `[ap:PROG]-NNN` title
    cond_of: dict[str, tuple[str, int]] = {}
    for core, p in programs.items():
        for sid, n in p.registry.items():
            if sid in by_id:
                cond_of[sid] = (core, n)
    for s in sessions:
        if s["id"] in cond_of or s.get("parentID"):
            continue
        m = CONDUCTOR_TITLE_RE.match(s.get("title") or "")
        if m and m.group(1) in programs:
            cond_of[s["id"]] = (m.group(1), int(m.group(2)))
    nodes: dict[str, Node] = {}
    for sid, (core, n) in cond_of.items():
        node = Node(by_id[sid], "conductor")
        nodes[sid] = node
        programs[core].conductors[n] = node
        programs[core].max_n = max(programs[core].max_n, n)

    # 2 · workers: OpenCode task children, attached along the parentID chain (sub-workers nest)
    def root_conductor(s: dict) -> str | None:
        seen = 0
        cur = s
        while cur.get("parentID") and seen < 20:
            pid = cur["parentID"]
            if pid in cond_of:
                return pid
            cur = by_id.get(pid) or {}
            seen += 1
        return None

    children = [s for s in sessions if s.get("parentID") and s["id"] not in cond_of]
    attributed_workers = {s["id"] for s in children if root_conductor(s)}
    for s in sorted(children, key=lambda s: _t(s, "created")):
        if s["id"] in attributed_workers:
            nodes[s["id"]] = Node(s, "worker")
    for sid in attributed_workers:
        parent = by_id[sid]["parentID"]
        (nodes.get(parent) or nodes[root_conductor(by_id[sid])]).children.append(nodes[sid])

    # 3 · seats and warms: top-level forks, by metadata or `[ap:PROG]-NNN ▸ seat|warm` title
    placed = set(nodes)
    for s in sorted(sessions, key=lambda s: _t(s, "created")):
        if s["id"] in placed or s.get("parentID"):
            continue
        md = s.get("metadata") or {}
        m = SEAT_TITLE_RE.match(s.get("title") or "")
        core = _md_core(md.get("program")) or (m.group(1) if m else None)
        if not core or core not in programs:
            continue
        kind = str(md.get("kind") or (m.group(3).lower() if m else "seat"))
        kind = kind if kind in KIND_EMOJI else "seat"
        n = md.get("conductor_n") or (int(m.group(2)) if m else None)
        if not n and md.get("conductor_sid") in cond_of:
            n = cond_of[md["conductor_sid"]][1]
        if not n and md.get("conductor") in cond_of:            # oc_ask --parent (pre-055 key)
            n = cond_of[md["conductor"]][1]
        node = Node(s, kind)
        nodes[s["id"]] = node
        placed.add(s["id"])
        host = programs[core].conductors.get(int(n)) if n else None
        (host.children if host else programs[core].orphans).append(node)

    for n in nodes.values():
        n.children.sort(key=lambda c: _t(c.s, "created"))
    unattributed = [s for s in sessions if s["id"] not in nodes]
    progs = [p for p in programs.values() if p.nodes() or (only_program and p.core == (ap_core(only_program) or only_program))]
    return progs, ([] if only_program else unattributed)


# ----------------------------------------------------------------------------- rendering


def session_line(node: Node, status: dict[str, str]) -> str:
    s = node.s
    st = _status(node.sid, status)
    st_txt = "🟢 BUSY" if st != "idle" else "idle"
    arch = " · archived" if _t(s, "archived") else ""
    if node.kind == "conductor":
        head = "-???"                                   # the number comes from the registry: conductor_label()
        sub = node.subtree_cost()
        below = f" (+${sub:.2f} below, {node.count() - 1} sessions)" if node.children else ""
        return (f"{KIND_EMOJI['conductor']} {head} · conductor · {st_txt} · {ago(_t(s, 'updated'))} · "
                f"{s.get('agent') or '?'} · ${_cost(s):.2f}{below}{arch} · {node.sid[:12]}")
    who = f" @{s.get('agent')}" if s.get("agent") else ""
    return (f"{KIND_EMOJI.get(node.kind, '•')} {_clean_title(s.get('title') or '')} · {node.kind}{who} · {st_txt} · "
            f"{ago(_t(s, 'updated'))} · ${_cost(s):.2f}{arch} · {node.sid[:12]}")


def conductor_label(p: Program, n: int, node: Node, status: dict[str, str]) -> str:
    return session_line(node, status).replace("-???", f"-{n:03d}", 1)


def session_note(s: dict) -> str:
    md = s.get("metadata")
    bits = [f"sid `{s['id']}`", f"model `{_model(s)}`",
            f"created {datetime.fromtimestamp(_t(s, 'created') / 1000):%Y-%m-%d %H:%M}" if _t(s, "created") else "",
            f"updated {datetime.fromtimestamp(_t(s, 'updated') / 1000):%Y-%m-%d %H:%M}" if _t(s, "updated") else ""]
    if s.get("parentID"):
        bits.append(f"parent `{s['parentID']}`")
    if md:
        bits.append("metadata `" + json.dumps(md, ensure_ascii=False)[:300] + "`")
    return " · ".join(b for b in bits if b) + f"\n\nRead it: `python scripts/oc_peek.py --sid {s['id'][:14]} --index`"


def program_label(p: Program, status: dict[str, str]) -> str:
    b = p.busy(status)
    dot = "🟢" if b else ("🔒" if p.sealed else "⚪")
    cur = f"current -{p.max_n:03d}" if p.max_n else "no registry"
    sealed = " · sealed" if p.sealed else ""
    err = f" · ⚠️ root unreadable ({p.read_error[:40]})" if p.read_error else ""
    return (f"{dot} {p.name} [ap:{p.core}] · {cur} · {p.count()} sessions · "
            f"{f'{b} busy' if b else 'idle'} · last {ago(p.last())} · ${p.cost():.2f}{sealed}{err}")


def to_tree(p: Program, status: dict[str, str]) -> dict:
    def conv(node: Node, label: str | None = None) -> dict:
        d: dict = {"name": label or session_line(node, status), "note": session_note(node.s)}
        if node.children:
            d["children"] = [conv(c) for c in node.children]
        return d

    kids = [conv(p.conductors[n], conductor_label(p, n, p.conductors[n], status)) for n in sorted(p.conductors)]
    if p.orphans:
        kids.append({"name": f"❓ not tied to a conductor session · {len(p.orphans)} seat/warm session(s) of this program",
                     "children": [conv(o) for o in p.orphans]})
    return {"name": program_label(p, status), "children": kids}


def sealed_tree(sealed: list[Program], status: dict[str, str]) -> dict | None:
    """Sealed programs: one line each, no session nodes (their sessions are history, and gc candidates)."""
    if not sealed:
        return None
    kids = []
    for p in sealed:
        rows = [f"-{n:03d} conductor `{p.conductors[n].sid}` · {p.conductors[n].count() - 1} sessions below · "
                f"${_cost(p.conductors[n].s) + p.conductors[n].subtree_cost():.2f}" for n in sorted(p.conductors)]
        kids.append({"name": program_label(p, status),
                     "note": "\n".join(f"- {r}" for r in rows) + "\n\nFull tree: `python scripts/oc_sessions.py --program "
                             f"\"[ap:{p.core}]\"`"})
    total = sum(p.count() for p in sealed)
    cost = sum(p.cost() for p in sealed)
    return {"name": f"🔒 Sealed programs · {len(sealed)} · {total} sessions still on the server · ${cost:.2f}",
            "note": "Finished programs whose OpenCode sessions have not been cleaned up. One line each; "
                    "`--sealed-detail` expands them. These are the natural first `gc` candidates.",
            "children": kids}


def unattributed_tree(rest: list[dict], status: dict[str, str]) -> dict | None:
    if not rest:
        return None
    counts = Counter(_prefix_key(s.get("title") or "") for s in rest)
    newest: dict[str, int] = {}
    for s in rest:
        k = _prefix_key(s.get("title") or "")
        newest[k] = max(newest.get(k, 0), _t(s, "updated"))
    table = ["| sessions | name starts with | last activity |", "|---:|---|---|"]
    for k, c in counts.most_common():
        table.append(f"| {c} | `{k}` | {ago(newest[k])} |")
    now = time.time() * 1000
    listed = [s for s in rest if _status(s["id"], status) != "idle" or (now - _t(s, "updated")) < RECENT_UNATTRIBUTED_S * 1000]
    listed = sorted(listed, key=lambda s: _t(s, "updated"), reverse=True)[:MAX_UNATTRIBUTED_LISTED]
    kids = [{"name": session_line(Node(s, "worker" if s.get("parentID") else "session"), status), "note": session_note(s)}
            for s in listed]
    note = ("Sessions no program claims: tests, probes, plain sessions, pre-055 warms and seats without a program "
            f"stamp. Listed as children: busy ones, or active in the last {RECENT_UNATTRIBUTED_S // 3600}h "
            f"(max {MAX_UNATTRIBUTED_LISTED}).\n\n" + "\n".join(table))
    d: dict = {"name": f"❔ Unattributed · {len(rest)} sessions · {len(counts)} name groups", "note": note}
    if kids:
        d["children"] = kids
    return d


def forest(progs: list[Program], rest: list[dict], status: dict[str, str], sealed_detail: bool) -> list[dict]:
    """The snapshot's children, used by BOTH the console view and the Dock write: live programs in full →
    sealed programs one line each (or in full with --sealed-detail) → Unattributed."""
    live = [p for p in progs if not p.sealed]
    sealed = [p for p in progs if p.sealed]
    out = [to_tree(p, status) for p in live]
    if sealed_detail:
        out += [to_tree(p, status) for p in sealed]
    elif (s := sealed_tree(sealed, status)):
        out.append(s)
    if (u := unattributed_tree(rest, status)):
        out.append(u)
    return out


def print_text(trees: list[dict], total: int, n_programs: int, status: dict[str, str]) -> None:
    def walk(d: dict, depth: int) -> None:
        print("   " * depth + d["name"])
        if depth == 0 and d["name"].startswith("❔"):
            for line in d["note"].splitlines()[2:]:
                print("   " + line)
        for c in d.get("children", []):
            walk(c, depth + 1)

    busy = sum(1 for v in status.values() if v != "idle")
    print(f"{total} sessions on the server · {n_programs} program(s) · {busy} busy")
    print("=" * 100)
    for t in trees:
        walk(t, 0)
        print()


# ----------------------------------------------------------------------------- the Dock write


# @beacon[
#   id=oc_sessions@write_snapshot,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Write-then-delete: etch the new 📸 Snapshot under the MANAGED SESSIONS Dock, then node.delete every older 📸 Snapshot child. Never completes; never touches other children.,
# ]
async def write_snapshot(root: dict, dock: str, dry_run: bool) -> int:
    async with Workflowy() as wf:
        before = await wf.children(dock)
        old = [k for k in before if (k.get("name") or "").startswith(SNAPSHOT_PREFIX)]
        n_nodes = _count_nodes(root)
        if dry_run:
            print(f"DRY RUN — would etch 1 snapshot ({n_nodes} nodes) under {dock[:8]} and delete {len(old)} old one(s):")
            for k in old:
                print(f"   ✗ {k.get('uuid', '')[:8]}  {k.get('name', '')[:100]}")
            return 0
        t0 = time.time()
        reply = await wf.call("node", "etch", {"parent_handle": dock, "nodes": [root]})
        j = note_json(reply) or {}
        if j.get("success") is False:
            print(f"❌ etch failed — old snapshot(s) left in place: {json.dumps(j.get('error'))[:300]}")
            return 1
        new_ids = find_yaml_key(j, "root_node_ids") or []
        new_id = new_ids[0] if isinstance(new_ids, list) and new_ids else None
        print(f"📸 wrote snapshot · {n_nodes} nodes · {time.time() - t0:.0f}s" + (f" · {new_id}" if new_id else ""))
        if not new_id:
            print("⚠️ could not read the new snapshot's id from the etch reply — NOT deleting old snapshots. "
                  f"Reply: {reply[:300]}")
            return 1
        failed = 0
        for k in old:
            if k.get("uuid") == new_id:
                continue
            r = note_json(await wf.call("node", "delete", {"node_handle": k["uuid"]})) or {}
            if r.get("success") is False:
                failed += 1
                print(f"   ⚠️ could not delete old snapshot {k['uuid'][:8]}: {json.dumps(r.get('error'))[:200]}")
            else:
                print(f"   🗑️ deleted old snapshot {k['uuid'][:8]}  {k.get('name', '')[:80]}")
        return 1 if failed else 0


def _count_nodes(d: dict) -> int:
    return 1 + sum(_count_nodes(c) for c in d.get("children", []))


# ----------------------------------------------------------------------------- main


# @beacon[
#   id=oc_sessions@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Entry point of the managed-sessions snapshot: text view by default; --to-dock writes 📡 OpenCode MANAGED SESSIONS ([ap:HXRRRB]).,
# ]
def main() -> int:
    ap = argparse.ArgumentParser(description="managed-sessions snapshot: OpenCode sessions grouped by program")
    ap.add_argument("--to-dock", action="store_true", help="write the snapshot into the MANAGED SESSIONS Dock (replacing the old one)")
    ap.add_argument("--dock", default=MANAGED_DOCK, help="Dock handle (default: 📡 OpenCode MANAGED SESSIONS)")
    ap.add_argument("--program", help="only this program, e.g. [ap:B6900D] (no Unattributed group)")
    ap.add_argument("--dry-run", action="store_true", help="with --to-dock: print what would be written/deleted; write nothing")
    ap.add_argument("--quiet", action="store_true", help="with --to-dock: skip the console view")
    ap.add_argument("--sealed-detail", action="store_true", help="expand sealed programs into their full session trees")
    a = ap.parse_args()

    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"OpenCode unavailable: {e}")
    _, status = oc_status()
    progs, rest = asyncio.run(build_view(sessions, a.program))
    progs.sort(key=lambda p: (-p.busy(status), -p.last()))
    trees = forest(progs, rest, status, a.sealed_detail or bool(a.program))

    if not (a.to_dock and a.quiet):
        print_text(trees, len(sessions), len(progs), status)
    if not a.to_dock:
        return 0

    busy = sum(1 for v in status.values() if v != "idle")
    live = sum(1 for p in progs if not p.sealed)
    scope = f" · {a.program}" if a.program else ""
    root = {
        "name": f"{SNAPSHOT_PREFIX} {datetime.now():%Y-%m-%d %H:%M} · {live} live program(s) · "
                f"{len(progs) - live} sealed · {len(sessions)} sessions · {busy} busy{scope}",
        "note": ("Generated by `scripts/oc_sessions.py --to-dock` (opencode-companion). **Transitory:** the next run "
                 "deletes this snapshot and writes a fresh one. Never edit it by hand; regenerate it.\n\n"
                 "Kinds: 🎼 conductor · 🔧 worker (OpenCode task child) · 🪑 seat (top-level fork doing a worker's "
                 "job) · 🔥 warm (package base) · 💬 plain session. 🟢 = busy right now. Costs are the server's "
                 "`cost` field (USD). Design: [ap:HXRRRB]."),
        "children": trees,
    }
    return asyncio.run(write_snapshot(root, a.dock, a.dry_run))


if __name__ == "__main__":
    sys.exit(main())
