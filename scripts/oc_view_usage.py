"""The boom's deterministic burn view over the usage ledger (Destination 2, U9-P1)."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
import time

from allocator_providers import call_families, subscription_family_display
import anchor_ids
from oc_running import program_handle
from usage_db_quota import default_db
from usage_db_sources import birth_lane_owner, lane_display_name, normalize_lane_key

DEFAULT_WINDOW = "6h"
# Frozen historical pre-cutover standing-seat sockets (before birth-stamped accounting_owner).
STANDING_ROOTS = {"[ap:HL3H4P]": "inbox", "[ap:4KTEAO]": "allocator", "[ap:DMSHD5]": "allocator"}


def lane_title(key: str) -> str:
    """Display title for any non-program lane key (compatibility lanes, standing_roles.toml, or birth-stamped owners)."""
    return lane_display_name(key)


def _iso(at):
    return None if at is None else datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def _spend_family(provider, *, split_other: bool = False) -> str:
    return call_families().get(provider) or (f"provider:{provider}" if split_other and provider else "other")


_BARE_CORE_RE = re.compile(r"[A-Za-z0-9]{6}", re.ASCII)


def _program(root, stamp):
    for candidate in (root, stamp):
        text = str(candidate or "").strip()
        if not text:
            continue
        parsed = anchor_ids.try_parse_handle(text)
        if parsed is not None and parsed.kind == "ap":
            return parsed.canonical
        if _BARE_CORE_RE.fullmatch(text):
            return f"[ap:{text.upper()}]"
    return None


def _lane(call):
    root = str(call["program_root"] or "")
    if root.startswith("manager:"):
        return "managers"
    if root.startswith("job:manager:"):
        return "forks"
    owner = birth_lane_owner(call.get("accounting_owner"))
    if owner is None and root.startswith("lane:"):
        owner = birth_lane_owner(root.removeprefix("lane:"))
    if owner:
        return normalize_lane_key(owner)
    if root.startswith("job:manager-label:"):
        socket = root.split(":", 3)[-1]
        if socket in STANDING_ROOTS:
            return STANDING_ROOTS[socket]
    launcher = call.get("stamp_launcher") or ""
    if launcher.startswith(("oc_view.", "oc_view_find.")):
        return "boom"
    return "unattributed"


def _fork_id(root):
    text = str(root or "").strip()
    return text.split(":", 3)[-1] if text.startswith("job:manager:") else None


def _read_spend(conn: sqlite3.Connection, start: float, end: float) -> list[dict]:
    """Read per-session spend rollups in [start, end) directly from the declared usage ledger schema."""
    sql = (
        "SELECT c.session_id, c.timestamp, c.provider, c.billing_account, c.api_proxy_usd, "
        "c.glm_credits, c.calls, c.unpriced_calls, "
        "s.program_root, s.stamp_program, s.seat_role, s.stamp_launcher, s.accounting_owner "
        "FROM ("
        "  SELECT session_id, provider, billing_account, max(timestamp) AS timestamp, "
        "         sum(api_proxy_usd) AS api_proxy_usd, sum(glm_credits) AS glm_credits, "
        "         count(*) AS calls, "
        "         count(CASE WHEN api_proxy_usd IS NULL AND glm_credits IS NULL THEN 1 END) AS unpriced_calls "
        "  FROM calls WHERE timestamp>=? AND timestamp<? "
        "  GROUP BY session_id, provider, billing_account"
        ") c "
        "LEFT JOIN sessions s ON s.id=c.session_id "
        "ORDER BY c.session_id, c.provider, c.billing_account"
    )
    cur = conn.execute(sql, (start, end))
    cols = [col[0] for col in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def forklift_programs(conn, forks):
    """Exact joining evidence: a first Conductor's recorded launched_by or stamped launch sender."""
    if not forks:
        return {}
    rows = conn.execute(
        "SELECT s.program_root, s.stamp_program, s.launched_by, t.sender "
        "FROM sessions s "
        "LEFT JOIN turns t ON t.session_id=s.id AND t.kind='launch' AND t.kind_source='stamp' "
        "AND t.sender_kind='fork' "
        "WHERE s.seat_role='Conductor' AND s.first_call IS NOT NULL "
        "AND (s.conductor_number=1 OR s.stamp_launcher IN ('oc_quick','oc_launch')) "
        "AND coalesce(s.stamp_launcher,'') NOT IN ('oc_launch.resume','oc_launch.self_resume')"
    )
    targets, conflicts = defaultdict(set), set()
    for root, stamp, launcher, sender in rows:
        if launcher and sender and launcher != sender:
            conflicts.update((launcher, sender))
            continue
        fork = launcher or sender
        if fork in forks and (program := _program(root, stamp)):
            targets[fork].add(program)
    return {fork: next(iter(programs)) for fork, programs in targets.items()
            if len(programs) == 1 and fork not in conflicts}


def _clean_title(title: str | None, handle: str) -> str:
    text = " ".join(str(title or "").split()).strip()
    if (not text
            or text.casefold() in {"(untitled)", "untitled", "name unavailable", "title unavailable"}
            or program_handle(text) == handle
            or text.startswith(("job:", "session:", "manager:"))):
        return ""
    return text


def _room_error(answer) -> str:
    err = answer.get("error") if isinstance(answer, dict) else answer
    if isinstance(err, dict):
        code = err.get("code") or "room_error"
        msg = err.get("message") or ""
        return f"{code}: {msg}".strip(": ")
    return str(err or "unknown_room_error")


def _room_error_code(answer) -> str | None:
    err = answer.get("error") if isinstance(answer, dict) else None
    return err.get("code") if isinstance(err, dict) else None


def program_names(conn, handles, *, room=None):
    """Resolve program titles strictly from Room.program(P) with the ledger's own programs table for historical rows."""
    names: dict[str, str] = {}
    for raw, name in conn.execute("SELECT id, name FROM programs"):
        key = program_handle(raw) or raw
        if key in handles:
            cleaned = _clean_title(name, key)
            if cleaned:
                names[key] = cleaned

    if handles:
        owned = room is None
        if owned:
            from engine.room import Room
            room = Room.open()
        try:
            for handle in sorted(handles):
                ans = room.program(handle, live=False)
                if not isinstance(ans, dict):
                    raise RuntimeError(f"Room.program({handle}) unreadable: no answer")
                if ans.get("error") or ans.get("ok") is False:
                    if _room_error_code(ans) == "not_found":
                        continue
                    raise RuntimeError(f"Room.program({handle}) unreadable: {_room_error(ans)}")
                data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
                cleaned = _clean_title(data.get("title") or data.get("name"), handle)
                if cleaned:
                    names[handle] = cleaned
        finally:
            if owned:
                room.store.close()
    return {handle: names.get(handle) or "Title unavailable" for handle in handles}


def _resolve_session_roles(session_ids: set[str], *, room=None) -> dict[str, str]:
    """Read recorded session roles from Room.session(sid, live=False); absent rows return 'not recorded'."""
    if not session_ids:
        return {}
    owned = room is None
    if owned:
        from engine.room import Room
        room = Room.open()
    resolved: dict[str, str] = {}
    try:
        for sid in sorted(session_ids):
            ans = room.session(sid, live=False)
            if not isinstance(ans, dict):
                raise RuntimeError(f"Room.session({sid}) unreadable: no answer")
            if ans.get("error") or ans.get("ok") is False:
                if _room_error_code(ans) == "not_found":
                    resolved[sid] = "not recorded"
                    continue
                raise RuntimeError(f"Room.session({sid}) unreadable: {_room_error(ans)}")
            data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
            role = str(data.get("role") or "").strip()
            resolved[sid] = role or "not recorded"
    finally:
        if owned:
            room.store.close()
    return resolved


@dataclass
class Spend:
    calls: int = 0
    unpriced_calls: int = 0
    api_proxy_usd: float | None = None
    glm_credits: float | None = None

    def add(self, row):
        self.calls += row["calls"]
        self.unpriced_calls += row["unpriced_calls"]
        if row["api_proxy_usd"] is not None:
            self.api_proxy_usd = (self.api_proxy_usd or 0.0) + row["api_proxy_usd"]
        if row["glm_credits"] is not None:
            self.glm_credits = (self.glm_credits or 0.0) + row["glm_credits"]

    def project(self):
        return {
            **vars(self),
            "points": None,
            "usd_without_points": self.api_proxy_usd,
            "credits_without_points": self.glm_credits,
        }


def _project(buckets):
    families = {f: buckets[f].project() for f in sorted(buckets)}
    items = families.values()
    total = {key: sum(row[key] for row in items) for key in ("calls", "unpriced_calls")}
    for key in ("points", "api_proxy_usd", "glm_credits", "usd_without_points", "credits_without_points"):
        values = [row[key] for row in items if row[key] is not None]
        total[key] = math.fsum(values) if values else None
    return {"families": families, "total": total}


def build_usage(conn, start, end, program=None, *, room=None):
    """Project one read-only usage ledger snapshot using Room.program and recorded ledger figures."""
    calls = _read_spend(conn, start, end)
    forks = {_fork_id(row["program_root"]) for row in calls} - {None}
    links = forklift_programs(conn, forks)
    window = defaultdict(Spend)
    rows = defaultdict(lambda: defaultdict(Spend))
    groups = defaultdict(lambda: defaultdict(Spend))
    attached = defaultdict(Spend)
    attached_sessions = set()
    shown = defaultdict(Spend)
    program_sids: set[str] = set()
    matched_calls: list[tuple[dict, str]] = []

    for call in calls:
        family = _spend_family(call["provider"], split_other=True)
        window[family].add(call)
        target = _program(call["program_root"], call["stamp_program"])
        if not target and (fork := _fork_id(call["program_root"])) in links:
            target = links[fork]
            attached_sessions.add(fork)
            attached[family].add(call)
        if program and target != program:
            continue
        shown[family].add(call)
        kind, key = ("program", target) if target else ("lane", _lane(call))
        rows[kind, key][family].add(call)
        if program:
            matched_calls.append((call, family))
            sid = call.get("session_id")
            if isinstance(sid, str) and sid:
                program_sids.add(sid)

    handles = {key for kind, key in rows if kind == "program"} | ({program} if program else set())
    names = program_names(conn, handles, room=room) if handles else {}
    if program and matched_calls:
        roles = _resolve_session_roles(program_sids, room=room)
        for call, family in matched_calls:
            sid = call.get("session_id")
            role = roles.get(sid) if isinstance(sid, str) and sid else None
            if not role or role == "not recorded":
                recorded = str(call.get("seat_role") or "").strip()
                role = recorded or "not recorded"
            groups[role][family].add(call)

    entries = [
        {"kind": kind, "program": key if kind == "program" else None, "lane": key if kind == "lane" else None,
         "title": names[key] if kind == "program" else lane_title(key), **_project(costs)}
        for (kind, key), costs in rows.items()
    ]
    entries.sort(key=lambda row: (-(row["total"]["api_proxy_usd"] or 0.0), -(row["total"]["glm_credits"] or 0.0),
                                  row["title"].casefold(), row["program"] or row["lane"]))
    window_total = _project(window)
    shown_total = _project(shown)
    frontier = conn.execute("SELECT max(until) FROM builds WHERE completed_at IS NOT NULL").fetchone()[0]
    return {
        "schema": "oc-view-usage/1",
        "window": {"since": _iso(start), "until_exclusive": _iso(end)},
        "ledger": {"newest_call": _iso(conn.execute("SELECT max(timestamp) FROM calls").fetchone()[0]),
                   "newest_call_in_window": _iso(max((row["timestamp"] for row in calls), default=None)),
                   "build_through": _iso(frontier), "build_interval_minutes": 15},
        "selection": {"program": program, "title": names.get(program),
                      "filtered_calls": window_total["total"]["calls"] - shown_total["total"]["calls"]},
        "rows": entries,
        "role_groups": {group: _project(costs) for group, costs in sorted(groups.items())},
        "forklift_attribution": {"forks": len(attached_sessions), **_project(attached)},
        "shown": shown_total,
        "window_total": window_total,
    }


def _cell(cost):
    if not cost or not cost["calls"]:
        return "—"
    values = []
    if cost["points"] is not None:
        values.append(f"{cost['points']:.3f} pt")
    dollars = cost["usd_without_points"]
    if dollars is not None:
        values.append(f"${dollars:.4f}")
    if cost["credits_without_points"] is not None:
        values.append(f"{cost['credits_without_points']:.2f} credits")
    return " + ".join(values) or "?"


def render(report):
    window, ledger = report["window"], report["ledger"]
    selection = report["selection"]
    totals = report["window_total"]
    family_names = {k: v["display_name"] for k, v in subscription_family_display().items()}
    family_names["other"] = "Unknown provider"
    family_order = list(family_names)
    families = sorted(totals["families"],
                      key=lambda f: (f not in family_names, family_order.index(f) if f in family_names else f))
    columns = [family_names.get(f, f.removeprefix("provider:")) for f in families]
    lines = [
        f"## Usage burn · {window['since']} to {window['until_exclusive']} (end exclusive)",
        f"Newest call in window: {ledger['newest_call_in_window'] or 'none'} · "
        f"ledger newest: {ledger['newest_call'] or 'none'} · "
        f"built through: {ledger['build_through'] or 'not recorded'} (timer: every 15 min).",
        "Figures are recorded API value and GLM credits from the usage ledger.",
    ]
    if selection["program"]:
        lines.append(f"Selected: {selection['title']} {selection['program']} · "
                     f"{selection['filtered_calls']:,} calls outside this selection.")
    elif report["forklift_attribution"]["forks"]:
        attached = report["forklift_attribution"]
        lines.append(f"Folded {attached['total']['calls']:,} calls from {attached['forks']} forks into their launched programs.")
    if not report["rows"]:
        lines.append("No recorded calls for this selection." if selection["program"] else "No recorded calls in this window.")

    def table(heading):
        lines.extend(["", "| " + " | ".join([heading, *columns, "Total", "Calls"]) + " |",
                      "|---|" + "---:|" * (len(families) + 2)])

    def line(label, spend):
        values = [_cell(spend["families"].get(family)) for family in families]
        lines.append("| " + " | ".join([label.replace("|", r"\|"), *values,
                                        _cell(spend["total"]), f"{spend['total']['calls']:,}"]) + " |")

    table("Program / lane")
    for row in report["rows"]:
        label = f"{row['title']} {row['program']}" if row["program"] else row["title"]
        line(label, row)
    if selection["program"]:
        line("**Selected total**", report["shown"])
    line("**Window total**", totals)
    if report["role_groups"]:
        table("Role")
        for group, spend in report["role_groups"].items():
            line(group, spend)
    cost = totals["total"]
    usd = cost["api_proxy_usd"]
    credits = cost["glm_credits"]
    values = ([f"${usd:,.4f} API value across priced calls"] if usd is not None else [])
    if credits is not None:
        values.append(f"{credits:,.2f} GLM credits")
    values.append(f"{cost['unpriced_calls']:,} calls with neither an API price nor credits")
    lines.extend(["", "Ledger totals: " + " · ".join(values) + "."])
    return "\n".join(lines)


# @beacon[
#   id=oc-view-usage@run_usage,
#   slice_labels=opc-basic,opc-boom,opc-data-map,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Read one local usage-ledger snapshot for a named time window with Room.program titles, Room.session roles on a program filter, recorded forklift links, birth-stamped non-program lanes, freshness, and ledger totals.,
# ]
def run_usage(argv) -> int:
    """Route the usage view without starting or reading live sessions."""
    from oc_usage_db import stamp

    ap = argparse.ArgumentParser(prog="oc.sh view --usage", description=__doc__, allow_abbrev=False)
    ap.add_argument("--usage", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--since", default=DEFAULT_WINDOW, help="duration back from --until or inclusive ISO time with zone (default: 6h)")
    ap.add_argument("--until", help="exclusive ISO time with zone (default: now)")
    ap.add_argument("--program", metavar="HANDLE", help="one program, with its Room role split")
    ap.add_argument("--db", type=Path, default=default_db(), help="ledger path (default: the state directory)")
    ap.add_argument("--json", action="store_true", help="print the structured report")
    args = ap.parse_args(argv)
    try:
        now = time.time()
        end = stamp(args.until, now) if args.until else now
        start = stamp(args.since, end)
        if not (math.isfinite(start) and math.isfinite(end) and start < end):
            raise ValueError("--since must precede --until")
        _iso(start)
        _iso(end)
        program = program_handle(args.program)
        if args.program is not None and program is None:
            raise ValueError("--program expects a program handle, for example '[ap:6MU3WV]'")
    except (ValueError, OSError, OverflowError) as exc:
        ap.error(str(exc))
    path = args.db.expanduser().resolve()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            report = build_usage(conn, start, end, program)
    except (sqlite3.Error, RuntimeError) as exc:
        ap.exit(2, f"{ap.prog}: cannot read usage ledger at {path}: {exc}\n")
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")) if args.json else render(report))
    return 0
