#!/usr/bin/env python3
"""Favorite programs CLI backed strictly by Room.marks, Room.program, and MarkStore.

No HTTP pane calls, no subprocess deadlines, no legacy seal/card/pin readers, and no swallows.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from typing import Any

GROUPS: tuple[str, ...] = ("needs_you", "active", "paused", "kept", "forgettable")
GROUP_TITLES: tuple[str, ...] = (
    "Needs you",
    "Active",
    "Paused",
    "Kept",
    "Finished and forgettable",
)
_CORE_RE = re.compile(r"\[ap:([A-Z0-9]{6})\]")


def core_of(value: str) -> str:
    """Normalize `[ap:CORE]` or `CORE` to 6-char uppercase core, else raise ValueError."""
    text = str(value or "").strip()
    match = _CORE_RE.fullmatch(text)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9]{6}", text):
        return text.upper()
    raise ValueError(f"invalid program handle: {value!r}")


def _cap_list(rows: list[Any], limit: int | None, *, noun: str, flag: str) -> tuple[list[Any], str | None]:
    if limit is None or len(rows) <= limit:
        return rows, None
    omitted = len(rows) - limit
    return rows[:limit], f"+{omitted} more {noun} · {flag}"


def _all_marks(room: Any, kind: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        ans = room.marks(kind=kind, subject_prefix="program:", limit=200, cursor=cursor)
        if not isinstance(ans, dict) or ans.get("error") or ans.get("ok") is False:
            err = (ans or {}).get("error") if isinstance(ans, dict) else "malformed Room.marks answer"
            raise RuntimeError(f"Room.marks({kind!r}) failed: {err}")
        items.extend(ans.get("items") or ())
        if not ans.get("has_more"):
            break
        nxt = ans.get("next_cursor")
        if not isinstance(nxt, str) or not nxt or nxt in seen:
            raise RuntimeError(f"Room.marks({kind!r}) cursor did not advance")
        seen.add(nxt)
        cursor = nxt
    return items


def _classify_program(prog: dict[str, Any] | None, *, kept: bool) -> tuple[str, str]:
    """Place one starred program into its display group strictly from Room.program fields."""
    if prog is None:
        return ("kept" if kept else "forgettable"), "program row not found"
    shows = str(prog.get("shows") or "not known")
    lifecycle = prog.get("lifecycle")
    paused_until = prog.get("paused_until")
    stance = prog.get("stance")

    if lifecycle == "sealed":
        return ("kept" if kept else "forgettable"), "sealed"
    if paused_until is not None and shows.startswith("paused"):
        return "paused", shows
    if shows in ("waiting (requires action)", "gone") or stance in ("halted", "waiting"):
        return "needs_you", shows
    if shows in ("running", "prompt open") or shows.startswith("waiting on "):
        return "active", shows
    if stance == "done":
        return ("kept" if kept else "forgettable"), shows
    if kept:
        return "kept", shows
    return "active", shows


def collect_starred(*, room: Any = None) -> dict[str, Any]:
    """Read starred programs strictly from Room.marks and Room.program; fail visibly on any Room error."""
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        stars = _all_marks(active_room, "star")
        keeps = {m["subject"] for m in _all_marks(active_room, "keep") if isinstance(m, dict) and m.get("subject")}
        groups: dict[str, list[dict[str, Any]]] = {key: [] for key in GROUPS}
        ordered = sorted(stars, key=lambda m: (float(m.get("set_at") or m.get("created_at") or 0.0), str(m.get("subject") or "")))
        for mark in ordered:
            subject = str(mark.get("subject") or "")
            if not subject.startswith("program:"):
                continue
            handle = subject[len("program:"):]
            try:
                core = core_of(handle)
            except ValueError:
                continue
            root = f"[ap:{core}]"
            ans = active_room.program(root)
            if not isinstance(ans, dict):
                raise RuntimeError(f"Room.program({root}) returned non-dict")
            err = ans.get("error")
            if err:
                code = err.get("code") if isinstance(err, dict) else str(err)
                if code != "not_found":
                    raise RuntimeError(f"Room.program({root}) failed: {err}")
                prog = None
            else:
                prog = ans.get("data") if isinstance(ans.get("data"), dict) else None
            kept = subject in keeps
            verdict, reason = _classify_program(prog, kept=kept)
            row = {
                "core": core,
                "root": root,
                "title": (prog.get("title") if prog and prog.get("title") else root),
                "kind": (prog.get("kind") if prog and prog.get("kind") is not None else "not recorded"),
                "lifecycle": (prog.get("lifecycle") if prog and prog.get("lifecycle") is not None else "not recorded"),
                "shows": (prog.get("shows") if prog else "not found"),
                "group": verdict,
                "reason": reason,
                "mark": "keep" if kept else None,
                "pinned_at": mark.get("set_at") or mark.get("created_at"),
            }
            groups[verdict].append(row)
        return {
            "schemaVersion": 1,
            "as_of": time.time(),
            "groups": [{"key": key, "programs": groups[key]} for key in GROUPS],
        }
    finally:
        if owned:
            active_room.store.close()


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Favorite programs from Room.marks and Room.program.")
    p.add_argument(
        "--clear",
        nargs="*",
        metavar="CORE",
        help="no cores: clear only forgettable stars; explicit cores: clear those stars",
    )
    mark = p.add_mutually_exclusive_group()
    mark.add_argument("--keep", nargs="+", metavar="CORE", help="mark existing starred programs Keep")
    mark.add_argument("--unkeep", nargs="+", metavar="CORE", help="remove the Keep mark")
    p.add_argument("--all", action="store_true", help="include finished and forgettable programs in text output")
    p.add_argument("--json", action="store_true", help="emit JSON envelope")
    return p


# @beacon[
#   id=oc-starred@run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read favorite programs strictly from Room.marks and Room.program (and mutate keep/star marks through MarkStore); zero HTTP pane calls, zero subprocess timeouts, zero seal-ledger or program_cards fallback.,
# ]
def run(args: argparse.Namespace, *, room: Any = None, mark_store: Any = None) -> int:
    from engine.mark.store import MarkStore

    if args.keep or args.unkeep or args.clear is not None:
        owned_marks = mark_store is None
        ms = MarkStore.open() if owned_marks else mark_store
        try:
            for core in args.keep or ():
                subject = f"program:[ap:{core_of(core)}]"
                ms.set_mark(subject, "keep")
            for core in args.unkeep or ():
                subject = f"program:[ap:{core_of(core)}]"
                ms.clear_mark(subject, "keep")
            data = collect_starred(room=room)
            if args.clear is not None:
                cores = (
                    [core_of(core) for core in args.clear]
                    if args.clear
                    else [
                        row["core"]
                        for g in data["groups"]
                        if g["key"] == "forgettable"
                        for row in g["programs"]
                    ]
                )
                cleared: list[dict[str, Any]] = []
                for core in cores:
                    subject = f"program:[ap:{core}]"
                    removed = ms.clear_mark(subject, "star")
                    if removed is not None:
                        cleared.append({"core": core, "subject": subject, "pinned_at": removed.set_at})
                gone = {row["core"] for row in cleared}
                for g in data["groups"]:
                    g["programs"] = [row for row in g["programs"] if row["core"] not in gone]
                data["cleared"] = cleared
                if not args.json:
                    for row in cleared:
                        print(f"Cleared {row['core']} · pinned_at {row['pinned_at']}")
        finally:
            if owned_marks:
                ms.close()
    else:
        data = collect_starred(room=room)

    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        print(
            "⭐ Favorites · "
            + " · ".join(
                f"{GROUP_TITLES[GROUPS.index(g['key'])]}: {len(g['programs'])}"
                for g in data["groups"]
            )
        )
        for g in data["groups"]:
            if not g["programs"]:
                continue
            print("\n" + GROUP_TITLES[GROUPS.index(g["key"])])
            if g["key"] == "forgettable":
                shown, more = _cap_list(g["programs"], None if args.all else 0, noun="finished", flag="--all")
            else:
                shown, more = g["programs"], None
            for row in shown:
                print(f"  {row['root']} · {row['title']} · {row['reason']}")
            if more:
                print("  " + more)
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return run(parser().parse_args(argv))
    except Exception as error:
        print(f"starred: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
