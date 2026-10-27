#!/usr/bin/env python3
"""oc_session.py — SUB-SESSIONS of the Manager Sessions stream: the mechanics only.

A sub-session is a second chat working inside the Manager Sessions system while a primary session is
open (Dan, Manager-Sessions 083-084; spec [ap:5GCCXZ], history [ap:LBFJFX]). This script does the
bookkeeping. The judgment (what to carry, what to let go, what to fold into Residue) stays with the agents.

    oc.sh session setup                    # once: the 🧩 SUB-SESSIONS container + the shared group
    oc.sh session sub [--parent 084] [--topic "…"]   # start one: sub-Dock + its 🟢 page
    oc.sh session list [--all]              # every page: 🟢 live · 🔚 closed · (--all) folded
    oc.sh session resume 084-b              # a NEW chat continuing 084-b: confirm it exists and is valid (read-only)
    oc.sh session tail 084-b                # its uncurated tail (headings only; re-rooted)
    oc.sh session checkpoint 084-b          # a 🔖 subcurated mark inside its sub-Dock
    oc.sh session close 084-b               # 🟢 → 🔚 at its FINAL curation (tail must be empty)
    oc.sh session fold 084-b --merged       # the PRIMARY, after merging: complete the page
    oc.sh session ledgers                   # curation: open items without a fate + latest holds, every Ledger
    oc.sh session ledgers --full            # the full Ledger notes, for a deep read
    oc.sh session ledgers --program [ap:X]  # one program's Ledger (a sub-session's way)

How it hangs together (all verified by the 083 tests in SCRATCH `8e46493e`):
  * Each sub-session gets a local sub-Dock `Manager-Session-NNN-x` INSIDE its parent session Dock, tagged
    #curated--suppress (invisible to the primary's curation tail) and #subcurated--expand (its own universe).
  * ONE shared slice group, family `subcurated`, rooted at Manager Sessions, is ONLY EVER RUN RE-ROOTED at a
    single sub-Dock (`tail` does exactly that). Run globally, one sub-session's checkpoint hides another's
    items (test R4), so never run it globally.
  * Each sub-session keeps ONE page (a `## Residue` and a `## Board` section; single writer: that sub-session)
    in the 🧩 SUB-SESSIONS container at the Manager Sessions root, which carries #curated--suppress.
  * Lifecycle by the page's leading emoji: 🟢 live → 🔚 closed (only at the sub-session's final curation) →
    folded (the primary merged its pointers into Residue and the Board, then completed the page: hidden, kept).
  * Golden rule: a sub-session curates and closes before its chat is archived. Safety net: a 🟢 page stays
    visible at every session start, and ANY session can rescue an orphan (tail → checkpoint → close → fold).
  * The stamp: a sub-session is `NNN-x` (e.g. 084-b). It never writes scripts/.oc_config.json (the primary
    owns it); it passes `--session NNN-x` to oc_steer / oc_seal / oc_seat.

Test overrides (point every command at a miniature Manager Sessions): --root, --primary-family, --sub-family,
--group, --container; `sub` also takes --parent-dock. Run through the launcher, `oc.sh session …`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (  # noqa: E402
    MANAGER_SESSIONS_DOCK,
    Workflowy,
    note_json,
    parse_session_id,
)

PRIMARY_FAMILY = "curated"      # the primary's curation family (group 8d51c010)
SUB_FAMILY = "subcurated"       # the shared sub-session family: deliberately does NOT start with "curated"
GROUP_NAME = "OpenCode | Manager Sessions SUB-SESSION CURATION (re-root only) - DO NOT CHANGE"
CONTAINER_MARK = "🧩 SUB-SESSIONS"
CONTAINER_TOPIC = ("🧩 SUB-SESSIONS — one page per sub-session (its Residue + Board, written only by it): "
                   "🟢 live · 🔚 closed · folded = completed")
LIVE, CLOSED = "🟢", "🔚"

_AP_PREFIX = re.compile(r"^\s*\[ap:[A-Z0-9]+\]\s*")
_SESSION_DOCK = re.compile(r"^Manager-Session-(\d{1,4})(?![\d-])")
_PAGE_ID = re.compile(r"Sub-session\s+(\d{3,4})-([a-z])\b")
_SUB_DOCK_LINE = re.compile(r"\*\*Sub-Dock:\*\*\s*`([0-9a-f]{8}-[0-9a-f-]{27})`")


# ----------------------------------------------------------------------------- small helpers

def bare(name: str) -> str:
    return _AP_PREFIX.sub("", name or "")


def when(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "?"


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


async def jcall(wf: Workflowy, family: str, verb: str, params: dict) -> dict:
    """A Workflowy call whose reply must be JSON with success: true. Raises otherwise (never guesses)."""
    txt = await wf.call(family, verb, params)
    j = note_json(txt)
    if not j or j.get("success") is False or j.get("error"):
        raise SystemExit(f"❌ {family}.{verb} failed: {txt[:400]}")
    return j


async def rows_of(wf: Workflowy, dock: str, include_completed: bool = False) -> list[dict]:
    """Direct children of a Dock (full rows). Falls back to name/uuid only for a plain node."""
    txt = await wf.call("anchor", "dock.peek", {"dock_handle": dock, "detail": "full",
                                                "include_completed": include_completed})
    j = note_json(txt)
    if j and j.get("success") and isinstance(j.get("rows"), list):
        return j["rows"]
    return await wf.children(dock)


def new_uuid(ack: dict) -> str:
    d = ack.get("detail") or {}
    ids = d.get("root_node_ids") or []
    if d.get("uuid"):
        return d["uuid"]
    if ids:
        return ids[0]
    raise SystemExit(f"❌ no node id in the acknowledgement: {json.dumps(ack)[:300]}")


class Ctx:
    def __init__(self, a: argparse.Namespace) -> None:
        self.root = a.root
        self.primary = a.primary_family
        self.sub = a.sub_family
        self.group = a.group
        self.container = a.container

    async def find_container(self, wf: Workflowy, required: bool = True) -> str | None:
        if self.container:
            return self.container
        for r in await rows_of(wf, self.root):
            if CONTAINER_MARK in bare(r.get("name", "")):
                self.container = r["uuid"]
                return self.container
        if required:
            raise SystemExit(f"❌ no '{CONTAINER_MARK}' container at the root — run `oc_session.py setup` first")
        return None

    async def find_group(self, wf: Workflowy, required: bool = True) -> str | None:
        if self.group:
            return self.group
        j = await jcall(wf, "slice_group", "list", {"detail": "full"})
        for g in j.get("slice_groups", []):
            if g.get("short_name") == GROUP_NAME.split("|", 1)[-1].strip() or (
                    g.get("tags") == [self.sub] and (g.get("root_uuid") or "").startswith(self.root[:8])):
                self.group = g["id"]
                return self.group
        if required:
            raise SystemExit(f"❌ no '{self.sub}' slice group — run `oc_session.py setup` first")
        return None

    async def pages(self, wf: Workflowy, include_completed: bool = False) -> list[dict]:
        """Every sub-session page: {id, state, name, uuid, ap_id, modified_at, completed}."""
        out = []
        for r in await rows_of(wf, await self.find_container(wf), include_completed):
            name = bare(r.get("name", ""))
            m = _PAGE_ID.search(name)
            if not m:
                continue
            state = LIVE if name.startswith(LIVE) else CLOSED if name.startswith(CLOSED) else "?"
            if r.get("completed"):
                state = "folded"
            out.append({"id": f"{m.group(1)}-{m.group(2)}", "state": state, "name": name, "uuid": r.get("uuid"),
                        "ap_id": r.get("ap_id"), "modified_at": r.get("modified_at"),
                        "completed": bool(r.get("completed"))})
        return out

    async def page(self, wf: Workflowy, sid: str) -> dict:
        nnn, letter = parse_session_id(sid)
        if not letter:
            raise SystemExit(f"❌ '{sid}' is a primary session number; a sub-session looks like {nnn}-b")
        want = f"{nnn}-{letter}"
        hits = [p for p in await self.pages(wf, include_completed=True) if p["id"] == want]
        if not hits:
            raise SystemExit(f"❌ no page for sub-session {want} in the {CONTAINER_MARK} container")
        live = [p for p in hits if not p["completed"]]
        p = (live or hits)[0]
        _, note = await wf.read_note(p["uuid"])
        m = _SUB_DOCK_LINE.search(note)
        if not m:
            raise SystemExit(f"❌ the page for {want} has no '**Sub-Dock:** `uuid`' line — fix the page by hand")
        p["sub_dock"] = m.group(1)
        return p


# ----------------------------------------------------------------------------- commands

async def cmd_setup(ctx: Ctx, a: argparse.Namespace) -> int:
    async with Workflowy() as wf:
        c = await ctx.find_container(wf, required=False)
        if c:
            print(f"✅ container exists: {c}")
        else:
            desc = (
                "# 🧩 SUB-SESSIONS\n\n"
                "One page per **sub-session** of this stream: a second chat working inside the Manager Sessions "
                "system while a primary session is open. Each page has a `## Residue` and a `## Board` section and "
                "is written **only by its own sub-session**.\n\n"
                "- 🟢 **live**: the sub-session is running. The primary leaves it alone and mentions it in one line.\n"
                "- 🔚 **closed**: set at the sub-session's final curation. The primary folds it: merges its pointers "
                "into Residue and its rows into the Board, then completes the page (`oc_session.py fold`).\n"
                "- Completed pages are folded history: hidden from peeks, kept.\n\n"
                "Every session start peeks this Dock right after Residue. This Dock carries `#curated--suppress`, "
                "so nothing here reaches the primary curation tail. Mechanics: `python -X utf8 "
                "scripts\\oc_session.py --help` in `opencode-companion`. Spec [ap:5GCCXZ].")
            ack = await jcall(wf, "anchor", "dock.create", {
                "topic": CONTAINER_TOPIC, "description": desc, "parent_handle": ctx.root, "local": True,
                "extra_tags": [f"{ctx.primary}--suppress"]})
            c = new_uuid(ack)
            print(f"✅ created the container {c} (#{ctx.primary}--suppress)")
        g = await ctx.find_group(wf, required=False)
        if g:
            print(f"✅ group exists: {g}")
        else:
            ack = await jcall(wf, "slice_group", "create", {
                "name": GROUP_NAME, "root_handle": ctx.root, "tags": [ctx.sub],
                "description": (f"Shared by every sub-session. ONLY EVER RUN RE-ROOTED at ONE sub-Dock "
                                f"(root_handle = the sub-Dock, recent: 'curated', match_scope: 'name', "
                                f"descend_policy: 'all', headings_only: true). Run globally, one sub-session's "
                                f"checkpoint hides another's items (083 test R4). `oc_session.py tail NNN-x` "
                                f"does it right. Sub-Docks carry #{ctx.sub}--expand; checkpoints carry #{ctx.sub}.")})
            g = (ack.get("slice_group") or {}).get("id") or (ack.get("detail") or {}).get("id")
            ctx.group = None
            g = g or await ctx.find_group(wf)
            print(f"✅ created the group {g} (family {ctx.sub})")
    return 0


async def cmd_sub(ctx: Ctx, a: argparse.Namespace) -> int:
    async with Workflowy() as wf:
        container = await ctx.find_container(wf)
        # the parent session Dock
        if a.parent_dock:
            parent_uuid, parent_name = a.parent_dock, None
            for r in await rows_of(wf, ctx.root):
                if (r.get("uuid") or "").startswith(a.parent_dock[:8]):
                    parent_uuid, parent_name = r["uuid"], bare(r.get("name", ""))
            m = _SESSION_DOCK.match(parent_name or "")
            if not m:
                raise SystemExit("❌ --parent-dock must be a Manager-Session-NNN Dock directly under the root")
            nnn = f"{int(m.group(1)):03d}"
        else:
            sessions = {}
            for r in await rows_of(wf, ctx.root):
                m = _SESSION_DOCK.match(bare(r.get("name", "")))
                if m:
                    sessions[int(m.group(1))] = r
            if not sessions:
                raise SystemExit("❌ no Manager-Session-NNN Dock at the root to hang a sub-session from")
            want = int(parse_session_id(a.parent)[0]) if a.parent else max(sessions)
            if want not in sessions:
                raise SystemExit(f"❌ no Manager-Session-{want:03d} Dock at the root (archived? pass --parent-dock)")
            parent_uuid, nnn = sessions[want]["uuid"], f"{want:03d}"
        # the next letter: the parent's existing sub-Docks AND every page ever made for this parent
        used = set()
        for r in await rows_of(wf, parent_uuid, include_completed=True):
            m = re.match(rf"^Manager-Session-{nnn}-([a-z])\b", bare(r.get("name", "")))
            if m:
                used.add(m.group(1))
        used |= {p["id"].split("-")[1] for p in await ctx.pages(wf, include_completed=True)
                 if p["id"].startswith(nnn + "-")}
        if a.letter:
            letter = a.letter.lower()
            if letter in used:
                raise SystemExit(f"❌ {nnn}-{letter} already exists")
        else:
            free = [c for c in "abcdefghijklmnopqrstuvwxyz" if c not in used]
            if not free:
                raise SystemExit("❌ no letters left")
            letter = free[0]
        sid = f"{nnn}-{letter}"
        topic = f" — {a.topic}" if a.topic else ""
        if a.dry_run:
            print(f"(dry run) would create sub-Dock Manager-Session-{sid}{topic} under {parent_uuid} and its page "
                  f"in {container}")
            return 0
        # 1) the sub-Dock
        ack = await jcall(wf, "anchor", "dock.create", {
            "topic": f"Manager-Session-{sid}{topic}",
            "description": (f"Sub-session {sid} of Manager-Session-{nnn}: its captures go here. Its Residue + "
                            f"Board page is in the {CONTAINER_MARK} container at the Manager Sessions root. "
                            f"Suppressed from the primary curation tail; curated only by "
                            f"`oc_session.py tail {sid}`."),
            "parent_handle": parent_uuid, "local": True,
            "extra_tags": [f"{ctx.primary}--suppress", f"{ctx.sub}--expand"]})
        sub_dock = new_uuid(ack)
        # 2) its page
        content = (
            f"# 🧩 Sub-session {sid}\n\n"
            f"*Started {now()} inside Manager-Session-{nnn}{topic}. Written only by this sub-session. The "
            f"primary session never edits it; it folds it once the page shows {CLOSED}.*\n\n"
            f"- **Sub-Dock:** `{sub_dock}` (Manager-Session-{sid}; every capture goes there)\n"
            f"- **Stamp:** `--session {sid}` on every `oc_steer` / `oc_seal` / `oc_seat` call "
            f"(never write it to `.oc_config.json`)\n"
            f"- **Tail:** `oc.sh session tail {sid}` · **checkpoint** · **close** (final)\n\n"
            f"## Residue\n\n"
            f"*Current focus, active items, cautions: what the primary merges into Residue when it folds this "
            f"page.*\n\n(nothing yet)\n\n"
            f"## Board\n\n"
            f"*Programs or OpenCode sessions this sub-session seeds or follows, in the Board's own row shape. "
            f"The primary merges them into the Board when it folds this page.*\n\n(none)\n")
        ack = await jcall(wf, "anchor", "point.capture", {
            "parent_handle": container, "ap_id": "auto", "content": content,
            "name": f"{LIVE} Sub-session {sid} · Residue + Board (written only by {sid}){topic}"})
        page_ap = (ack.get("detail") or {}).get("ap_id")
        print(f"✅ sub-session {sid} started")
        print(f"   sub-Dock : {sub_dock}  (Manager-Session-{sid}, inside Manager-Session-{nnn})")
        print(f"   page     : {page_ap}  {new_uuid(ack)}  ({CONTAINER_MARK})")
        print(f"   stamp    : --session {sid}")
    return 0


async def cmd_list(ctx: Ctx, a: argparse.Namespace) -> int:
    async with Workflowy() as wf:
        pages = await ctx.pages(wf, include_completed=a.all)
    if not pages:
        print("(no sub-session pages" + ("" if a.all else " live or closed; --all shows folded ones") + ")")
        return 0
    order = {LIVE: 0, CLOSED: 1, "?": 2, "folded": 3}
    for p in sorted(pages, key=lambda p: (order.get(p["state"], 9), p["id"])):
        label = {LIVE: "🟢 live  ", CLOSED: "🔚 closed", "folded": "✓ folded"}.get(p["state"], "? unknown")
        print(f"{label}  {p['id']:<7} {p.get('ap_id') or '':<12} last touched {when(p['modified_at'])}  "
              f"· {p['name'][:90]}")
    return 0


# @beacon[
#   id=oc_session_resume@0,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=`resume NNN-x`: a NEW chat taking over an existing sub-session confirms it exists and is valid (page found and live, sub-Dock present and named for it), then prints its handles, stamp and uncurated-tail count. Read-only: never creates, never flips an emoji.,
# ]
async def cmd_resume(ctx: Ctx, a: argparse.Namespace) -> int:
    """Confirm a sub-session can be taken over by a new chat. Writes nothing."""
    async with Workflowy() as wf:
        p = await ctx.page(wf, a.id)
        sid = p["id"]
        try:
            dock_name, _ = await wf.read_note(p["sub_dock"])
        except Exception as e:  # noqa: BLE001
            raise SystemExit(f"❌ {sid}: its page names sub-Dock {p['sub_dock']}, which cannot be read ({e})")
        if f"Manager-Session-{sid}" not in dock_name:
            raise SystemExit(f"❌ {sid}: sub-Dock {p['sub_dock'][:8]} is not named Manager-Session-{sid} "
                             f"(it reads: {dock_name[:100]})")
        n = _tail_items(await _tail_text(wf, ctx, p["sub_dock"]))
    page = p.get("ap_id") or p["uuid"]
    if p["state"] == "folded":
        raise SystemExit(f"❌ {sid} was folded by the primary (its page is completed): it cannot be resumed. "
                         f"Start a fresh sub-session with `oc.sh session sub` instead.")
    if p["state"] == CLOSED:
        print(f"⚠️  {sid} is 🔚 closed, not folded. If the work continues, reopen it first: change the page's "
              f"leading {CLOSED} back to {LIVE} (node.update_emoji on {page}).")
    elif p["state"] != LIVE:
        print(f"⚠️  {sid}: the page's state is unclear (name: {p['name'][:80]})")
    else:
        print(f"✅ {sid} is 🟢 live and valid: you may take it over")
    print(f"   page     : {page}  ({p['uuid']}; last touched {when(p['modified_at'])})")
    print(f"   sub-Dock : {p['sub_dock']}  ({dock_name[:80]})")
    print(f"   stamp    : --session {sid}   (never write .oc_config.json)")
    print(f"   tail     : {n} uncurated item(s)  (`oc.sh session tail {sid}`)")
    print("   next     : read the primary's Residue and Board, then this page in full (its Residue and Board "
          "sections are now yours), then the tail headings; read the Anchor Points they point at as needed")
    return 0


async def _tail_text(wf: Workflowy, ctx: Ctx, sub_dock: str) -> str:
    return await wf.call("glimpse", "run", {
        "group_handle": await ctx.find_group(wf), "root_handle": sub_dock, "recent": "curated",
        "match_scope": "name", "descend_policy": "all", "headings_only": True})


def _tail_items(txt: str) -> int:
    return sum(1 for ln in txt.splitlines() if ln.startswith("##"))


async def cmd_tail(ctx: Ctx, a: argparse.Namespace) -> int:
    async with Workflowy() as wf:
        p = await ctx.page(wf, a.id)
        txt = await _tail_text(wf, ctx, p["sub_dock"])
    n = _tail_items(txt)
    print(f"# uncurated tail of sub-session {p['id']} (sub-Dock {p['sub_dock'][:8]}; page {p.get('ap_id')}): "
          f"{n} item(s)\n")
    print(txt if n else "(empty: nothing captured since the last checkpoint)")
    return 0


async def cmd_checkpoint(ctx: Ctx, a: argparse.Namespace) -> int:
    async with Workflowy() as wf:
        p = await ctx.page(wf, a.id)
        ack = await jcall(wf, "anchor", "point.capture", {
            "parent_handle": p["sub_dock"], "content": "",
            "name": f"🔖 {ctx.sub} · {now()} · sub-session {p['id']} · page → {p.get('ap_id') or p['uuid']}",
            "tags": [ctx.sub]})
    print(f"✅ checkpoint {new_uuid(ack)} in sub-session {p['id']}'s sub-Dock (#{ctx.sub})")
    return 0


async def cmd_close(ctx: Ctx, a: argparse.Namespace) -> int:
    async with Workflowy() as wf:
        p = await ctx.page(wf, a.id)
        if p["state"] != LIVE and not a.force:
            raise SystemExit(f"❌ {p['id']} is '{p['state']}', not 🟢 live (--force to close anyway)")
        n = _tail_items(await _tail_text(wf, ctx, p["sub_dock"]))
        if n and not a.force:
            raise SystemExit(f"❌ {p['id']} still has {n} uncurated item(s): curate, `checkpoint`, then close "
                             f"(--force to close anyway)")
        await jcall(wf, "node", "update_emoji", {"node_handle": p["uuid"], "emoji": CLOSED})
    print(f"✅ {p['id']} closed (🟢 → 🔚). The primary folds it at its next curation: merge the page's Residue and "
          f"Board sections, then `oc_session.py fold {p['id']} --merged`.")
    return 0


async def cmd_fold(ctx: Ctx, a: argparse.Namespace) -> int:
    if not a.merged:
        raise SystemExit("❌ fold completes the page, so merge first: carry its live Residue pointers into Residue and "
                         "its Board rows into the Board, then re-run with --merged")
    async with Workflowy() as wf:
        p = await ctx.page(wf, a.id)
        if p["completed"]:
            print(f"(already folded: {p['id']})")
            return 0
        if p["state"] != CLOSED and not a.force:
            raise SystemExit(f"❌ {p['id']} is '{p['state']}', not 🔚 closed. A live sub-session is left alone; an "
                             f"orphan is rescued with tail → checkpoint → close → fold (--force skips this check)")
        await jcall(wf, "node", "complete", {"node_handle": p["uuid"]})
    print(f"✅ {p['id']} folded: its page is completed (hidden from peeks, kept as history)")
    return 0


# ----------------------------------------------------------------------------- ledgers (a convenience)

# Heading ids are SHORT by default ([ap:0M6VP8]): 8-hex, lengthened just
# enough to be unique; full_uuids renders print the full 36. Accept 8-36.
_HEAD = re.compile(r"^(#+)\s+\[([0-9a-f-]{8,36})\]\s+(.*?)(?:\s+▸(\d+|\?)(?:\s+·.*)?)?\s*$")
_LEDGER_TAG = re.compile(r"(?:^|\s)#prog-ledger(?=\s|$)")
_ITEM_ID = re.compile(r"([A-Z][A-Z0-9_-]*?)(\d+)", re.I)


def _ledger_text(text: str, limit: int = 0) -> str:
    """One display line; only summaries/titles are cropped, never hold conditions."""
    text = " ".join(text.replace(r"\|", "|").split())
    return text if not limit or len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _ledger_plain(text: str) -> str:
    return text.strip().strip("*_` ")


def _ledger_lines(note: str) -> list[str]:
    """Ignore fenced examples, not the conductor's actual rows or curation history."""
    lines, fence = [], None
    for line in note.splitlines():
        m = re.match(r"^\s*(`{3,}|~{3,})", line)
        if m:
            mark = m.group(1)
            if fence is None:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence):
                fence = None
        elif fence is None:
            lines.append(line)
    return lines


def _ledger_rows(lines: list[str]) -> list[dict]:
    """Read named columns (including escaped pipes), plus the older middle-dot row form."""
    rows, columns = {}, None
    for line in lines:
        if line.lstrip().startswith("|"):
            cells = [s.strip() for s in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            names = [_ledger_plain(c).lower() for c in cells]
            if "id" in names and "status" in names:
                columns = names
                continue
            if columns is None or len(cells) != len(columns):
                continue
            row = dict(zip(columns, cells))
            item_id = _ledger_plain(row["id"]).split()[0] if row["id"] else ""
            kind = row.get("type", row.get("kind", "?"))
            summary = row.get("summary", row.get("class", ""))
            status = row["status"]
        else:
            # Before tables, Ledgers used: CF-1 · TYPE · class · ... · status: open.
            parts = line.split(" · ")
            if len(parts) < 4 or not parts[-1].lower().startswith("status:"):
                continue
            item_id, kind, summary = parts[:3]
            status = parts[-1].partition(":")[2].strip()
        if _ITEM_ID.fullmatch(item_id):
            rows[item_id] = {"id": item_id, "kind": kind, "summary": summary, "status": status}
    return list(rows.values())


def _ledger_references(subject: str, rows: list[dict]) -> set[str]:
    """Match actual row prefixes, including older CF-S07-O1 / CF-A01 identities."""
    known = [(row["id"], _ITEM_ID.fullmatch(row["id"])) for row in rows]
    found = set()
    for prefix in {identity.group(1).lower() for _, identity in known}:
        label = re.escape(prefix)
        refs = re.compile(r"(?<![A-Z0-9_-])" + label + r"(\d+)"
                          r"(?:\s*(?:\.\.|[–—-])\s*(?:" + label + r")?(\d+))?"
                          r"(?![A-Z0-9_-])", re.I)
        for m in refs.finditer(subject):
            lo, hi = int(m[1]), int(m[2] or m[1])
            for item_id, identity in known:
                if identity.group(1).lower() == prefix and lo <= int(identity.group(2)) <= hi:
                    found.add(item_id)
    return found


def _ledger_fates(lines: list[str], rows: list[dict]) -> dict[str, str]:
    """Last physical disposition wins, including old closures outside a Curation heading."""
    fates, curation_depth = {}, None
    for line in lines:
        heading = re.match(r"^(#{1,6})\s+(.+)", line)
        if heading:
            depth, title = len(heading.group(1)), _ledger_plain(heading.group(2))
            if re.match(r"curation\b", title, re.I):
                curation_depth = depth
            elif curation_depth is not None and depth <= curation_depth:
                curation_depth = None
            continue
        text = _ledger_plain(re.sub(r"^\s*[-*+]\s+", "", line))
        # Old records also used "CF-2 — closed at curation ..." or a single
        # "closed at curation · actor · date · CF-2, CF-3 ..." below the table.
        old = re.match(r"^(.*?)\bclosed at curation\b(.*)$", text, re.I)
        if old and (not old.group(1).strip() or _ITEM_ID.match(old.group(1))):
            subject = old.group(1).strip() or old.group(2)
            for item_id in _ledger_references(subject, rows):
                fates[item_id] = "forgotten"
            continue
        if curation_depth is None:
            continue
        fields = [s.strip() for s in text.split(" · ", 4)]
        if len(fields) < 2 or _ledger_plain(fields[1]).lower() not in ("curated", "re-opened", "reopened"):
            continue
        fate = fields[4] if len(fields) == 5 else ""
        for item_id in _ledger_references(fields[0], rows):
            fates[item_id] = fate
    return fates


# @beacon[
#   id=oc-session@ledger_curation_items,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Deterministic curation from named status columns and append-only fates; stable simple/qualified item ids and list/range subjects; latest re-fates win and hold conditions stay whole.,
# ]
def ledger_curation_items(note: str) -> list[dict]:
    """Open by the conductor's status with no current fate, plus every latest hold.

    Simple and older qualified ids keep their existing spellings. Curation
    history is ordered by position, not by date. A re-open without a
    replacement fate removes the earlier fate. Closed/discharged table rows can
    still have a hold: it is the Manager who decides whether its condition is met.
    """
    lines = _ledger_lines(note)
    rows = _ledger_rows(lines)
    fates = _ledger_fates(lines, rows)
    out = []
    for row in rows:
        fate = fates.get(row["id"], "")
        if re.match(r"^hold\b", _ledger_plain(fate), re.I):
            out.append({**row, "curation": _ledger_text(fate)})
        elif not fate and re.search(r"\b(?:open|re-opened|reopened)\b", row["status"], re.I):
            out.append({**row, "curation": "needs fate · " + _ledger_text(row["status"])})
    return out


def _ledger_handle(name: str, fallback: str) -> str:
    m = re.search(r"\[ap:[A-Z0-9]+\]", name)
    return m.group(0) if m else fallback


def _ledger_program(name: str) -> str:
    return _ledger_text(re.sub(r"\s+#\S+", "", bare(name)), 100)


async def _all_ledgers(wf: Workflowy, ctx: Ctx) -> list[dict]:
    """Every Ledger the #prog-ledger slice finds, with its parent program name and handle."""
    txt = await wf.call("lightning_rod", "render_tags", {
        "root_handle": ctx.root, "tags": ["prog-ledger"], "postfix_policy": "slice", "match_scope": "name",
        "descend_policy": "all", "headings_only": True})
    out, stack = [], {}
    for ln in txt.splitlines():
        m = _HEAD.match(ln)
        if not m:
            continue
        depth, uuid, name, kids = len(m.group(1)), m.group(2), m.group(3), m.group(4)
        stack[depth] = (uuid, name)
        if _LEDGER_TAG.search(name):
            root, program = stack.get(depth - 1, ("?", "?"))
            out.append({"uuid": uuid, "name": name, "program": program, "root": root,
                        "kids": None if kids in (None, "?") else int(kids)})
    return out


async def _program_ledger(wf: Workflowy, handle: str) -> list[dict]:
    """The program root's direct child(ren) whose title contains 'Ledger'."""
    prog, _ = await wf.read_note(handle)
    prog = re.sub(r"^\[name:[^\]]*\]\s*", "", prog)
    rows = [r for r in await rows_of(wf, handle) if "ledger" in bare(r.get("name", "")).lower()]
    return [{"uuid": r["uuid"], "name": r.get("name", ""), "program": prog, "root": handle,
             "kids": None} for r in rows] or [
        {"uuid": None, "name": None, "program": prog, "root": handle}]


# @beacon[
#   id=oc-session@cmd_ledgers,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Every slice Ledger or --program roots: compact open-without-fate and latest-hold lines by default; --full keeps whole notes and unusual child pointers; always prints Ledger and program handles.,
# ]
async def cmd_ledgers(ctx: Ctx, a: argparse.Namespace) -> int:
    async with Workflowy() as wf:
        if a.program:
            found = []
            for h in a.program:
                found += await _program_ledger(wf, h)
        else:
            found = await _all_ledgers(wf, ctx)
        scope = "program(s) " + ", ".join(a.program) if a.program else "every open Ledger (#prog-ledger slice)"
        print(f"# Ledgers: {scope} · {len([f for f in found if f['uuid']])} found\n")
        if not a.full:
            print("Open without a fate + latest holds. Read the Ledger before node.edit; --full prints whole notes.\n")
        else:
            print("Curate an open item by appending ONE line to the Ledger's `## Curation` list with node.edit "
              "(read the note first): `- CF-nn · curated · Manager-Session-NNN · <date> · <fate>`, fate = "
              "forgotten · ‹why› | promoted → [ap:X] | hold · until ‹condition›. Never edit a row, a status "
              "or the conductor's text. A Ledger another session is working on may be left; either is fine.\n")
        for f in found:
            if not f["uuid"]:
                print(f"## ⚠️ no Ledger child under {f['program']} ({f['root']})\n\n"
                      "(A program with `fixtures: root-note` keeps its Ledger items, if any, in the root's own "
                      "note: node.read it.)\n")
                continue
            name, note = await wf.read_note(f["uuid"])
            name = re.sub(r"^\[name:[^\]]*\]\s*", "", name)
            if not a.full:
                label = (f"Ledger {_ledger_handle(name, f['uuid'])} · "
                         f"program {_ledger_handle(f['program'], f['root'])} ({_ledger_program(f['program'])})")
                items = ledger_curation_items(note)
                if not items:
                    print(f"{label}: nothing to curate\n")
                else:
                    print(f"## {label}")
                    for item in items:
                        print(f"- {item['id']} · {_ledger_text(item['kind'])} · "
                              f"{_ledger_text(item['summary'], 120)} · {item['curation']}")
                    print()
                continue
            print(f"## {name}\n\n- node: `{f['uuid']}`\n- program: {f['program']} ({f['root']})\n")
            print(note.strip() or "(empty note)")
            kids = f["kids"]
            if kids is None or kids > 0:
                sub = await wf.children(f["uuid"])
                if sub:
                    print("\n**Children of this Ledger** (unusual; node.read each if relevant):")
                    for r in sub:
                        print(f"- `{r['uuid']}` {r['name']}")
            print("\n---\n")
    return 0


# ----------------------------------------------------------------------------- CLI

# @beacon[
#   id=oc-session@main,
#   role=main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Manager sub-session mechanics and deterministic Ledger curation views: ledgers shows open items without a fate and latest holds; --full prints whole notes; --program scopes roots. Judgment stays with the agents.,
# ]
def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=MANAGER_SESSIONS_DOCK, help="the Manager Sessions Dock (tests: a miniature)")
    ap.add_argument("--primary-family", default=PRIMARY_FAMILY)
    ap.add_argument("--sub-family", default=SUB_FAMILY)
    ap.add_argument("--group", help="the shared sub-session group (default: found by name)")
    ap.add_argument("--container", help=f"the {CONTAINER_MARK} container (default: found at the root)")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("setup", help="create the container and the shared group if missing").set_defaults(fn=cmd_setup)
    s = sp.add_parser("sub", help="start a sub-session: its sub-Dock + its 🟢 page")
    s.add_argument("--parent", help="parent session number (default: the newest Manager-Session Dock)")
    s.add_argument("--parent-dock", help="parent session Dock handle (overrides --parent)")
    s.add_argument("--letter", help="force the letter (default: the next free one)")
    s.add_argument("--topic", help="a few words for the sub-Dock and page names")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_sub)
    ls = sp.add_parser("list", help="every sub-session page and its state")
    ls.add_argument("--all", action="store_true", help="include folded (completed) pages")
    ls.set_defaults(fn=cmd_list)
    rs = sp.add_parser("resume", help="a NEW chat taking over an existing sub-session: confirm it exists and is "
                                         "valid, print its handles (read-only)")
    rs.add_argument("id", help="the sub-session, e.g. 084-b")
    rs.set_defaults(fn=cmd_resume)
    for name, fn, hlp in (("tail", cmd_tail, "the uncurated tail, re-rooted at its sub-Dock (headings only)"),
                          ("checkpoint", cmd_checkpoint, "a 🔖 checkpoint inside its sub-Dock")):
        c = sp.add_parser(name, help=hlp)
        c.add_argument("id", help="the sub-session, e.g. 084-b")
        c.set_defaults(fn=fn)
    c = sp.add_parser("close", help="🟢 → 🔚 at the sub-session's FINAL curation (its tail must be empty)")
    c.add_argument("id")
    c.add_argument("--force", action="store_true")
    c.set_defaults(fn=cmd_close)
    f = sp.add_parser("fold", help="the primary, after merging a 🔚 page: complete it")
    f.add_argument("id")
    f.add_argument("--merged", action="store_true", help="confirms Residue and the Board already carry what it held")
    f.add_argument("--force", action="store_true", help="fold a page that is not 🔚 (an orphan you have curated)")
    f.set_defaults(fn=cmd_fold)
    lg = sp.add_parser("ledgers", help="curation view: open items without a fate and latest holds, every Ledger",
                       description="One line per open item without a fate or latest hold; --full prints whole notes.")
    lg.add_argument("--full", action="store_true", help="print the full Ledger notes and child pointers")
    lg.add_argument("--program", action="append", metavar="HANDLE",
                    help="a program root ([ap:X] or UUID); repeatable. Omit for every Ledger")
    lg.set_defaults(fn=cmd_ledgers)
    a = ap.parse_args()
    try:
        return asyncio.run(a.fn(Ctx(a), a))
    except ValueError as e:
        raise SystemExit(f"❌ {e}")


if __name__ == "__main__":
    raise SystemExit(main())
