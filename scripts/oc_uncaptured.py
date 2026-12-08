#!/usr/bin/env python3
"""Which conversations does 📦 History not hold? Read-only. Run through ``oc.sh uncaptured``.

A conversation's content is safe from the loss of its live store (OpenCode's database,
Claude's transcripts) only once History holds a copy at least as new as its last activity.
This report lists the rest, grouped by program, from two local databases opened read-only:

- the usage ledger (``usage.sqlite``: every session the ledger saw, with its first and last
  model call, role, agent, model and socket), and
- History (``archive.sqlite3``: each archived conversation with the time of its last activity).

``never``: the ledger knows the session and History has no row for it.
``stale``: History's copy is older than the ledger's last call (more than a minute).
``named``: with ``--scan``, an OpenCode id written in the scanned files that neither database
knows (a session the ledger never saw); its creation time is read from the id itself.

Nothing is written anywhere. After a loss of the live store, ``never`` and ``stale`` are the
conversations whose content is gone (History keeps its reduced copy of a stale one, as of its
last archive), and ``named`` widens the list past the ledger's last build.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
DEFAULT_LEDGER = Path.home() / ".local/state/opencode-companion/usage.sqlite"
OPENCODE_ID = re.compile(rb"ses_[0-9a-f]{12}[A-Za-z0-9]{14}")
CORE = re.compile(r"\[ap:([A-Z0-9]{6})\]|^([A-Z0-9]{6})$")
STALE_SLACK_S = 60.0
DEFAULT_SHOW = 20
RECENT_WINDOW_S = 86400.0
WEEK_WINDOW_S = 7 * 86400.0
CHUNK = 8 << 20
_MASK48 = (1 << 48) - 1


def opencode_id_time(sid: str, near: float | None = None) -> float | None:
    """The creation time (epoch seconds) an OpenCode session id carries, or None.

    OpenCode's descending ids hold the low 48 bits of NOT(milliseconds * 4096 + counter)
    in their first twelve hex digits, so the time is known modulo 2**36 ms (about 795
    days); the candidate nearest ``near`` (default: now) is returned.
    """
    if not isinstance(sid, str) or not sid.startswith("ses_") or len(sid) < 16:
        return None
    try:
        value = int(sid[4:16], 16)
    except ValueError:
        return None
    low = ((~value) & _MASK48) >> 12
    period = 1 << 36
    ref = int((near if near is not None else dt.datetime.now().timestamp()) * 1000)
    base = ref - ref % period
    return min((base + low - period, base + low, base + low + period), key=lambda c: abs(c - ref)) / 1000.0


def _open_ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise FileNotFoundError(str(path))
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)


def _core(value) -> str | None:
    match = CORE.search(value or "") if isinstance(value, str) else None
    return (match.group(1) or match.group(2)) if match else None


def _et(seconds: float | None) -> str:
    return dt.datetime.fromtimestamp(seconds, EASTERN).strftime("%m-%d %H:%M") if seconds else "—"


def _when(text: str | None) -> float | None:
    """ISO 8601 (a naive time is Eastern) to epoch seconds."""
    if not text:
        return None
    moment = dt.datetime.fromisoformat(text)
    return (moment if moment.tzinfo else moment.replace(tzinfo=EASTERN)).timestamp()


def history_rows(path: Path) -> dict:
    with closing(_open_ro(path)) as db:
        return {(backend, sid): {"last_at": last / 1000.0 if last else None, "archived_at": archived / 1000.0 if archived else None,
                                 "pruned": pruned is not None, "program": core, "role": role, "title": title}
                for backend, sid, last, archived, pruned, core, role, title in db.execute(
                    "SELECT backend, id, last_at, archived_at, pruned_at, program_core, role, title FROM sessions")}


def ledger_rows(path: Path, backends: tuple[str, ...]) -> tuple[list[dict], dict]:
    marks = ",".join("?" * len(backends))
    with closing(_open_ro(path)) as db:
        names = {row[0]: row[1] for row in db.execute("SELECT id, name FROM programs")}
        rows = [dict(zip(("id", "backend", "program_root", "conductor", "role", "agent", "provider", "model",
                          "socket", "first", "last", "parent", "title"), row))
                for row in db.execute(
                    "SELECT id, backend, program_root, conductor_number, seat_role, agent, provider, model, socket,"
                    f" first_call, last_call, parent_session, title FROM sessions WHERE backend IN ({marks})", backends)]
    return rows, names


def scan_ids(paths: list[str], skip: list[str], newer: float | None, chunk: int = CHUNK) -> dict:
    """Every OpenCode id written in the given files and folders: id -> {count, first file}."""
    found: dict[str, dict] = {}

    def one(file: str) -> None:
        if any(s in file for s in skip):
            return
        try:
            if newer is not None and os.path.getmtime(file) < newer:
                return
            with open(file, "rb") as handle:
                tail = b""
                while True:
                    block = handle.read(chunk)
                    if not block:
                        break
                    data = tail + block
                    for match in OPENCODE_ID.finditer(data):
                        if match.end() <= len(tail):
                            continue  # counted in the previous block
                        entry = found.setdefault(match.group().decode(), {"count": 0, "file": file})
                        entry["count"] += 1
                    tail = data[-40:]
        except OSError:
            return

    for root in paths:
        if os.path.isfile(root):
            one(root)
            continue
        for folder, _dirs, files in os.walk(root):
            for name in sorted(files):
                one(os.path.join(folder, name))
    return found


# @beacon[
#   id=opc-history@oc_uncaptured.uncaptured,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The one read-only gap rule between the usage ledger and History: never (no History row), stale (History's copy older than the last call by over a minute) and, from --scan, named (an OpenCode id in files that neither database knows, its creation time decoded from the id). Grouped by program; writes nothing.,
# ]
def uncaptured(ledger: Path, history: Path, backends: tuple[str, ...], scan: list[str] | None = None,
               skip: list[str] | None = None, scan_newer: float | None = None,
               since: float | None = None, until: float | None = None) -> dict:
    """The report as data: rows (never/stale/named) plus the sources' own horizons."""
    hist = history_rows(history)
    rows, names = ledger_rows(ledger, backends)
    known = {r["id"] for r in rows}
    out = []
    for r in rows:
        h = hist.get((r["backend"], r["id"]))
        last = r["last"] or r["first"]
        if since is not None and (last or 0) < since or until is not None and (r["first"] or 0) > until:
            continue
        if h is None:
            kind = "never"
        elif last and h["last_at"] is not None and last > h["last_at"] + STALE_SLACK_S:
            kind = "stale"
        else:
            continue
        core = _core(r["program_root"]) or (h or {}).get("program")
        out.append({"class": kind, "backend": r["backend"], "id": r["id"], "program": core,
                    "program_name": names.get(r["program_root"]) or names.get(f"[ap:{core}]") if core else None,
                    "role": r["role"] or (h or {}).get("role"), "agent": r["agent"],
                    "model": "/".join(x for x in (r["provider"], r["model"]) if x) or None, "conductor": r["conductor"],
                    "first": r["first"], "last": last, "history_as_of": (h or {}).get("last_at"),
                    "trimmed": bool(h and h["pruned"]), "socket": r["socket"], "parent": r["parent"],
                    "title": r["title"] or (h or {}).get("title"), "named_in": None})
    if scan:
        for sid, seen in sorted(scan_ids(scan, skip or [], scan_newer).items()):
            if sid in known or ("opencode", sid) in hist:
                continue
            created = opencode_id_time(sid)
            if since is not None and (created or 0) < since or until is not None and (created or 0) > until:
                continue
            out.append({"class": "named", "backend": "opencode", "id": sid, "program": None, "program_name": None,
                        "role": None, "agent": None, "model": None, "conductor": None, "first": created, "last": None,
                        "history_as_of": None, "trimmed": False, "socket": None, "parent": None, "title": None,
                        "named_in": {"file": seen["file"], "mentions": seen["count"]}})
    horizons = {}
    for backend in backends:
        lasts = [r["last"] for r in rows if r["backend"] == backend and r["last"]]
        archived = [h["last_at"] for (b, _), h in hist.items() if b == backend and h["last_at"]]
        horizons[backend] = {"ledger_sessions": sum(1 for r in rows if r["backend"] == backend),
                             "ledger_last_call": max(lasts) if lasts else None,
                             "history_sessions": sum(1 for (b, _) in hist if b == backend),
                             "history_newest_activity": max(archived) if archived else None}
    out.sort(key=lambda x: (x["program"] is None, x["program"] or "", x["first"] or 0, x["id"]))
    return {"ledger": str(ledger), "history": str(history), "horizons": horizons, "rows": out}


def _row_ts(row: dict) -> float | None:
    return row.get("last") if row.get("last") is not None else row.get("first")


def render(report: dict, *, show_all: bool = False, limit: int = DEFAULT_SHOW, now: float | None = None) -> str:
    from oc_common import cap_list
    rows = report["rows"]
    ref_now = dt.datetime.now().timestamp() if now is None else now
    lines = ["Conversations 📦 History does not hold (read-only; times Eastern):"]
    for backend, h in report["horizons"].items():
        lines.append(f"  {backend}: ledger {h['ledger_sessions']} sessions, last call {_et(h['ledger_last_call'])} · "
                     f"History {h['history_sessions']} conversations, newest activity {_et(h['history_newest_activity'])}")
    counts = {k: sum(1 for r in rows if r["class"] == k) for k in ("never", "stale", "named")}
    by_backend = {}
    for r in rows:
        by_backend[r["backend"]] = by_backend.get(r["backend"], 0) + 1
    bk_txt = (" (" + " · ".join(f"{b} {n}" for b, n in sorted(by_backend.items())) + ")" if by_backend else "")
    lines.append(f"  {len(rows)} uncaptured{bk_txt}: {counts['never']} never · {counts['stale']} stale · "
                 f"{counts['named']} named")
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
        urgent = [r for r in rows if r["class"] == "stale" or (_row_ts(r) is not None and ref_now - _row_ts(r) < RECENT_WINDOW_S)]
        urgent_ids = {id(r) for r in urgent}
        older = sorted((r for r in rows if id(r) not in urgent_ids),
                       key=lambda r: (_row_ts(r) is not None, _row_ts(r) or 0.0, r["id"]), reverse=True)
        rem = max(0, limit - len(urgent))
        kept_older, cap = cap_list(older, rem, flag="--all", noun="older sessions")
        shown = sorted(urgent, key=lambda r: (_row_ts(r) is not None, _row_ts(r) or 0.0, r["id"]), reverse=True) + kept_older
    totals_by_prog: dict = {}
    for r in rows:
        totals_by_prog[r["program"]] = totals_by_prog.get(r["program"], 0) + 1
    groups: dict = {}
    for r in shown:
        groups.setdefault(r["program"], []).append(r)
    for core, members in groups.items():
        name = next((m["program_name"] for m in members if m["program_name"]), None)
        head = f"[ap:{core}]" + (f" {name}" if name else "") if core else "(no program recorded)"
        total = totals_by_prog.get(core, len(members))
        count_txt = f"{len(members)}" if len(members) == total else f"{len(members)}/{total}"
        lines.append(f"\n{head} · {count_txt}")
        for m in members:
            history = ("History " + _et(m["history_as_of"]) + (" (trimmed)" if m["trimmed"] else "")
                       if m["history_as_of"] else "no History copy")
            bits = [m["id"], m["class"], m["role"] or "role ?", m["agent"] or m["model"] or "agent ?",
                    f"{_et(m['first'])} → {_et(m['last'])}" if m["class"] != "named" else f"created {_et(m['first'])}",
                    history]
            if m["socket"]:
                bits.append("socket " + m["socket"])
            if m["named_in"]:
                bits.append(f"named {m['named_in']['mentions']}× in {m['named_in']['file']}")
            if m["title"]:
                bits.append(m["title"][:80])
            lines.append("  " + " · ".join(str(b) for b in bits))
    if cap:
        lines.append("\n" + cap)
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh uncaptured", description=__doc__.split("\n\n")[0])
    parser.add_argument("--backend", choices=("opencode", "claude", "all"), default="opencode")
    parser.add_argument("--ledger", type=Path, default=Path(os.environ.get("OC_USAGE_DB") or DEFAULT_LEDGER))
    parser.add_argument("--history", type=Path, help="History's archive.sqlite3 (default: the History settings)")
    parser.add_argument("--since", help="only sessions active at or after this time (ISO; naive = Eastern)")
    parser.add_argument("--until", help="only sessions started at or before this time (ISO; naive = Eastern)")
    parser.add_argument("--scan", action="append", default=[], metavar="PATH",
                        help="also list OpenCode ids named in these files or folders (repeatable; read-only)")
    parser.add_argument("--skip", action="append", default=[], metavar="TEXT", help="skip scanned paths containing TEXT")
    parser.add_argument("--scan-newer", help="scan only files modified at or after this time (ISO; naive = Eastern)")
    parser.add_argument("--all", action="store_true", help="list every uncaptured session without the default cap")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    if args.history is None:
        from oc_history_settings import load
        args.history = Path(load().archive_path)
    backends = ("opencode", "claude") if args.backend == "all" else (args.backend,)
    try:
        report = uncaptured(args.ledger.expanduser(), args.history.expanduser(), backends, args.scan, args.skip,
                            _when(args.scan_newer), _when(args.since), _when(args.until))
    except (FileNotFoundError, sqlite3.Error, ValueError) as error:
        print(f"oc.sh uncaptured: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=1, ensure_ascii=False) if args.json else render(report, show_all=args.all))
    return 0


if __name__ == "__main__":
    sys.exit(main())
