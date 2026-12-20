#!/usr/bin/env python3
"""Read recorded gaps between the usage ledger and 📦 History through ``oc.sh uncaptured``.

This read-only comparison is not a census of every native conversation and is
not a lossless-backup or successful-capture certificate. A row's clocks alone
do not verify its content.
The report groups recorded gaps by program using:

- the usage ledger (``usage.sqlite``: every session the ledger saw, with its first and last
  model call, role, agent, model and socket),
- History (``archive.sqlite3``: each archived conversation with the time of its last activity),
- and optionally (``--include-born`` with explicit ``--since`` and ``--until`` bounds) our own
  first-class birth rows via ``Room.sessions_born(since, until)``.

``never``: the ledger knows the session and History has no row for it.
``stale``: both activity clocks are known and the ledger's last call, or its first
call when the last is absent, exceeds History's activity clock by more than 60 seconds.
``born``: with ``--include-born``, a session born in the requested window that neither
``usage.sqlite`` nor ``archive.sqlite3`` holds.

The default backend is OpenCode; ``--backend all`` selects all three recorded backends.
Birth lookup requires explicit ``--since`` and ``--until`` bounds and pages Room,
not native folders. ``--all`` removes only the text display cap; ``--json`` emits
the complete selected report. Neither expands the backend or time selection.
Nothing is written anywhere.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
DEFAULT_LEDGER = Path.home() / ".local/state/opencode-companion/usage.sqlite"
ALL_BACKENDS: tuple[str, ...] = ("opencode", "claude", "antigravity")
CORE = re.compile(r"\[ap:([A-Z0-9]{6})\]|^([A-Z0-9]{6})$")
STALE_SLACK_S = 60.0
DEFAULT_SHOW = 20
RECENT_WINDOW_S = 86400.0
WEEK_WINDOW_S = 7 * 86400.0


def _open_ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise FileNotFoundError(str(path))
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _core(value: Any) -> str | None:
    match = CORE.search(value or "") if isinstance(value, str) else None
    return (match.group(1) or match.group(2)) if match else None


def _et(seconds: float | None) -> str:
    return dt.datetime.fromtimestamp(seconds, EASTERN).strftime("%m-%d %H:%M") if seconds is not None else "—"


def _when(text: str | None) -> float | None:
    """ISO 8601 (a naive time is Eastern) to epoch seconds."""
    if not text:
        return None
    moment = dt.datetime.fromisoformat(text)
    return (moment if moment.tzinfo else moment.replace(tzinfo=EASTERN)).timestamp()


def history_rows(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    with closing(_open_ro(path)) as db:
        return {
            (backend, sid): {
                "last_at": last / 1000.0 if last is not None else None,
                "archived_at": archived / 1000.0 if archived is not None else None,
                "pruned": pruned is not None,
                "program": core,
                "role": role,
                "title": title,
            }
            for backend, sid, last, archived, pruned, core, role, title in db.execute(
                "SELECT backend, id, last_at, archived_at, pruned_at, program_core, role, title FROM sessions"
            )
        }


def ledger_rows(path: Path, backends: tuple[str, ...]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    if not backends:
        raise ValueError("at least one backend is required")
    marks = ",".join("?" * len(backends))
    with closing(_open_ro(path)) as db:
        names = {row[0]: row[1] for row in db.execute("SELECT id, name FROM programs")}
        rows = [
            dict(
                zip(
                    (
                        "id",
                        "backend",
                        "program_root",
                        "conductor",
                        "role",
                        "agent",
                        "provider",
                        "model",
                        "socket",
                        "first",
                        "last",
                        "parent",
                        "title",
                    ),
                    row,
                )
            )
            for row in db.execute(
                "SELECT id, backend, program_root, conductor_number, seat_role, agent, provider, model, socket,"
                f" first_call, last_call, parent_session, title FROM sessions WHERE backend IN ({marks})",
                backends,
            )
        ]
    return rows, names


def _room_born_rows(room: Any, since: float, until: float) -> list[dict[str, Any]]:
    """Page Room.sessions_born(since, until) fail-closed with cursor-loop protection."""
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        ans = room.sessions_born(since, until, cursor=cursor)
        if not isinstance(ans, dict) or not ans.get("ok"):
            code = ans.get("code") if isinstance(ans, dict) else "invalid_response"
            msg = ans.get("message") if isinstance(ans, dict) else f"unexpected Room answer: {type(ans).__name__}"
            raise RuntimeError(f"Room.sessions_born failed ({code}): {msg}")
        items = ans.get("items")
        if not isinstance(items, list):
            raise RuntimeError(f"Room.sessions_born returned non-list items: {type(items).__name__}")
        collected.extend(items)
        if not ans.get("has_more"):
            break
        next_cursor = ans.get("next_cursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            raise RuntimeError(f"Room.sessions_born returned invalid or repeating cursor: {next_cursor!r}")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return collected


# @beacon[
#   id=opc-history@oc_uncaptured.uncaptured,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Read-only gap report comparing usage.sqlite against archive.sqlite3 across opencode, claude, and antigravity (never/stale), plus optional bounded Room.sessions_born(since, until) lookup for launched sessions absent from both (born); fails closed on missing bounds or Room errors and writes nothing.,
# ]
def uncaptured(
    ledger: Path,
    history: Path,
    backends: tuple[str, ...],
    *,
    since: float | None = None,
    until: float | None = None,
    room: Any | None = None,
) -> dict[str, Any]:
    """The report as data: rows (never/stale/born) plus the sources' own horizons."""
    if room is not None and (since is None or until is None):
        raise ValueError("Room.sessions_born requires explicit --since and --until bounds")
    hist = history_rows(history)
    rows, names = ledger_rows(ledger, backends)
    known = {(r["backend"], r["id"]) for r in rows}
    out: list[dict[str, Any]] = []
    for r in rows:
        h = hist.get((r["backend"], r["id"]))
        last = r["last"] if r["last"] is not None else r["first"]
        if since is not None and (last is None or last < since):
            continue
        if until is not None and (r["first"] is None or r["first"] > until):
            continue
        if h is None:
            kind = "never"
        elif last is not None and h["last_at"] is not None and last > h["last_at"] + STALE_SLACK_S:
            kind = "stale"
        else:
            continue
        core = _core(r["program_root"]) or (h or {}).get("program")
        out.append(
            {
                "class": kind,
                "backend": r["backend"],
                "id": r["id"],
                "program": core,
                "program_name": (names.get(r["program_root"]) or names.get(f"[ap:{core}]")) if core else None,
                "role": r["role"] or (h or {}).get("role"),
                "agent": r["agent"],
                "model": "/".join(x for x in (r["provider"], r["model"]) if x) or None,
                "conductor": r["conductor"],
                "first": r["first"],
                "last": last,
                "history_as_of": (h or {}).get("last_at"),
                "trimmed": bool(h and h["pruned"]),
                "socket": r["socket"],
                "parent": r["parent"],
                "title": r["title"] or (h or {}).get("title"),
            }
        )

    born_window: dict[str, Any] | None = None
    if room is not None:
        born_items = _room_born_rows(room, since, until)
        for row in born_items:
            engine = row.get("engine")
            sid = row.get("id")
            if engine not in backends or not isinstance(sid, str) or not sid:
                continue
            if (engine, sid) in known or (engine, sid) in hist:
                continue
            prog = row.get("program")
            core = _core(prog)
            prog_name = (names.get(prog) or (names.get(f"[ap:{core}]") if core else None)) if prog else None
            out.append(
                {
                    "class": "born",
                    "backend": engine,
                    "id": sid,
                    "program": core,
                    "program_name": prog_name,
                    "role": row.get("role"),
                    "agent": None,
                    "model": row.get("model"),
                    "conductor": None,
                    "first": row.get("started_at"),
                    "last": None,
                    "history_as_of": None,
                    "trimmed": False,
                    "socket": row.get("socket"),
                    "parent": row.get("parent"),
                    "title": row.get("label"),
                }
            )
        born_window = {"since": since, "until": until, "room_sessions": len(born_items)}

    horizons: dict[str, dict[str, Any]] = {}
    for backend in backends:
        lasts = [r["last"] for r in rows if r["backend"] == backend and r["last"] is not None]
        archived = [h["last_at"] for (b, _), h in hist.items() if b == backend and h["last_at"] is not None]
        horizons[backend] = {
            "ledger_sessions": sum(1 for r in rows if r["backend"] == backend),
            "ledger_last_call": max(lasts) if lasts else None,
            "history_sessions": sum(1 for (b, _) in hist if b == backend),
            "history_newest_activity": max(archived) if archived else None,
        }
    out.sort(
        key=lambda x: (
            x["program"] is None,
            x["program"] or "",
            x["first"] is None,
            x["first"] if x["first"] is not None else 0.0,
            x["id"],
        )
    )
    return {
        "ledger": str(ledger),
        "history": str(history),
        "horizons": horizons,
        "born_window": born_window,
        "rows": out,
    }


def _row_ts(row: dict[str, Any]) -> float | None:
    return row.get("last") if row.get("last") is not None else row.get("first")


def render(report: dict[str, Any], *, show_all: bool = False, limit: int = DEFAULT_SHOW, now: float | None = None) -> str:
    from oc_common import cap_list

    rows = report["rows"]
    ref_now = dt.datetime.now().timestamp() if now is None else now
    lines = ["Conversations 📦 History does not hold (read-only; times Eastern):"]
    for backend, h in report["horizons"].items():
        lines.append(
            f"  {backend}: ledger {h['ledger_sessions']} sessions, last call {_et(h['ledger_last_call'])} · "
            f"History {h['history_sessions']} conversations, newest activity {_et(h['history_newest_activity'])}"
        )
    born_window = report.get("born_window")
    if born_window is not None:
        lines.append(
            f"  Room birth window: {_et(born_window['since'])} → {_et(born_window['until'])} · "
            f"{born_window['room_sessions']} sessions born"
        )
    counts = {k: sum(1 for r in rows if r["class"] == k) for k in ("never", "stale", "born")}
    by_backend: dict[str, int] = {}
    for r in rows:
        by_backend[r["backend"]] = by_backend.get(r["backend"], 0) + 1
    bk_txt = " (" + " · ".join(f"{b} {n}" for b, n in sorted(by_backend.items())) + ")" if by_backend else ""
    count_parts = [f"{counts['never']} never", f"{counts['stale']} stale"]
    if born_window is not None or counts["born"]:
        count_parts.append(f"{counts['born']} born")
    lines.append(f"  {len(rows)} uncaptured{bk_txt}: {' · '.join(count_parts)}")
    if rows:
        lt_24h = d1_7 = gt_7d = no_ts = 0
        for r in rows:
            ts = _row_ts(r)
            if ts is None:
                no_ts += 1
            elif ref_now - ts < RECENT_WINDOW_S:
                lt_24h += 1
            elif ref_now - ts < WEEK_WINDOW_S:
                d1_7 += 1
            else:
                gt_7d += 1
        lines.append(f"  by age: <24h {lt_24h} · 1–7d {d1_7} · >7d {gt_7d} · no timestamp {no_ts}")
    cap = None
    if show_all or not rows:
        shown = rows
    else:
        urgent = [
            r
            for r in rows
            if r["class"] == "stale" or (_row_ts(r) is not None and ref_now - _row_ts(r) < RECENT_WINDOW_S)
        ]
        urgent_ids = {id(r) for r in urgent}
        older = sorted(
            (r for r in rows if id(r) not in urgent_ids),
            key=lambda r: (_row_ts(r) is not None, _row_ts(r) or 0.0, r["id"]),
            reverse=True,
        )
        rem = max(0, limit - len(urgent))
        kept_older, cap = cap_list(older, rem, flag="--all", noun="older sessions")
        shown = (
            sorted(urgent, key=lambda r: (_row_ts(r) is not None, _row_ts(r) or 0.0, r["id"]), reverse=True)
            + kept_older
        )
    totals_by_prog: dict[str | None, int] = {}
    for r in rows:
        totals_by_prog[r["program"]] = totals_by_prog.get(r["program"], 0) + 1
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for r in shown:
        groups.setdefault(r["program"], []).append(r)
    for core, members in groups.items():
        name = next((m["program_name"] for m in members if m["program_name"]), None)
        head = f"[ap:{core}]" + (f" {name}" if name else "") if core else "(no program recorded)"
        total = totals_by_prog.get(core, len(members))
        count_txt = f"{len(members)}" if len(members) == total else f"{len(members)}/{total}"
        lines.append(f"\n{head} · {count_txt}")
        for m in members:
            history = (
                "History " + _et(m["history_as_of"]) + (" (trimmed)" if m["trimmed"] else "")
                if m["history_as_of"] is not None
                else "no History copy"
            )
            when_txt = (
                f"born {_et(m['first'])}"
                if m["class"] == "born"
                else f"{_et(m['first'])} → {_et(m['last'])}"
            )
            bits = [
                m["id"],
                m["class"],
                m["role"] or "not recorded",
                m["agent"] or m["model"] or "not recorded",
                when_txt,
                history,
            ]
            if m["socket"]:
                bits.append("socket " + m["socket"])
            if m["title"]:
                bits.append(m["title"][:80])
            lines.append("  " + " · ".join(str(b) for b in bits))
    if cap:
        lines.append("\n" + cap)
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh uncaptured",
        description=__doc__.split("\n\n")[0],
        allow_abbrev=False,
    )
    parser.add_argument("--backend", choices=(*ALL_BACKENDS, "all"), default="opencode")
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    parser.add_argument("--history", type=Path, default=None, help="History's archive.sqlite3 (default: History settings)")
    parser.add_argument("--since", help="only sessions active at or after this time (ISO; naive = Eastern)")
    parser.add_argument("--until", help="only sessions started at or before this time (ISO; naive = Eastern)")
    parser.add_argument(
        "--include-born",
        action="store_true",
        help="also report sessions born in [--since, --until] via Room.sessions_born absent from both databases",
    )
    parser.add_argument("--all", action="store_true", help="list every uncaptured session without the default cap")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    return parser


def main(argv=None, *, room: Any | None = None) -> int:
    args = build_parser().parse_args(argv)
    backends = ALL_BACKENDS if args.backend == "all" else (args.backend,)
    opened = None
    try:
        since = _when(args.since)
        until = _when(args.until)
        if args.include_born and (since is None or until is None):
            raise ValueError("--include-born requires explicit --since and --until bounds")
        history_path = args.history
        if history_path is None:
            from oc_history_settings import load

            history_path = Path(load().archive_path)
        active_room = None
        if args.include_born:
            if room is None:
                from engine.room import Room

                opened = Room.open()
                active_room = opened
            else:
                active_room = room
        report = uncaptured(
            args.ledger.expanduser(),
            history_path.expanduser(),
            backends,
            since=since,
            until=until,
            room=active_room,
        )
    except Exception as error:
        from engine.store import StoreError

        if isinstance(error, (FileNotFoundError, OSError, sqlite3.Error, ValueError, RuntimeError, StoreError)):
            print(f"oc.sh uncaptured: {error}", file=sys.stderr)
            return 2
        raise
    finally:
        if opened is not None:
            opened.store.close()
    print(json.dumps(report, indent=1, ensure_ascii=False) if args.json else render(report, show_all=args.all))
    return 0


if __name__ == "__main__":
    sys.exit(main())
