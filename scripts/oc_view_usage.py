"""The boom's deterministic burn view over the usage ledger."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import sys
import time

import oc_posture as posture
from oc_running import program_handle
from engine.meta.rules import program_of_row
from usage_db_sources import (birth_lane_owner, lane_display_name, normalize_lane_key,
                              standing_row_lanes, unique_default_row_lanes)

DEFAULT_WINDOW = "6h"
FAMILY_NAMES = {
    "claude": "Claude", "chatgpt": "ChatGPT", "grok": "Grok", "kimi": "Kimi", "glm": "GLM",
    "go": "Go / DeepSeek", "openrouter": "OpenRouter", "ollama": "Ollama", "cmdcode": "Command Code",
    "opendesign": "Open Design", "other": "Unknown provider",
}
# Frozen historical pre-cutover standing-seat sockets (before birth-stamped accounting_owner).
STANDING_ROOTS = {"[ap:HL3H4P]": "inbox", "[ap:4KTEAO]": "allocator", "[ap:DMSHD5]": "allocator"}


def lane_title(key: str) -> str:
    """Display title for any non-program lane key (compatibility lanes, standing_roles.toml, or birth-stamped owners)."""
    return lane_display_name(key)


def _iso(at):
    return None if at is None else datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def _table_exists(conn, table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name=? AND type='table'", (table,)).fetchone() is not None


def _program(root, stamp, kind):
    key = program_of_row(stamp, root, kind)
    return program_handle(key) or (key if key and kind == "program" and key == root else None)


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
    # Pre-cutover legacy fallbacks only when no birth-stamped accounting_owner is present.
    if root.startswith("job:manager-label:"):
        socket = root.split(":", 3)[-1]
        if socket in STANDING_ROOTS:
            return STANDING_ROOTS[socket]
    code = (call["row_code"] or "").upper()
    standing = standing_row_lanes()
    if code in standing:
        return standing[code]
    default_rows = unique_default_row_lanes()
    if code in default_rows:
        return default_rows[code]
    launcher = call["stamp_launcher"] or ""
    if launcher.startswith(("oc_view.", "oc_view_find.")):
        return "boom"
    return "unattributed"


def _fork_id(root):
    # The lane key also groups any helpers whose cost belongs to the fork.
    return root.split(":", 3)[-1] if posture.outside_lane(root) == "forks" else None


def forklift_programs(conn, forks):
    """Exact joining evidence: a first Conductor's launcher metadata or its stamped launch sender."""
    if not forks:
        return {}
    turns = _table_exists(conn, "turns")
    rows = conn.execute(
        "SELECT s.program_root, s.stamp_program, p.kind, "
        "CASE WHEN json_valid(s.metadata) THEN json_extract(s.metadata,'$.launched_by') END, "
        + ("t.sender " if turns else "NULL ")
        + "FROM sessions s LEFT JOIN programs p ON p.id=s.program_root "
        + ("LEFT JOIN turns t ON t.session_id=s.id AND t.kind='launch' AND t.kind_source='stamp' "
           "AND t.sender_kind='fork' " if turns else "")
        + "WHERE s.seat_role='Conductor' AND s.first_call IS NOT NULL "
          "AND (s.conductor_number=1 OR s.stamp_launcher IN ('oc_quick','oc_launch')) "
          "AND coalesce(s.stamp_launcher,'') NOT IN ('oc_launch.resume','oc_launch.self_resume')")
    targets, conflicts = defaultdict(set), set()
    for root, stamp, kind, launcher, sender in rows:
        if launcher and sender and launcher != sender:
            conflicts.update((launcher, sender))
            continue
        fork = launcher or sender
        if fork in forks and (program := _program(root, stamp, kind)):
            targets[fork].add(program)
    return {fork: next(iter(programs)) for fork, programs in targets.items()
            if len(programs) == 1 and fork not in conflicts}


def program_names(conn, handles):
    """Use the boom's saved title index, with the ledger's own names as a fallback."""
    from oc_view_find import program_index
    from oc_view_now import history_sources
    from program_cards import ProgramCards, core_of, program_title

    def words(title, handle):
        name = program_title(str(title or ""))
        if (name.casefold() in {"(untitled)", "untitled", "name unavailable", "title unavailable"}
                or program_handle(name) == handle or name.startswith(("job:", "session:", "manager:"))):
            return ""
        return " ".join(name.split())

    names = {key: words(name, key) for raw, name in conn.execute("SELECT id, name FROM programs")
             if (key := program_handle(raw) or raw) in handles}
    cores = {}
    for handle in handles:
        try:
            cores[core_of(handle)] = handle
        except ValueError:
            continue
    if cores:
        history, roots, _ = history_sources()
        cards = ProgramCards().all(sorted(cores))
        entries = program_index(
            {core: history[core] for core in cores if core in history}, cards, {},
            {core: roots[core] for core in cores if core in roots}, roots_known=False)
        for entry in entries:
            handle = entry["handle"]
            if name := words(entry["title"], handle):
                names[handle] = name
    return {handle: names.get(handle) or "Title unavailable" for handle in handles}


def point_rates(conn, end, families):
    """Use Posture's six-hour calibration at the end; do not scale dollar-only ledger estimates."""
    if not families or not _table_exists(conn, "quota_readings"):
        return {}
    logins, _ = posture.read_logins(conn, end, end, posture.AIM, read_only=True)
    points = posture.primary_family_points(login for login in logins if login["provider"] != "ledger")
    dollars = defaultdict(float)
    for provider, usd in conn.execute(
        "SELECT provider, sum(api_proxy_usd) FROM calls WHERE timestamp>=? AND timestamp<? GROUP BY provider",
        (end - posture.SPEND_WINDOW, end),
    ):
        dollars[posture.spend_family(provider, split_other=True)] += usd or 0.0
    rates = {f: {"basis": "api_proxy_usd", "points_per_unit": rate}
             for f, rate in posture.api_point_rates(dollars, points).items() if f in families and rate is not None}
    if "glm" in families:
        # The GLM plan ledger carries native credits, not API dollars. Use the same weekly
        # meter's units-to-percent conversion as read_logins, without changing Posture's USD weighting.
        row = conn.execute(
            "SELECT unit, limit_value FROM quota_readings WHERE provider='zai' AND account='main' "
            "AND window=? AND observed_at<=? AND unit='credits' AND limit_value>0 "
            "ORDER BY observed_at DESC, sampled_at DESC, id LIMIT 1", (posture.PRIMARY_WINDOW["glm"], end),
        ).fetchone()
        if row:
            rates["glm"] = {"basis": "glm_credits", "points_per_unit": posture.meter_point_scale(*row)}
    return rates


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

    def project(self, rate):
        value = getattr(self, rate["basis"]) if rate else None
        points = None if value is None else value * rate["points_per_unit"]
        return {**vars(self), "points": points, "usd_without_points": self.api_proxy_usd if points is None else None,
                "credits_without_points": self.glm_credits if points is None else None}


def _project(buckets, rates):
    families = {f: buckets[f].project(rates.get(f)) for f in sorted(buckets)}
    items = families.values()
    total = {key: sum(row[key] for row in items) for key in ("calls", "unpriced_calls")}
    for key in ("points", "api_proxy_usd", "glm_credits", "usd_without_points", "credits_without_points"):
        values = [row[key] for row in items if row[key] is not None]
        total[key] = math.fsum(values) if values else None
    return {"families": families, "total": total}


def build_usage(conn, start, end, program=None):
    """Project one SQLite snapshot. Filtering does not change family rates or window totals."""
    calls = posture.read_spend(conn, start, end, by_session=True)
    forks = {_fork_id(row["program_root"]) for row in calls} - {None}
    links = forklift_programs(conn, forks)
    window = defaultdict(Spend)
    rows = defaultdict(lambda: defaultdict(Spend))
    groups = {group: defaultdict(Spend) for group in posture.GROUPS} if program else {}
    attached = defaultdict(Spend)
    attached_sessions = set()
    shown = defaultdict(Spend)
    for call in calls:
        family = posture.spend_family(call["provider"], split_other=True)
        window[family].add(call)
        target = _program(call["program_root"], call["stamp_program"], call["program_kind"])
        if not target and (fork := _fork_id(call["program_root"])) in links:
            target = links[fork]
            attached_sessions.add(fork)
            attached[family].add(call)
        if program and target != program:
            continue
        shown[family].add(call)
        kind, key = ("program", target) if target else ("lane", _lane(call))
        rows[kind, key][family].add(call)
        if groups:
            group = posture.role_group(call["row_code"], call["seat_role"], call["agent"], call["title"])
            groups[group][family].add(call)

    handles = {key for kind, key in rows if kind == "program"} | ({program} if program else set())
    names = program_names(conn, handles) if handles else {}
    rates = point_rates(conn, end, window)
    entries = [
        {"kind": kind, "program": key if kind == "program" else None, "lane": key if kind == "lane" else None,
         "title": names[key] if kind == "program" else lane_title(key), **_project(costs, rates)}
        for (kind, key), costs in rows.items()
    ]
    entries.sort(key=lambda row: (-(row["total"]["points"] or 0.0), -(row["total"]["usd_without_points"] or 0.0),
                                  row["title"].casefold(), row["program"] or row["lane"]))
    window_total = _project(window, rates)
    shown_total = _project(shown, rates)
    frontier = (conn.execute("SELECT max(until) FROM builds WHERE completed_at IS NOT NULL").fetchone()[0]
                if _table_exists(conn, "builds") else None)
    return {
        "schema": "oc-view-usage/1",
        "window": {"since": _iso(start), "until_exclusive": _iso(end)},
        "ledger": {"newest_call": _iso(conn.execute("SELECT max(timestamp) FROM calls").fetchone()[0]),
                   "newest_call_in_window": _iso(max((row["timestamp"] for row in calls), default=None)),
                   "build_through": _iso(frontier), "build_interval_minutes": 15},
        "calibration": {"since": _iso(end - posture.SPEND_WINDOW), "until_exclusive": _iso(end), "rates": rates},
        "selection": {"program": program, "title": names.get(program),
                      "filtered_calls": window_total["total"]["calls"] - shown_total["total"]["calls"]},
        "rows": entries,
        "role_groups": {group: _project(costs, rates) for group, costs in groups.items()},
        "forklift_attribution": {"forks": len(attached_sessions), **_project(attached, rates)},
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
    calibration, selection = report["calibration"], report["selection"]
    totals = report["window_total"]
    families = sorted(totals["families"], key=lambda f: (f not in FAMILY_NAMES, list(FAMILY_NAMES).index(f)
                                                       if f in FAMILY_NAMES else f))
    columns = [FAMILY_NAMES.get(f, f.removeprefix("provider:")) for f in families]
    lines = [
        f"## Usage burn · {window['since']} to {window['until_exclusive']} (end exclusive)",
        f"Newest call in window: {ledger['newest_call_in_window'] or 'none'} · "
        f"ledger newest: {ledger['newest_call'] or 'none'} · "
        f"built through: {ledger['build_through'] or 'not recorded'} (timer: every 15 min).",
        "Estimated points use Posture's six-hour rate at the end of the window; GLM uses weekly credits. "
        "Dollar amounts are API value where no points are available. Points across families are not interchangeable.",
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
        table("Role group")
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
#   comment=Read one local ledger snapshot for a named time window, with Posture's points, recorded forklift links, program titles, birth-stamped non-program lanes (with standing_roles.toml and session_kinds.toml display/fallback names, never re-attributing past rows), freshness and totals. A program filter adds the role split. Text and JSON use the same report; no model, agent or rebuild.,
# ]
def run_usage(argv) -> int:
    """Route the usage view without starting or reading live sessions."""
    from oc_usage_db import stamp

    ap = argparse.ArgumentParser(prog="oc.sh view --usage", description=__doc__, allow_abbrev=False)
    ap.add_argument("--usage", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--since", default=DEFAULT_WINDOW, help="duration back from --until or inclusive ISO time with zone (default: 6h)")
    ap.add_argument("--until", help="exclusive ISO time with zone (default: now)")
    ap.add_argument("--program", metavar="HANDLE", help="one program, with its role-group split")
    ap.add_argument("--db", type=Path, default=posture.quota.default_db(), help="ledger path (default: OC_USAGE_DB or the state directory)")
    ap.add_argument("--json", action="store_true", help="print the structured report")
    args = ap.parse_args(argv)
    try:
        now = time.time()
        end = stamp(args.until, now) if args.until else now
        start = stamp(args.since, end)
        if not (math.isfinite(start) and math.isfinite(end) and start < end):
            raise ValueError("--since must precede --until")
        # Validate the output clocks before reading, including relative spans outside datetime's range.
        _iso(start)
        _iso(end - posture.SPEND_WINDOW)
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
    except sqlite3.Error as exc:
        ap.exit(2, f"{ap.prog}: cannot read usage ledger at {path}: {exc}\n")
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")) if args.json else render(report))
    return 0
