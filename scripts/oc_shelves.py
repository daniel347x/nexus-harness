#!/usr/bin/env python3
"""oc_shelves.py — one command inventories every shelf (Dan, Manager-Session-075; to-do [ap:NX5RRW]).

THE PROBLEM IT KILLS: every program needs the right Brief Templates and Worker Clauses picked,
and "what exactly is on that shelf?" has always meant hunting through Workflowy by hand. From
Manager-Session-075 onward one command selects shelves and prints their direct children —
not recursive descendants — with two non-empty note lines per child by default. Preview lines
are clipped at 150 characters. Each row carries its AP-ID or UUID, so the Manager (or Dan, or a
program being seeded) can find the clauses, briefs, manuals, guidance pages and audit bars.
Bare invocation prints only the declared shelf table without fetching Workflowy.

Shelves (declared roots; a key selects matching shelves, exact key first, then a label or key fragment):
    briefs       📨 Brief Templates (Manager Sessions)            [ap:C1AZJS]
    clauses      📜 Worker Clauses — Dan's own (Manager Sessions) [ap:X4QGQO]
    clauses-tk   📜 Worker Clauses — Toolkit generic              [ap:47K1C8]
    manuals      📁 Role manuals — implementation side            a780c082
    manuals-a    📁 Role manuals — authoring side                 685c9469
    guidance     🎼 Conductor Guidance shelf (Toolkit)            b51a72c2
    bars         ⚖️ The Bars (Toolkit Doctrine)                   [ap:POY55E]
    guidance-wc  🎼 Conductor Guidance for worker clauses (MS)    56bbc360

Subshelves (Manager-Session-076): a shelf may hold child Docks that are shelves in their own right
(today: HELPER CLAUSES, SEATS, RECON, SEED ROUNDS and FAN FACETS under the Toolkit's Worker Clauses). SUBSHELVES below keys each one to its parent shelf;
the shelf snapshot nests each subshelf's derivative copy beneath its shelf's copy.

Usage (WSL, through the oc.sh launcher):
    oc.sh shelves                     # print the shelf table (fast, no Workflowy fetch)
    oc.sh shelves --list              # same shelf table
    oc.sh shelves clauses             # one shelf by key (or --shelf clauses)
    oc.sh shelves clauses --all       # previews for EVERY child of that shelf
    oc.sh shelves --all               # preview every shelf (first --limit children each)
    oc.sh shelves clauses --full      # every direct child's note; lines clipped at 170 characters
    oc.sh shelves clauses --limit 20  # more previews per shelf (default 8; 0 = all)
    oc.sh shelves --modal             # push every shelf into the Markdown modal (no console fetch)

TWO SURFACES, TWO DEFAULTS (Dan, Manager-Session-075) — a run can serve both at once, and each surface
has its own independent default, so no flag combinations ever need thinking about:
  · TOOL OUTPUT (the console text an agent reads) — PREVIEWS by default (first 2 note lines per child,
    first --limit children per shelf): context-frugal. `--all` / `--full` / `--limit N` expand it.
    `--full` removes the child-count and two-line preview caps, but note lines remain clipped at
    170 characters; it is not an unabridged-note reader.
  · THE MODAL (what Dan reads) — FULL CONTENT by default: `--modal` pushes a LIVE render of the shelf
    subtrees themselves (every child, whole notes, document order) via the same push_to_modal path as
    the boom. Nothing is clipped, because nothing needs to be — it is deterministic and it is Dan's eyes.
    `--modal-preview` (never expected to be used) shrinks the modal push to NAMES only (headings-only).
  `--tab NAME` chooses the target tab (default SHELVES, Dan's dedicated shelves tab).

Read-only, observation-only — like the boom. Never sends anything anywhere.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from typing import Any

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252 (Manager-Session-021 lesson)
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

AP_RE = re.compile(r"\[ap:([A-Za-z0-9]+)\]")
Workflowy: Any = None

# (key, label, handle) — the handle may be an [ap:CORE], a full UUID or a unique prefix; the
# daemon resolves all three. Keys are what --shelf matches (fuzzy, case-insensitive), together
# with the label text.
SHELVES: list[tuple[str, str, str]] = [
    ("briefs", "📨 Brief Templates (Manager Sessions)", "[ap:C1AZJS]"),
    ("clauses", "📜 Worker Clauses — Dan's own (Manager Sessions)", "[ap:X4QGQO]"),
    ("clauses-tk", "📜 Worker Clauses — Toolkit generic", "[ap:47K1C8]"),
    ("manuals", "📁 Role manuals — implementation side (Toolkit)", "a780c082"),
    ("manuals-a", "📁 Role manuals — authoring side (Toolkit)", "685c9469"),
    ("guidance", "🎼 Conductor Guidance shelf (Toolkit)", "b51a72c2"),
    ("bars", "⚖️ The Bars (Toolkit, Doctrine folder)", "[ap:POY55E]"),
    ("guidance-wc", "🎼 Conductor Guidance for worker clauses (Manager Sessions)", "56bbc360"),
]

SUBSHELVES: dict[str, list[tuple[str, str, str]]] = {
    # (key, label, handle) keyed by the parent shelf's key. Not selectable via --shelf; a subshelf
    # travels with its shelf in the snapshot, nested beneath it, root note only (it carries its own
    # at-a-glance table, like every shelf root). Dan, Manager-Session-076.
    # Manager-Session-088: FAN FACETS moved to the Toolkit shelf in 077, beside the SEATS, RECON and
    # SEED ROUNDS subshelves built then; Dan's own shelf has no subshelves today.
    # Manager-Session-098: the Brief Templates shelf gained two subshelves whose root notes ARE the
    # menus (MENU ITEMS: the program shapes; ADD-ONS: the building blocks); every template lives in one.
    "briefs": [
        ("menu-items", "🍽️ MENU ITEMS (subshelf of the Brief Templates: the program shapes menu)", "58925705"),
        ("add-ons", "➕ ADD-ONS (subshelf of the Brief Templates: the add-ons menu)", "5dbdc029"),
    ],
    "clauses-tk": [
        ("helper-clauses", "🔧 HELPER CLAUSES (subshelf of the Toolkit's Worker Clauses)", "00db5a85"),
        ("seats", "🪑 SEATS (subshelf of the Toolkit's Worker Clauses)", "2570856e"),
        ("recon", "🔎 RECON (subshelf of the Toolkit's Worker Clauses)", "6e82be1b"),
        ("seed-rounds", "🌱 SEED ROUNDS (subshelf of the Toolkit's Worker Clauses)", "e8750e24"),
        ("fan-facets", "🔭 FAN FACETS (subshelf of the Toolkit's Worker Clauses)", "8e0847bf"),
    ],
}

DEFAULT_PREVIEW_LINES = 2     # first N note lines shown per previewed child (Dan: "first two lines")
DEFAULT_CHILD_LIMIT = 8       # children previewed per shelf unless --all
PREVIEW_CLIP = 150            # each preview line clipped to this many chars


def ap_core(handle: str) -> str | None:
    m = AP_RE.search(handle or "")
    return m.group(1) if m else None


def pick_shelves(want: str | None) -> list[tuple[str, str, str]]:
    """--shelf KEY: exact key match first, then fuzzy case-insensitive substring on key or label."""
    if not want:
        return SHELVES
    w = want.strip().lower()
    exact = [s for s in SHELVES if s[0].lower() == w]
    if exact:
        return exact
    hits = [s for s in SHELVES if w in s[0].lower() or w in s[1].lower()]
    if not hits:
        listing = "\n".join(f"  {k:<12} {label}" for k, label, _ in SHELVES)
        raise SystemExit(f"no shelf matches '{want}'. The shelves are:\n{listing}")
    return hits


def clean_name(name: str) -> str:
    return re.sub(r"^\[name: not editable\]\s*", "", name or "").strip()


def preview_lines(note: str, max_lines: int, full: bool) -> list[str]:
    """The child's note as display lines: full, or the first N non-empty lines, each clipped."""
    lines = [ln.rstrip() for ln in (note or "").splitlines()]
    if not full:
        kept: list[str] = []
        for ln in lines:
            if ln.strip():
                kept.append(ln)
            if len(kept) >= max_lines:
                break
        lines = kept
    out = []
    for ln in lines:
        out.append(ln if len(ln) <= PREVIEW_CLIP else ln[: PREVIEW_CLIP - 1] + "…")
    if not full and len([l for l in (note or "").splitlines() if l.strip()]) > max_lines:
        out.append("…")
    return out


def print_shelf_list(out=print) -> None:
    out("SHELVES (oc.sh shelves KEY for one · --all for every shelf · --modal for full modal):")
    for k, label, handle in SHELVES:
        out(f"  {k:<12} {label} · {handle}")


async def run_shelf(wf: Any, key: str, label: str, handle: str, *, limit: int,
                    show_all: bool, full: bool, cap_flag: str = "--all") -> None:
    from oc_common import cap_list

    try:
        kids = await wf.children(handle)
    except Exception as e:  # noqa: BLE001
        print(f"{label} · {handle}")
        print(f"  (shelf unreadable: {str(e)[:200]})")
        return
    print(f"{label} · {handle} ({len(kids)} children)")
    if not kids:
        print("  (empty)")
        return
    eff_limit = None if (show_all or full or limit == 0) else limit
    shown, cap = cap_list(kids, eff_limit, flag=cap_flag, noun="children")
    for kid in shown:
        name = clean_name(kid.get("name", ""))
        cid = ap_core(name) or kid.get("uuid") or "?"
        if name.startswith(f"[ap:{cid}]"):
            print(f"  {name}")
        else:
            print(f"  {cid}  {name}")
        if full:
            try:
                _, note = await wf.read_note(str(kid.get("uuid") or cid))
                body = (note or "").strip()
                if body:
                    for ln in body.splitlines():
                        print("      " + (ln if len(ln) <= 170 else ln[:169] + "…"))
                else:
                    print("      (no note)")
            except Exception as e:  # noqa: BLE001
                print(f"      (note unreadable: {str(e)[:160]})")
        else:
            try:
                _, note = await wf.read_note(str(kid.get("uuid") or cid))
                plines = preview_lines(note, DEFAULT_PREVIEW_LINES, full=False)
                for ln in plines:
                    print(f"      › {ln}" if not ln.startswith("…") else f"      {ln}")
            except Exception as e:  # noqa: BLE001
                print(f"      (note unreadable: {str(e)[:160]})")
    if cap:
        print(f"  {cap}")


async def push_modal(wf: Any, shelves: list[tuple[str, str, str]], tab: str, preview: bool) -> str:
    """Push the selected shelves into the Markdown modal — FULL content by default: a LIVE render of the
    shelf subtrees themselves (the same push_to_modal path the boom uses), so what Dan reads is the ground
    truth with nothing clipped. preview=True shrinks it to names only (headings-only; the never-used option).

    Note: neither path sends a `recent` or `since` key — omission means "show ALL items, in document order"
    to the daemon. (Behavior description only, Manager-Session-075; not a ruling.)"""
    kind = "NAMES only (--modal-preview)" if preview else "FULL content, live render"
    if len(shelves) == 1:
        _, label, handle = shelves[0]
        await wf.call("glimpse", "run", {
            "root_handle": handle, "allow_anchor_dock": True, "descend_policy": "all",
            "sort_by": "none", "headings_only": bool(preview),
            "push_to_modal": True, "target_tab": tab,
        })
        return f"modal ← {label} ({kind}) → tab '{tab}'"
    lens = {"kind": "merge", "operation": "union",
            "inputs": [{"kind": "subtree", "root_handle": h} for _, _, h in shelves]}
    params: dict[str, Any] = {"lens": lens, "sort_by": "none", "push_to_modal": True, "target_tab": tab}
    if preview:
        params["headings_only"] = True
    await wf.call("slice_group", "render", params)
    labels = ", ".join(label for _, label, _ in shelves)
    return f"modal ← {len(shelves)} shelves, union ({kind}) → tab '{tab}' [{labels}]"


async def main_async(args: argparse.Namespace) -> None:
    target = args.shelf_pos or args.shelf
    if args.list or (not target and not args.all and not args.full and not args.modal):
        print_shelf_list()
        return
    wf_cls = Workflowy
    if wf_cls is None:
        from oc_view import Workflowy as wf_cls

    shelves = pick_shelves(target)
    async with wf_cls() as wf:
        if target or args.all or args.full:
            expand_children = bool(args.all) if target else False
            for i, (key, label, handle) in enumerate(shelves):
                if i:
                    print()
                cap_flag = "--all" if target else f"--shelf {key} --all"
                await run_shelf(wf, key, label, handle, limit=args.limit,
                                show_all=expand_children, full=args.full, cap_flag=cap_flag)
        else:
            print_shelf_list()
        if args.modal:
            print()
            print(await push_modal(wf, shelves, args.tab, args.modal_preview))


# @beacon[
#   id=oc_shelves@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=THE shelves command: bare prints the declared table without fetching Workflowy; KEY or --shelf KEY selects matching shelves by exact key then key or label fragment; direct children have capped previews; --all expands child counts for selected shelves or selects every shelf; --full expands direct child notes but clips lines at 170 characters; --modal uses the separate live render.,
# ]
def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="Inventory the Program Conductor Toolkit / Manager Sessions shelves (read-only).")
    p.add_argument("shelf_pos", nargs="?", metavar="KEY",
                   help="one shelf key, fuzzy-matched (briefs · clauses · clauses-tk · manuals · manuals-a · guidance · bars · guidance-wc); omit to list shelves")
    p.add_argument("--shelf", help="matching shelves by key or label fragment (same as positional KEY)")
    p.add_argument("--all", action="store_true",
                   help="with a shelf KEY: preview every child; without KEY: preview every shelf")
    p.add_argument("--full", action="store_true", help="print every direct child's note, with each line clipped at 170 characters")
    p.add_argument("--limit", type=int, default=DEFAULT_CHILD_LIMIT,
                   help=f"children previewed per shelf (default {DEFAULT_CHILD_LIMIT}; 0 = all)")
    p.add_argument("--list", action="store_true", help="print the shelf table and exit (same as bare shelves)")
    p.add_argument("--modal", action="store_true",
                   help="push the selected shelves into the Markdown modal — FULL content by default")
    p.add_argument("--modal-preview", action="store_true",
                   help="with --modal: push NAMES only (headings-only) instead of full content")
    p.add_argument("--tab", default="SHELVES", help="target tab for the modal push (default SHELVES)")
    args = p.parse_args(argv)
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
